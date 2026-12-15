"""Import customers from another system's export (owner request, 2026-12-14).

The owner moves from TowBook (and others) by exporting a CSV or Excel file there. The
flow is three steps, each sending the file again so nothing half-imported sits on the
server between steps:

1. ``read_table``: the file's columns and first rows, and a suggested column mapping.
2. ``preview_import``: what each row would become (new customer, already here, or a
   problem), with no writes.
3. ``run_import``: creates the new customers in one transaction. Rows that match an
   existing customer by phone, email or exact name are skipped, so importing the same
   file twice adds nothing. One audit event records the counts and the file's hash, never
   personal details.

Files are parsed with the standard library only: CSV (UTF-8 or Windows-1252, comma,
semicolon or tab) and .xlsx (the first sheet, read from its XML; formulas are read as
their saved values, never evaluated). Old .xls files are refused with a hint to save as
CSV. Size, row, column and cell limits bound the work, and the .xlsx reader caps each
part's uncompressed size so a zip bomb can't exhaust memory.

SMS consent is never imported: a phone number from another system carries no proof that
this company may text it.
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import hmac
import io
import json
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.dispatch_validation import InvalidValue, normalize_email, normalize_phone
from app.job_models import ContactKind, Customer, CustomerContact, CustomerType
from app.jobs import CUSTOMERS_MANAGE, _audit, create_customer
from app.rate_limits import hit, limit_key
from app.tenant import TenantContext, scope_to_company

MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_ROWS = 5000
MAX_COLUMNS = 60
MAX_CELL = 500
MAX_XML_PART = 40 * 1024 * 1024
READS_PER_HOUR = 60

FIELDS = ("name", "company", "customer_type", "phone", "phone_2", "email")
FIELD_LABELS = {
    "name": "Customer name",
    "company": "Company or account name",
    "customer_type": "Customer type",
    "phone": "Phone",
    "phone_2": "Second phone",
    "email": "Email",
}
# Header words other systems use, lowercased with punctuation removed. TowBook's own
# export headers aren't documented publicly, so these are common names, and the owner
# picks or corrects every column on the screen before anything is saved.
_SYNONYMS = {
    "name": ("name", "customer", "customer name", "contact", "contact name", "full name",
             "first and last name", "caller", "caller name"),
    "company": ("company", "company name", "account", "account name", "business",
                "business name", "organization"),
    "customer_type": ("type", "customer type", "account type"),
    "phone": ("phone", "phone number", "phone 1", "primary phone", "mobile", "cell",
              "cell phone", "mobile phone", "contact phone", "telephone"),
    "phone_2": ("phone 2", "secondary phone", "alt phone", "alternate phone", "work phone",
                "home phone", "other phone"),
    "email": ("email", "email address", "e mail", "contact email"),
}
_TYPE_WORDS = {
    CustomerType.INDIVIDUAL.value: ("individual", "person", "private", "cash", "retail"),
    CustomerType.COMMERCIAL.value: ("commercial", "business", "company", "account", "fleet",
                                    "dealer", "body shop"),
    CustomerType.AGENCY.value: ("agency", "police", "law enforcement", "sheriff", "city",
                                "county", "government", "municipal", "fhp"),
    CustomerType.MOTOR_CLUB.value: ("motor club", "motorclub", "auto club", "aaa", "roadside"),
}


class DataImportError(ValueError):
    """The file or mapping can't be used (422)."""


@dataclass(frozen=True)
class Table:
    headers: list[str]
    rows: list[list[str]]
    sha256: str
    file_kind: str


# ------------------------------------------------------------------ reading files


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\x00", "").split())
    if len(text) > MAX_CELL:
        raise DataImportError(
            f"A cell is longer than {MAX_CELL} characters; is this the right file?"
        )
    return text


def _decode(content_base64: str) -> bytes:
    if not isinstance(content_base64, str) or len(content_base64) > (MAX_FILE_BYTES * 4) // 3 + 8:
        raise DataImportError(f"The file must be at most {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DataImportError("The file data isn't valid base64.") from exc
    if not data:
        raise DataImportError("The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise DataImportError(f"The file must be at most {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    return data


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes nearly anything
        raise DataImportError("The file's text encoding isn't supported; save it as UTF-8 CSV.")
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows: list[list[str]] = []
    try:
        for raw in reader:
            rows.append(raw)
            if len(rows) > MAX_ROWS + 1:
                break
    except csv.Error as exc:
        raise DataImportError(f"The CSV couldn't be read: {exc}.") from exc
    return rows


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_XML_PART:
        raise DataImportError("The spreadsheet is too large to read; save it as CSV.")
    with archive.open(info) as handle:
        raw = handle.read(MAX_XML_PART + 1)
    if len(raw) > MAX_XML_PART:
        raise DataImportError("The spreadsheet is too large to read; save it as CSV.")
    if b"<!DOCTYPE" in raw[:2000] or b"<!ENTITY" in raw:
        raise DataImportError("The spreadsheet contains XML features that aren't allowed.")
    try:
        return ElementTree.fromstring(raw)  # noqa: S314 - no DTDs or entities (checked above)
    except ElementTree.ParseError as exc:
        raise DataImportError("The spreadsheet couldn't be read; save it as CSV.") from exc


def _column_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref or "")
    if not letters:
        return -1
    index = 0
    for ch in letters.group(0):
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _first_sheet_name(archive: zipfile.ZipFile) -> str:
    workbook = _xml(archive, "xl/workbook.xml")
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    if workbook is not None and rels is not None:
        sheet = workbook.find("m:sheets/m:sheet", _NS)
        rel_id = sheet.get(f"{{{_REL_NS}}}id") if sheet is not None else None
        for rel in rels:
            if rel.get("Id") == rel_id:
                target = (rel.get("Target") or "").lstrip("/")
                return target if target.startswith("xl/") else f"xl/{target}"
    return "xl/worksheets/sheet1.xml"


def _read_xlsx(data: bytes) -> list[list[str]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise DataImportError("The spreadsheet couldn't be opened; save it as CSV.") from exc
    with archive:
        shared: list[str] = []
        strings = _xml(archive, "xl/sharedStrings.xml")
        if strings is not None:
            for item in strings.findall("m:si", _NS):
                shared.append("".join(node.text or "" for node in item.iter(f"{{{_NS['m']}}}t")))
        sheet = _xml(archive, _first_sheet_name(archive))
        if sheet is None:
            raise DataImportError("The spreadsheet has no sheet to read.")
        rows: list[list[str]] = []
        for row in sheet.iterfind("m:sheetData/m:row", _NS):
            values: dict[int, str] = {}
            for cell in row.findall("m:c", _NS):
                col = _column_index(cell.get("r", ""))
                if col < 0:
                    col = len(values)
                if col >= MAX_COLUMNS:
                    continue
                kind = cell.get("t")
                if kind == "inlineStr":
                    text = "".join(n.text or "" for n in cell.iter(f"{{{_NS['m']}}}t"))
                else:
                    node = cell.find("m:v", _NS)  # a formula's saved value, never evaluated
                    text = node.text if node is not None and node.text else ""
                    if kind == "s" and text.isdigit() and int(text) < len(shared):
                        text = shared[int(text)]
                    elif kind in (None, "n") and re.fullmatch(r"\d+\.0", text):
                        text = text[:-2]  # a phone number saved as a number
                values[col] = text
            width = max(values, default=-1) + 1
            rows.append([values.get(i, "") for i in range(width)])
            if len(rows) > MAX_ROWS + 1:
                break
    return rows


def read_table(filename: str, content_base64: str) -> Table:
    name = (filename or "").strip().lower()
    data = _decode(content_base64)
    if name.endswith(".xls") or data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise DataImportError(
            "Old .xls files can't be read. Open it in Excel and save as .xlsx or CSV."
        )
    if name.endswith(".xlsx") or data[:2] == b"PK":
        raw_rows, kind = _read_xlsx(data), "xlsx"
    elif name.endswith((".csv", ".txt", ".tsv")) or not name:
        raw_rows, kind = _read_csv(data), "csv"
    else:
        raise DataImportError("Use a CSV or .xlsx file.")
    rows = [[_cell(value) for value in row[:MAX_COLUMNS]] for row in raw_rows]
    rows = [row for row in rows if any(row)]
    if not rows:
        raise DataImportError("The file has no rows.")
    headers, body = rows[0], rows[1:]
    if len(body) > MAX_ROWS:
        raise DataImportError(
            f"The file has more than {MAX_ROWS} rows; split it into smaller files."
        )
    width = max(len(headers), *(len(row) for row in body)) if body else len(headers)
    padded = headers + [""] * (width - len(headers))
    headers = [h or f"Column {i + 1}" for i, h in enumerate(padded)]
    body = [row + [""] * (width - len(row)) for row in body]
    return Table(headers, body, hashlib.sha256(data).hexdigest(), kind)


def plain_words(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


def suggest_mapping(headers: Sequence[str], fields: Sequence[str] = FIELDS,
                    synonyms: Mapping[str, Sequence[str]] = _SYNONYMS) -> dict[str, int | None]:
    normalized = [plain_words(h) for h in headers]
    mapping: dict[str, int | None] = {}
    taken: set[int] = set()
    for field in fields:
        choice = None
        for synonym in synonyms[field]:
            for index, header in enumerate(normalized):
                if index not in taken and header == synonym:
                    choice = index
                    break
            if choice is not None:
                break
        mapping[field] = choice
        if choice is not None:
            taken.add(choice)
    return mapping


# ------------------------------------------------------------------ preview and run


def columns(raw: Mapping[str, Any], width: int, fields: Sequence[str],
            labels: Mapping[str, str]) -> dict[str, int | None]:
    """Check a field-to-column mapping from the browser against the file's width."""
    if not isinstance(raw, Mapping):
        raise DataImportError("The column choices are missing.")
    unknown = set(raw) - set(fields)
    if unknown:
        raise DataImportError(f"Unknown fields: {', '.join(sorted(map(str, unknown)))}.")
    mapping: dict[str, int | None] = {}
    used: set[int] = set()
    for field in fields:
        value = raw.get(field)
        if value is None:
            mapping[field] = None
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < width:
            raise DataImportError(f"Pick a column from the file for {labels[field]}.")
        if value in used:
            raise DataImportError("Each column can be used for one field only.")
        used.add(value)
        mapping[field] = value
    return mapping


def _mapping(raw: Mapping[str, Any], width: int) -> dict[str, int | None]:
    mapping = columns(raw, width, FIELDS, FIELD_LABELS)
    if mapping["name"] is None and mapping["company"] is None:
        raise DataImportError("Pick the column with the customer's name or company name.")
    return mapping


def guess_type(raw: str, has_company: bool) -> str:
    words = plain_words(raw)
    if words:
        for value, hints in _TYPE_WORDS.items():
            if words in hints or any(hint in words for hint in hints if len(hint) > 3):
                return value
    return CustomerType.COMMERCIAL.value if has_company else CustomerType.INDIVIDUAL.value


def _existing(db: Session, actor: TenantContext) -> tuple[set[str], set[str]]:
    names = {
        name.lower() for name in db.scalars(
            scope_to_company(select(func.btrim(Customer.display_name)), Customer, actor))
    }
    values = set(db.scalars(scope_to_company(select(CustomerContact.value), CustomerContact,
                                              actor)))
    return names, values


def _plan(db: Session, actor: TenantContext, table: Table,
          mapping: dict[str, int | None]) -> list[dict[str, Any]]:
    names, contact_values = _existing(db, actor)
    seen_names: set[str] = set()
    seen_values: set[str] = set()
    plan: list[dict[str, Any]] = []
    for number, row in enumerate(table.rows, start=2):  # row 1 is the header line
        def col(field: str, row: list[str] = row) -> str:
            index = mapping[field]
            return row[index] if index is not None else ""

        person, company = col("name"), col("company")
        display = person or company
        if person and company and company.lower() not in person.lower():
            display = f"{company} ({person})"
        entry: dict[str, Any] = {"row": number, "name": display, "customer_type": None,
                                 "phones": [], "email": None, "action": "create",
                                 "problems": []}
        if not display:
            entry.update(action="skip", problems=["No name or company in this row."])
            plan.append(entry)
            continue
        if len(display) > 200:
            entry["problems"].append("The name is longer than 200 characters.")
        entry["customer_type"] = guess_type(col("customer_type"), bool(company))
        for field in ("phone", "phone_2"):
            raw = col(field)
            if raw:
                try:
                    phone = normalize_phone(raw)
                    if phone not in entry["phones"]:
                        entry["phones"].append(phone)
                except InvalidValue as exc:
                    entry["problems"].append(f"{FIELD_LABELS[field]}: {exc}")
        if col("email"):
            try:
                entry["email"] = normalize_email(col("email"))
            except InvalidValue as exc:
                entry["problems"].append(f"Email: {exc}")
        values = [*entry["phones"], *([entry["email"]] if entry["email"] else [])]
        if entry["problems"]:
            entry["action"] = "skip"
        elif display.lower() in names or any(v in contact_values for v in values):
            entry["action"] = "exists"
        elif display.lower() in seen_names or any(v in seen_values for v in values):
            entry["action"] = "repeat"
        if entry["action"] == "create":
            # Only a row that will be saved claims its name and contacts, so a skipped or
            # already-here row never hides a later good row.
            seen_names.add(display.lower())
            seen_values.update(values)
        plan.append(entry)
    return plan


# pg_advisory_xact_lock class key for imports: "STMI" as an integer.
_IMPORT_LOCK = 0x53544D49


def lock_imports(db: Session, actor: TenantContext) -> None:
    """Run one import at a time per company, until this transaction ends.

    Two runs of the same file at once would otherwise both plan a row as new and both save it.
    The caller plans only after taking the lock, so the second run sees the first one's rows.
    """
    db.execute(text("SELECT pg_advisory_xact_lock(:k, hashtext(:c))"),
               {"k": _IMPORT_LOCK, "c": str(actor.company_id)})


def plan_sha256(plan: list[dict[str, Any]]) -> str:
    """A fingerprint of every row's outcome, so the import does exactly what the preview showed."""
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _summary(plan: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"create": 0, "exists": 0, "repeat": 0, "skip": 0}
    for entry in plan:
        counts[entry["action"]] += 1
    return counts


def read_file(db: Session, actor: TenantContext, *, filename: str,
              content_base64: str) -> dict[str, Any]:
    require_permission(db, actor, CUSTOMERS_MANAGE)
    hit(db, limit_key("import", actor.user_id), limit=READS_PER_HOUR, window_seconds=3600,
        detail="Too many import steps for now. Try again later.")
    table = read_table(filename, content_base64)
    return {"file_kind": table.file_kind, "headers": table.headers, "row_count": len(table.rows),
            "sample": table.rows[:5], "suggested": suggest_mapping(table.headers),
            "fields": [{"field": f, "label": FIELD_LABELS[f]} for f in FIELDS]}


def preview_import(db: Session, actor: TenantContext, *, filename: str, content_base64: str,
                   mapping: Mapping[str, Any]) -> dict[str, Any]:
    require_permission(db, actor, CUSTOMERS_MANAGE)
    hit(db, limit_key("import", actor.user_id), limit=READS_PER_HOUR, window_seconds=3600,
        detail="Too many import steps for now. Try again later.")
    table = read_table(filename, content_base64)
    plan = _plan(db, actor, table, _mapping(mapping, len(table.headers)))
    # Every row comes back (a file holds at most MAX_ROWS), so the owner can page through all of
    # them before importing. plan_sha256 pins exactly what they were shown.
    return {"file_sha256": table.sha256, "plan_sha256": plan_sha256(plan),
            "counts": _summary(plan), "rows": plan, "shown": len(plan), "total": len(plan)}


def run_import(db: Session, actor: TenantContext, *, filename: str, content_base64: str,
               mapping: Mapping[str, Any], expected_sha256: str,
               expected_plan_sha256: str) -> dict[str, Any]:
    """Create the new customers the preview showed. Nothing else changes."""
    require_permission(db, actor, CUSTOMERS_MANAGE)
    table = read_table(filename, content_base64)
    if table.sha256 != expected_sha256:
        raise DataImportError("This isn't the file you previewed. Preview it again first.")
    lock_imports(db, actor)
    plan = _plan(db, actor, table, _mapping(mapping, len(table.headers)))
    if not hmac.compare_digest(plan_sha256(plan), expected_plan_sha256):
        raise DataImportError(
            "Your customers changed since the preview, so some rows would come out differently. "
            "Preview it again first.")
    created = 0
    for entry in plan:
        if entry["action"] != "create":
            continue
        contacts = [{"kind": ContactKind.PHONE.value, "value": phone, "sms_consent": False}
                    for phone in entry["phones"]]
        if entry["email"]:
            contacts.append({"kind": ContactKind.EMAIL.value, "value": entry["email"]})
        create_customer(db, actor, customer_type=entry["customer_type"],
                        display_name=entry["name"], contacts=contacts)
        created += 1
    counts = _summary(plan)
    # Counts and the file's hash only: no names, numbers or addresses in the audit trail.
    _audit(db, actor, "customers.imported", "company", actor.company_id,
           file_sha256=table.sha256, file_kind=table.file_kind, created=created,
           already_here=counts["exists"], repeated=counts["repeat"], skipped=counts["skip"])
    db.flush()
    return {"created": created, "counts": counts}

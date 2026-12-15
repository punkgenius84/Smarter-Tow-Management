"""Import past calls from another system's export (owner request, 2026-12-15).

The same three steps as the customer import (``app.data_import``): read the file and
suggest columns, preview every row with no writes, then import exactly the previewed file
(checked by its SHA-256). Each call is tied to a customer: an existing customer of this
company matched by phone or exact name, or a new one created from the row.

Imported calls are history only. They go into ``imported_calls``, never into ``jobs``, so
they don't appear on the dispatch board, don't run through the job state machine and
don't touch the invoice and payment ledger. Truck, driver and vehicle stay as the old
system wrote them. The total and paid amounts are what the old system said; they show on
the customer's history beside this company's own invoices and are never added to its
receivables. Mapping a money column needs ``payments.record``.

Every import names the system the file came from (TowBook, say). A call number is unique
per company and source system, so two systems that both used call 1001 don't collide;
without a number, the source, date, customer, pickup, vehicle, plate, VIN and total are.
Rows in one file that share a phone go to one customer. Importing the same file twice adds
nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authz import effective_permissions, require_permission
from app.data_import import (
    READS_PER_HOUR,
    DataImportError,
    Table,
    columns,
    guess_type,
    lock_imports,
    plan_sha256,
    read_table,
    suggest_mapping,
)
from app.dispatch_validation import InvalidValue, normalize_phone
from app.fleet_upkeep import company_today
from app.job_models import MAX_IMPORTED_MINOR, ContactKind, Customer, CustomerContact, ImportedCall
from app.jobs import CUSTOMERS_MANAGE, JOBS_EDIT, _audit, create_customer
from app.payments import PAYMENTS_RECORD
from app.rate_limits import hit, limit_key
from app.tenant import TenantContext, scope_to_company

FIELDS = (
    "call_ref", "call_date", "customer_name", "customer_company", "phone", "service",
    "pickup", "destination", "year", "make", "model", "color", "plate", "vin", "truck",
    "driver", "reason", "status", "total", "paid",
)
FIELD_LABELS = {
    "call_ref": "Call or invoice number",
    "call_date": "Call date",
    "customer_name": "Customer name",
    "customer_company": "Customer company or account",
    "phone": "Customer phone",
    "service": "Service or reason for call",
    "pickup": "Pickup address",
    "destination": "Drop-off address",
    "year": "Vehicle year",
    "make": "Vehicle make",
    "model": "Vehicle model",
    "color": "Vehicle color",
    "plate": "License plate",
    "vin": "VIN",
    "truck": "Truck",
    "driver": "Driver",
    "reason": "Authorized by or tow reason",
    "status": "Status",
    "total": "Invoice total",
    "paid": "Amount paid",
}
MONEY_FIELDS = ("total", "paid")
# Common export header names, lowercased with punctuation removed. TowBook's own headers
# aren't documented publicly, so the owner checks every column before anything is saved.
_SYNONYMS = {
    "call_ref": ("call", "call number", "call no", "call id", "invoice", "invoice number",
                 "invoice no", "job", "job number", "ticket", "ticket number", "po number"),
    "call_date": ("date", "call date", "created", "created date", "date created", "service date",
                  "dispatch date", "date of service", "completed date", "tow date"),
    "customer_name": ("customer", "customer name", "name", "contact", "contact name", "caller",
                      "caller name", "owner", "owner name"),
    "customer_company": ("account", "account name", "company", "company name", "bill to",
                         "billing account", "business"),
    "phone": ("phone", "phone number", "customer phone", "contact phone", "caller phone",
              "cell", "mobile"),
    "service": ("service", "service type", "type", "call type", "job type", "reason",
                "call reason"),
    "pickup": ("pickup", "pickup address", "pickup location", "tow from", "from", "location",
               "address", "incident address", "breakdown location"),
    "destination": ("destination", "destination address", "drop off", "dropoff",
                    "drop off address", "tow to", "to", "delivery address"),
    "year": ("year", "vehicle year"),
    "make": ("make", "vehicle make"),
    "model": ("model", "vehicle model"),
    "color": ("color", "colour", "vehicle color"),
    "plate": ("plate", "license plate", "license", "tag", "plate number", "license plate number"),
    "vin": ("vin", "vin number", "vehicle vin"),
    "truck": ("truck", "truck number", "unit", "unit number", "equipment"),
    "driver": ("driver", "driver name", "operator", "assigned driver"),
    "reason": ("tow reason", "authorized by", "authorization", "requested by", "agency"),
    "status": ("status", "call status", "invoice status"),
    "total": ("total", "invoice total", "grand total", "amount", "total amount", "charges",
              "balance total"),
    "paid": ("paid", "amount paid", "payments", "total paid", "payment amount"),
}
_LENGTHS = {
    "call_ref": 60, "service": 80, "pickup": 300, "destination": 300, "vehicle": 200,
    "plate": 20, "truck": 80, "driver": 120, "reason": 120, "status": 60,
}
_DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%m-%d-%y", "%Y/%m/%d",
                 "%b %d %Y", "%B %d %Y", "%d %b %Y")
_EARLIEST = date(1980, 1, 1)
_EXCEL_EPOCH = date(1899, 12, 30)
MAX_SOURCE = 40
_MONEY = re.compile(r"^\d+(\.\d{1,2})?$")
_VIN = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")


def parse_date(raw: str, today: date) -> date:
    """A call date from US-style text or an Excel day number, between 1980 and tomorrow."""
    text = raw.strip()
    if not text:
        raise InvalidValue("The call date is missing.")
    value: date | None = None
    if re.fullmatch(r"\d{4,5}(\.\d+)?", text):  # Excel stores dates as day numbers
        value = _EXCEL_EPOCH + timedelta(days=int(float(text)))
    else:
        head = re.split(r"[T ]\d{1,2}:\d{2}", text, maxsplit=1)[0].strip().replace(",", "")
        for fmt in _DATE_FORMATS:
            try:
                value = datetime.strptime(head, fmt).date()
                break
            except ValueError:
                continue
    if value is None:
        raise InvalidValue(f'"{text[:40]}" isn\'t a date this import can read (use MM/DD/YYYY).')
    if not _EARLIEST <= value <= today + timedelta(days=1):
        raise InvalidValue(f"The call date {value.isoformat()} is out of range.")
    return value


def parse_money(raw: str) -> int | None:
    """Dollars as minor units: "$1,234.50" is 123450. Negative amounts are refused."""
    text = raw.strip().replace("$", "").replace(",", "").replace(" ", "")
    if not text:
        return None
    if not _MONEY.fullmatch(text):
        raise InvalidValue(f'"{raw[:40]}" isn\'t an amount in dollars.')
    try:
        minor = int(Decimal(text) * 100)
    except InvalidOperation as exc:  # pragma: no cover - the pattern already checked
        raise InvalidValue(f'"{raw[:40]}" isn\'t an amount in dollars.') from exc
    if minor > MAX_IMPORTED_MINOR:
        raise InvalidValue("The amount is too large.")
    return minor


def _source(raw: Any) -> str:
    """The name of the system the file came from, as typed (TowBook, Beacon, a spreadsheet)."""
    text = " ".join(str(raw or "").split())
    if not text:
        raise DataImportError("Say which system this file came from, like TowBook.")
    if len(text) > MAX_SOURCE:
        raise DataImportError(f"The system name must be at most {MAX_SOURCE} characters.")
    return text


def _mapping(db: Session, actor: TenantContext, raw: Mapping[str, Any],
             width: int) -> dict[str, int | None]:
    mapping = columns(raw, width, FIELDS, FIELD_LABELS)
    if mapping["call_date"] is None:
        raise DataImportError("Pick the column with the call date.")
    if any(mapping[f] is not None for f in MONEY_FIELDS) and (
        PAYMENTS_RECORD not in effective_permissions(db, actor)
    ):
        raise DataImportError(
            "Your role can't import invoice amounts. Leave the money columns out or ask the "
            "owner to import them."
        )
    return mapping


def _customers(db: Session, actor: TenantContext) -> tuple[dict[str, Any], dict[str, Any]]:
    by_name: dict[str, Any] = {}
    for customer_id, name in db.execute(
        scope_to_company(
            select(Customer.id, func.lower(func.btrim(Customer.display_name))), Customer, actor
        ).order_by(Customer.created_at)
    ):
        by_name.setdefault(name, customer_id)
    by_value: dict[str, Any] = {}
    for customer_id, value in db.execute(
        scope_to_company(select(CustomerContact.customer_id, CustomerContact.value),
                         CustomerContact, actor).order_by(CustomerContact.created_at)
    ):
        by_value.setdefault(value, customer_id)
    return by_name, by_value


def _key(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


def _plan(db: Session, actor: TenantContext, table: Table, mapping: dict[str, int | None],
          source: str) -> list[dict[str, Any]]:
    today = company_today(db, actor.company_id)
    by_name, by_value = _customers(db, actor)
    existing_keys = set(db.scalars(
        scope_to_company(select(ImportedCall.dedupe_key), ImportedCall, actor)))
    seen_keys: set[str] = set()
    # Customers this file will create: by lowercased name and by phone, each pointing at the
    # key of the row that introduces that customer, so later rows with the same name or the
    # same phone go to the same new customer.
    pending_names: dict[str, str] = {}
    pending_phones: dict[str, str] = {}
    source_key = source.lower()
    plan: list[dict[str, Any]] = []
    for number, row in enumerate(table.rows, start=2):  # row 1 is the header line
        def col(field: str, row: list[str] = row) -> str:
            index = mapping[field]
            return row[index].strip() if index is not None else ""

        problems: list[str] = []
        notes: list[str] = []
        entry: dict[str, Any] = {"row": number, "problems": problems, "notes": notes}
        try:
            entry["call_date"] = parse_date(col("call_date"), today)
        except InvalidValue as exc:
            entry["call_date"] = None
            problems.append(str(exc))

        person, company = col("customer_name"), col("customer_company")
        display = person or company
        if person and company and company.lower() not in person.lower():
            display = f"{company} ({person})"
        if len(display) > 200:
            problems.append("The customer name is longer than 200 characters.")
        phone = None
        if col("phone"):
            try:
                phone = normalize_phone(col("phone"))
            except InvalidValue as exc:
                notes.append(f"Phone not saved: {exc}")
        # The phone and the name each point at a customer already saved or one planned
        # earlier in this file. When they point at two different ones, the row is skipped
        # rather than quietly given to either (ChatGPT review of #113).
        by_phone = (("saved", by_value[phone]) if phone in by_value else
                    ("planned", pending_phones[phone]) if phone in pending_phones else None)
        name_key = display.lower()
        by_display = (("saved", by_name[name_key]) if name_key in by_name else
                      ("planned", pending_names[name_key]) if name_key in pending_names
                      else None) if display else None
        if by_phone and by_display and by_phone != by_display:
            problems.append("The phone belongs to one customer and the name to another. "
                            "Fix the name or phone in the file, then preview it again.")
        match = by_phone or by_display
        customer_id = match[1] if match and match[0] == "saved" else None
        pending_key = match[1] if match and match[0] == "planned" else None
        if customer_id is not None:
            entry["customer_action"] = "matched"
        elif pending_key is not None or display:
            entry["customer_action"] = "new"
        else:
            entry["customer_action"] = "none"
            notes.append("No customer in this row, so it won't show on a customer's history.")
        entry.update(customer=display or None, customer_id=customer_id, phone=phone,
                     customer_type=guess_type("", bool(company)), pending_key=pending_key)

        vehicle = " ".join(part for part in (col("year"), col("make"), col("model"),
                                             col("color")) if part)
        values = {"call_ref": col("call_ref"), "service": col("service"),
                  "pickup": col("pickup"), "destination": col("destination"),
                  "vehicle": vehicle, "plate": col("plate").upper(), "truck": col("truck"),
                  "driver": col("driver"), "reason": col("reason"), "status": col("status")}
        for field, value in values.items():
            if len(value) > _LENGTHS[field]:
                problems.append(f"{field.replace('_', ' ').capitalize()} is longer than "
                                f"{_LENGTHS[field]} characters.")
            entry[field] = value or None
        vin = re.sub(r"[\s-]", "", col("vin")).upper()
        if vin and not _VIN.fullmatch(vin):
            notes.append("VIN not saved: it isn't 17 letters and numbers.")
            vin = ""
        entry["vin"] = vin or None
        for field in MONEY_FIELDS:
            try:
                entry[f"{field}_minor"] = parse_money(col(field))
            except InvalidValue as exc:
                entry[f"{field}_minor"] = None
                problems.append(f"{FIELD_LABELS[field]}: {exc}")

        ref = values["call_ref"].lower()
        entry["dedupe_key"] = _key("ref", source_key, ref) if ref else _key(
            "row", source_key, str(entry["call_date"]), display.lower(), values["pickup"].lower(),
            values["destination"].lower(), values["service"].lower(), vehicle.lower(),
            values["plate"], vin, str(entry["total_minor"]))
        if problems:
            entry["action"] = "skip"
        elif entry["dedupe_key"] in existing_keys:
            entry["action"] = "exists"
        elif entry["dedupe_key"] in seen_keys:
            entry["action"] = "repeat"
        else:
            entry["action"] = "create"
            seen_keys.add(entry["dedupe_key"])
            if entry["customer_action"] == "new":
                if entry["pending_key"] is not None:
                    entry["customer_action"] = "new_in_file"
                    if pending_phones.get(phone or "") == entry["pending_key"] and (
                        display.lower() != entry["pending_key"]
                    ):
                        notes.append("Same phone as an earlier row, so it goes with that "
                                     "new customer.")
                    # Whichever way this row found the new customer, its own name and phone
                    # now point there too, so a later row matching either one joins it.
                    if phone:
                        pending_phones.setdefault(phone, entry["pending_key"])
                    if display:
                        pending_names.setdefault(display.lower(), entry["pending_key"])
                else:
                    entry["pending_key"] = display.lower()
                    pending_names[display.lower()] = entry["pending_key"]
                    if phone:
                        pending_phones[phone] = entry["pending_key"]
        plan.append(entry)
    return plan


def _summary(plan: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"create": 0, "exists": 0, "repeat": 0, "skip": 0, "new_customers": 0}
    for entry in plan:
        counts[entry["action"]] += 1
        if entry["action"] == "create" and entry["customer_action"] == "new":
            counts["new_customers"] += 1
    return counts


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    shown = {k: v for k, v in entry.items()
             if k not in ("dedupe_key", "customer_id", "pending_key")}
    shown["call_date"] = entry["call_date"].isoformat() if entry["call_date"] else None
    if shown["customer_action"] == "new_in_file":
        shown["customer_action"] = "new"
    return shown


def _check(db: Session, actor: TenantContext) -> None:
    require_permission(db, actor, CUSTOMERS_MANAGE)
    require_permission(db, actor, JOBS_EDIT)


def read_file(db: Session, actor: TenantContext, *, filename: str,
              content_base64: str) -> dict[str, Any]:
    _check(db, actor)
    hit(db, limit_key("import", actor.user_id), limit=READS_PER_HOUR, window_seconds=3600,
        detail="Too many imports this hour. Try again later.")
    table = read_table(filename, content_base64)
    money_ok = PAYMENTS_RECORD in effective_permissions(db, actor)
    suggested = suggest_mapping(table.headers, FIELDS, _SYNONYMS)
    if not money_ok:
        suggested.update({f: None for f in MONEY_FIELDS})
    return {"file_kind": table.file_kind, "headers": table.headers, "row_count": len(table.rows),
            "sample": table.rows[:5], "suggested": suggested,
            "fields": [{"field": f, "label": FIELD_LABELS[f]} for f in FIELDS
                       if money_ok or f not in MONEY_FIELDS]}


def preview_import(db: Session, actor: TenantContext, *, filename: str, content_base64: str,
                   mapping: Mapping[str, Any], source: Any) -> dict[str, Any]:
    _check(db, actor)
    hit(db, limit_key("import", actor.user_id), limit=READS_PER_HOUR, window_seconds=3600,
        detail="Too many imports this hour. Try again later.")
    table = read_table(filename, content_base64)
    plan = _plan(db, actor, table, _mapping(db, actor, mapping, len(table.headers)),
                 _source(source))
    # Every row comes back (a file holds at most 5,000) so the screen can page through all of
    # them, and plan_sha256 pins exactly what was planned, matched customers included.
    return {"file_sha256": table.sha256, "plan_sha256": plan_sha256(plan),
            "counts": _summary(plan), "rows": [_public(e) for e in plan],
            "shown": len(plan), "total": len(plan)}


def run_import(db: Session, actor: TenantContext, *, filename: str, content_base64: str,
               mapping: Mapping[str, Any], source: Any,
               expected_sha256: str, expected_plan_sha256: str) -> dict[str, Any]:
    """Save the calls the preview showed as new, creating their new customers."""
    _check(db, actor)
    source_name = _source(source)
    table = read_table(filename, content_base64)
    if table.sha256 != expected_sha256:
        raise DataImportError("This isn't the file you previewed. Preview it again first.")
    lock_imports(db, actor)
    plan = _plan(db, actor, table, _mapping(db, actor, mapping, len(table.headers)),
                 source_name)
    if not hmac.compare_digest(plan_sha256(plan), expected_plan_sha256):
        raise DataImportError(
            "Your customers or calls changed since the preview, so some rows would come out "
            "differently. Preview it again first.")
    created_customers: dict[str, Any] = {}
    created = 0
    for entry in plan:
        if entry["action"] != "create":
            continue
        customer_id = entry["customer_id"]
        if customer_id is None and entry["pending_key"] is not None:
            name = entry["pending_key"]
            if name not in created_customers:
                contacts = ([{"kind": ContactKind.PHONE.value, "value": entry["phone"],
                              "sms_consent": False}] if entry["phone"] else [])
                created_customers[name] = create_customer(
                    db, actor, customer_type=entry["customer_type"],
                    display_name=entry["customer"], contacts=contacts).id
            customer_id = created_customers[name]
        db.add(ImportedCall(
            company_id=actor.company_id, customer_id=customer_id, source_system=source_name,
            call_ref=entry["call_ref"],
            call_date=entry["call_date"], service=entry["service"], pickup=entry["pickup"],
            destination=entry["destination"], vehicle=entry["vehicle"], plate=entry["plate"],
            vin=entry["vin"], truck=entry["truck"], driver=entry["driver"],
            reason=entry["reason"], status=entry["status"], total_minor=entry["total_minor"],
            paid_minor=entry["paid_minor"], dedupe_key=entry["dedupe_key"],
            file_sha256=table.sha256, imported_by_user_id=actor.user_id,
        ))
        created += 1
    counts = _summary(plan)
    # Counts and the file's hash only: no names, addresses or amounts in the audit trail.
    _audit(db, actor, "calls.imported", "company", actor.company_id,
           file_sha256=table.sha256, file_kind=table.file_kind, created=created,
           customers_created=len(created_customers), already_here=counts["exists"],
           repeated=counts["repeat"], skipped=counts["skip"])
    db.flush()
    return {"created": created, "customers_created": len(created_customers), "counts": counts}


def customer_calls(db: Session, actor: TenantContext, customer_id: Any, *, show_money: bool,
                   limit: int) -> list[dict[str, Any]]:
    """A customer's imported calls, newest first. The caller has already checked access."""
    rows = db.scalars(
        scope_to_company(select(ImportedCall).where(ImportedCall.customer_id == customer_id),
                         ImportedCall, actor)
        .order_by(ImportedCall.call_date.desc(), ImportedCall.created_at.desc())
        .limit(limit)
    )
    out = []
    for call in rows:
        item = {"id": call.id, "source_system": call.source_system, "call_ref": call.call_ref,
                "call_date": call.call_date,
                "service": call.service, "pickup": call.pickup,
                "destination": call.destination, "vehicle": call.vehicle, "plate": call.plate,
                "truck": call.truck, "driver": call.driver, "reason": call.reason,
                "status": call.status, "total_minor": None, "paid_minor": None}
        if show_money:
            item.update(total_minor=call.total_minor, paid_minor=call.paid_minor)
        out.append(item)
    return out

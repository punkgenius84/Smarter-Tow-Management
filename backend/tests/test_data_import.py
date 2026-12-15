# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Importing customers from another system's CSV or Excel export (owner request, 2026-12-14)."""

from __future__ import annotations

import base64
import io
import zipfile

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.data_import import (
    DataImportError,
    preview_import,
    read_file,
    read_table,
    run_import,
    suggest_mapping,
)
from app.job_models import Customer, CustomerContact
from app.jobs import create_customer
from app.models import AuditEvent
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401


@pytest.fixture
def shop(db: Session, catalog) -> Shop:
    return Shop(db)


CSV = (
    "Customer Name,Company,Account Type,Phone,Email\r\n"
    "Pat Lee,,,352-555-0142,pat@example.com\r\n"
    "Sam Ortiz,Ortiz Body Shop,Body Shop,(352) 555-0177,\r\n"
    ",Marion County Sheriff,Law Enforcement,352 555 0100,\r\n"
    "Bad Phone,,,call me,\r\n"
    "Pat Lee again,,,3525550142,\r\n"
    ",,,,\r\n"
)


def b64(data: bytes | str) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


def xlsx(rows: list[list[str]], *, extra: dict[str, str] | None = None) -> bytes:
    strings: list[str] = []
    cells = []
    for r, row in enumerate(rows, start=1):
        parts = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if value.replace(".", "").isdigit():
                parts.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                strings.append(value)
                parts.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
        cells.append(f'<row r="{r}">{"".join(parts)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", f"<sst {ns}>" + "".join(
            f"<si><t>{s}</t></si>" for s in strings) + "</sst>")
        archive.writestr("xl/worksheets/sheet1.xml",
                         f"<worksheet {ns}><sheetData>{''.join(cells)}</sheetData></worksheet>")
        for name, body in (extra or {}).items():
            archive.writestr(name, body)
    return out.getvalue()


MAPPING = {"name": 0, "company": 1, "customer_type": 2, "phone": 3, "email": 4}


def test_reads_csv_and_suggests_columns(db: Session, shop) -> None:
    result = read_file(db, shop.disp, filename="towbook.csv", content_base64=b64(CSV))
    assert result["headers"] == ["Customer Name", "Company", "Account Type", "Phone", "Email"]
    assert result["row_count"] == 5  # the empty row is dropped
    assert result["suggested"] == {"name": 0, "company": 1, "customer_type": 2, "phone": 3,
                                   "phone_2": None, "email": 4}


def test_preview_sorts_rows_and_saves_nothing(db: Session, shop) -> None:
    create_customer(db, shop.disp, customer_type="individual", display_name="Existing Person",
                    contacts=[{"kind": "phone", "value": "352-555-0177"}])
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                             mapping=MAPPING)
    actions = {row["name"]: (row["action"], row["customer_type"]) for row in preview["rows"]}
    assert actions["Pat Lee"] == ("create", "individual")
    assert actions["Ortiz Body Shop (Sam Ortiz)"] == ("exists", "commercial")  # phone on file
    assert actions["Marion County Sheriff"] == ("create", "agency")
    assert actions["Bad Phone"][0] == "skip"
    assert actions["Pat Lee again"][0] == "repeat"  # same phone as an earlier row
    assert preview["counts"] == {"create": 2, "exists": 1, "repeat": 1, "skip": 1}
    assert db.scalar(select(Customer).where(Customer.display_name == "Pat Lee")) is None


def test_import_creates_only_new_customers_once(db: Session, shop) -> None:
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                             mapping=MAPPING)
    done = run_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=MAPPING,
                      expected_sha256=preview["file_sha256"],
                      expected_plan_sha256=preview["plan_sha256"])
    assert done["created"] == 3
    pat = db.scalar(select(Customer).where(Customer.display_name == "Pat Lee"))
    contacts = {(c.kind, c.value, c.sms_consent) for c in db.scalars(
        select(CustomerContact).where(CustomerContact.customer_id == pat.id))}
    assert contacts == {("phone", "+13525550142", False), ("email", "pat@example.com", False)}
    (audit,) = db.scalars(select(AuditEvent).where(
        AuditEvent.action == "customers.imported",
        AuditEvent.company_id == shop.disp.company_id))
    assert audit.details["created"] == 3 and "Pat" not in str(audit.details)
    # The old preview no longer matches what the file would do now, so it is refused.
    with pytest.raises(DataImportError, match="Preview it again"):
        run_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=MAPPING,
                   expected_sha256=preview["file_sha256"],
                   expected_plan_sha256=preview["plan_sha256"])
    # A fresh preview of the same file adds nothing.
    fresh = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                           mapping=MAPPING)
    again = run_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=MAPPING,
                       expected_sha256=fresh["file_sha256"],
                       expected_plan_sha256=fresh["plan_sha256"])
    # "Pat Lee again" now matches the saved Pat Lee by phone, so it counts as already here.
    assert again["created"] == 0 and again["counts"]["exists"] == 4


def test_a_different_file_than_previewed_is_refused(db: Session, shop) -> None:
    with pytest.raises(DataImportError, match="previewed"):
        run_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=MAPPING,
                   expected_sha256="0" * 64, expected_plan_sha256="0" * 64)


def test_the_preview_returns_every_row_of_a_long_file(db: Session, shop) -> None:
    lines = ["Customer Name,Account Type,Phone,Second Phone,Email"]
    lines += [f"Customer {n},,,," for n in range(1, 451)]
    content = b64("\n".join(lines) + "\n")
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=content,
                             mapping=MAPPING)
    assert preview["total"] == preview["shown"] == 450
    assert [row["row"] for row in preview["rows"]] == list(range(2, 452))
    assert preview["rows"][-1]["name"] == "Customer 450"


def test_an_import_whose_outcome_changed_after_the_preview_is_refused(db: Session, shop) -> None:
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                             mapping=MAPPING)
    # Someone adds Pat Lee by hand after the owner looked at the preview.
    create_customer(db, shop.disp, customer_type="individual", display_name="Pat Lee",
                    contacts=[])
    with pytest.raises(DataImportError, match="changed since the preview"):
        run_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=MAPPING,
                   expected_sha256=preview["file_sha256"],
                   expected_plan_sha256=preview["plan_sha256"])
    assert db.scalar(select(func.count()).select_from(Customer).where(
        Customer.display_name.like("Pat Lee%"))) == 1


def test_the_same_preview_twice_has_the_same_fingerprint(db: Session, shop) -> None:
    first = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                           mapping=MAPPING)
    second = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                            mapping=MAPPING)
    assert first["plan_sha256"] == second["plan_sha256"] and len(first["plan_sha256"]) == 64


def test_reads_xlsx_with_numbers_as_phone_numbers(db: Session, shop) -> None:
    data = xlsx([["Name", "Phone", "E-mail"], ["Dee Carter", "3525550111", "dee@example.com"],
                 ["Lou Park", "3525550122.0", ""]])
    table = read_table("export.xlsx", b64(data))
    assert table.file_kind == "xlsx"
    assert table.rows == [["Dee Carter", "3525550111", "dee@example.com"],
                          ["Lou Park", "3525550122", ""]]
    assert suggest_mapping(table.headers) == {"name": 0, "company": None, "customer_type": None,
                                              "phone": 1, "phone_2": None, "email": 2}


@pytest.mark.parametrize(("name", "data", "message"), [
    ("x.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", ".xls"),
    ("x.pdf", b"%PDF-1.7", "CSV or .xlsx"),
    ("x.xlsx", b"PK\x03\x04broken", "couldn't be opened"),
    ("x.csv", b"", "empty"),
])
def test_unusable_files_are_refused(name, data, message) -> None:
    with pytest.raises(DataImportError, match=message):
        read_table(name, b64(data) if data else "")


def test_xml_entities_are_refused() -> None:
    bomb = ('<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>&lol;</t></si></sst>')
    data = xlsx([["Name"], ["x"]])
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            body = bomb if item.filename == "xl/sharedStrings.xml" else src.read(item)
            dst.writestr(item.filename, body)
    with pytest.raises(DataImportError, match="XML features"):
        read_table("x.xlsx", b64(out.getvalue()))


def test_too_many_rows_and_huge_cells_are_refused() -> None:
    rows = "Name\n" + "".join(f"Person {i}\n" for i in range(5001))
    with pytest.raises(DataImportError, match="more than 5000"):
        read_table("big.csv", b64(rows))
    with pytest.raises(DataImportError, match="longer than"):
        read_table("cell.csv", b64("Name\n" + "x" * 600 + "\n"))


@pytest.mark.parametrize("mapping", [
    {"name": None, "company": None},
    {"name": 0, "phone": 0},
    {"name": 99},
    {"name": True},
    {"name": 0, "notes": 1},
])
def test_bad_mappings_are_refused(db: Session, shop, mapping) -> None:
    with pytest.raises(DataImportError):
        preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV), mapping=mapping)


def test_only_customer_managers_import_and_imports_stay_in_the_company(db: Session, shop) -> None:
    with pytest.raises(PermissionDenied):
        read_file(db, shop.driver_ctx[0], filename="t.csv", content_base64=b64(CSV))
    other = Shop(db, "b-towing")
    create_customer(db, other.disp, customer_type="individual", display_name="Pat Lee")
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=b64(CSV),
                             mapping=MAPPING)
    # Another company's customer with the same name doesn't count as "already here".
    assert {r["name"]: r["action"] for r in preview["rows"]}["Pat Lee"] == "create"


def test_http_import(db: Session, shop, http) -> None:
    api = sign_in(db, shop.disp)
    read = api.post("/customers/import/read", {"filename": "t.csv", "content_base64": b64(CSV)})
    assert read.status_code == 200, read.text
    body = {"filename": "t.csv", "content_base64": b64(CSV), "mapping": read.json()["suggested"]}
    preview = api.post("/customers/import/preview", body)
    assert preview.status_code == 200, preview.text
    run = api.post("/customers/import", {**body, "file_sha256": preview.json()["file_sha256"],
                                         "plan_sha256": preview.json()["plan_sha256"]})
    assert run.status_code == 200, run.text
    assert run.json()["created"] == 3
    bad = api.post("/customers/import/read", {"filename": "t.pdf", "content_base64": b64("%PDF")})
    assert bad.status_code == 422
    assert api.post("/customers/import/read", {"filename": "t.csv", "content_base64": b64(CSV)},
                    csrf=False).status_code == 403


def test_a_skipped_row_does_not_hide_a_later_good_row(db: Session, shop) -> None:
    content = b64("Customer Name,Company,Account Type,Phone,Email\r\n"
                  "Dana Reyes,,,call me,dana@example.com\r\n"
                  "Dana Reyes,,,,\r\n"
                  "Dana R,,,,dana@example.com\r\n")
    preview = preview_import(db, shop.disp, filename="t.csv", content_base64=content,
                             mapping=MAPPING)
    assert [row["action"] for row in preview["rows"]] == ["skip", "create", "create"]
    done = run_import(db, shop.disp, filename="t.csv", content_base64=content, mapping=MAPPING,
                      expected_sha256=preview["file_sha256"],
                      expected_plan_sha256=preview["plan_sha256"])
    assert done["created"] == 2

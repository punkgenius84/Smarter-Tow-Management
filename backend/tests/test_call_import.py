# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Importing past calls from another system's export (owner request, 2026-12-15)."""

from __future__ import annotations

import base64
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.call_import import parse_date, parse_money, preview_import, read_file, run_import
from app.customer_history import customer_history
from app.data_import import DataImportError
from app.dispatch_validation import InvalidValue
from app.job_models import Customer, CustomerContact, ImportedCall, Job
from app.jobs import create_customer
from app.models import AuditEvent
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401


@pytest.fixture
def shop(db: Session, catalog) -> Shop:
    return Shop(db)


CSV = (
    "Call #,Date,Account,Customer,Phone,Reason,Pickup Address,Tow To,Year,Make,Model,Plate,"
    "VIN,Truck,Driver,Status,Total,Paid\r\n"
    "1001,12/01/2026,,Pat Lee,352-555-0142,Accident,1 Main St Ocala,Joe's Body Shop,2014,"
    "Mazda,6,ABC123,1YVHZ8BH5E5M00001,T1,Dee,Completed,\"$185.00\",185\r\n"
    "1002,12/02/2026,Marion County Sheriff,,352 555 0100,Impound,SR 200,Lot,2009,Ford,F150,,"
    ",T2,Eli,Completed,250.5,0\r\n"
    "1003,12/03/26,,Pat Lee,,Lockout,5 Oak Ave,,,,,,,T1,Dee,Completed,65,65\r\n"
    "1004,not a date,,Sam Ortiz,,Tow,,,,,,,,,,,,\r\n"
    "1001,12/01/2026,,Pat Lee,,Accident,,,,,,,,,,,,\r\n"
    "1005,2026-12-04,,Lou Park,,Jump start,9 Elm,,,,,,BADVIN,,,,-5,\r\n"
)
FULL = {"call_ref": 0, "call_date": 1, "customer_company": 2, "customer_name": 3, "phone": 4,
        "service": 5, "pickup": 6, "destination": 7, "year": 8, "make": 9, "model": 10,
        "plate": 11, "vin": 12, "truck": 13, "driver": 14, "status": 15, "total": 16, "paid": 17}
NO_MONEY = {k: v for k, v in FULL.items() if k not in ("total", "paid")}


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def preview(db, actor, mapping=FULL, data=CSV, source="TowBook"):
    return preview_import(db, actor, filename="calls.csv", content_base64=b64(data),
                          mapping=mapping, source=source)


def run(db, actor, mapping=FULL, data=CSV, source="TowBook"):
    shown = preview(db, actor, mapping, data, source)
    return run_import(db, actor, filename="calls.csv", content_base64=b64(data),
                      mapping=mapping, source=source, expected_sha256=shown["file_sha256"],
                      expected_plan_sha256=shown["plan_sha256"])


@pytest.mark.parametrize(("raw", "expected"), [
    ("12/01/2026", date(2026, 12, 1)), ("12/1/26", date(2026, 12, 1)),
    ("2026-12-01", date(2026, 12, 1)), ("12/01/2026 3:45 PM", date(2026, 12, 1)),
    ("2026-12-01T15:45:00", date(2026, 12, 1)), ("Dec 1, 2026", date(2026, 12, 1)),
    ("46357", date(2026, 12, 1)), ("46357.75", date(2026, 12, 1)),
])
def test_dates(raw, expected) -> None:
    assert parse_date(raw, date(2026, 12, 15)) == expected


@pytest.mark.parametrize("raw", ["", "13/45/2026", "soon", "01/01/1970", "12/20/2026"])
def test_bad_dates(raw) -> None:
    with pytest.raises(InvalidValue):
        parse_date(raw, date(2026, 12, 15))


def test_money() -> None:
    assert parse_money("$1,234.50") == 123450
    assert parse_money("185") == 18500
    assert parse_money("") is None
    for bad in ("-5", "(12.00)", "12.345", "free", "99999999999"):
        with pytest.raises(InvalidValue):
            parse_money(bad)


def test_read_suggests_columns_and_hides_money_from_dispatch(db: Session, shop) -> None:
    owner = read_file(db, shop.owner, filename="calls.csv", content_base64=b64(CSV))
    assert owner["suggested"] == FULL | {"color": None, "reason": None}
    assert owner["row_count"] == 6
    disp = read_file(db, shop.disp, filename="calls.csv", content_base64=b64(CSV))
    assert disp["suggested"]["total"] is None
    assert "total" not in {f["field"] for f in disp["fields"]}
    with pytest.raises(DataImportError, match="invoice amounts"):
        preview(db, shop.disp)


def test_preview_ties_calls_to_customers_and_saves_nothing(db: Session, shop) -> None:
    create_customer(db, shop.disp, customer_type="individual", display_name="Pat Lee")
    result = preview(db, shop.owner)
    rows = {r["row"]: r for r in result["rows"]}
    assert rows[2]["action"] == "create" and rows[2]["customer_action"] == "matched"
    assert rows[2]["vehicle"] == "2014 Mazda 6" and rows[2]["vin"] == "1YVHZ8BH5E5M00001"
    assert rows[2]["total_minor"] == 18500 and rows[2]["paid_minor"] == 18500
    assert rows[3]["customer"] == "Marion County Sheriff" and rows[3]["customer_action"] == "new"
    assert rows[4]["call_date"] == "2026-12-03" and rows[4]["customer_action"] == "matched"
    assert rows[5]["action"] == "skip" and "date" in rows[5]["problems"][0]
    assert rows[6]["action"] == "repeat"  # same call number as row 2
    assert rows[7]["action"] == "skip"  # negative total
    assert any("VIN not saved" in n for n in rows[7]["notes"])
    assert result["counts"] == {"create": 3, "exists": 0, "repeat": 1, "skip": 2,
                                "new_customers": 1}
    assert db.scalar(select(func.count()).select_from(ImportedCall).where(
        ImportedCall.company_id == shop.owner.company_id)) == 0
    assert "dedupe_key" not in rows[2] and "customer_id" not in rows[2]


def test_import_saves_history_only_once(db: Session, shop) -> None:
    jobs_before = db.scalar(select(func.count()).select_from(Job))
    done = run(db, shop.owner)
    assert done["created"] == 3 and done["customers_created"] == 2  # Pat Lee and the sheriff
    sheriff = db.scalar(select(Customer).where(Customer.display_name == "Marion County Sheriff"))
    assert sheriff.customer_type == "commercial"
    (phone,) = db.scalars(select(CustomerContact).where(CustomerContact.customer_id == sheriff.id))
    assert (phone.value, phone.sms_consent) == ("+13525550100", False)
    pat = db.scalar(select(Customer).where(Customer.display_name == "Pat Lee"))
    assert db.scalar(select(func.count()).select_from(ImportedCall)
                     .where(ImportedCall.customer_id == pat.id)) == 2
    # History only: no dispatch jobs were made.
    assert db.scalar(select(func.count()).select_from(Job)) == jobs_before
    (audit,) = db.scalars(select(AuditEvent).where(
        AuditEvent.action == "calls.imported", AuditEvent.company_id == shop.owner.company_id))
    assert audit.details["created"] == 3 and "Pat" not in str(audit.details)
    again = run(db, shop.owner)
    assert again["created"] == 0 and again["customers_created"] == 0
    assert again["counts"]["exists"] == 4  # the repeated call number counts as already here too


def test_dispatch_imports_without_money(db: Session, shop) -> None:
    done = run(db, shop.disp, NO_MONEY)
    assert done["created"] == 4  # row 7 has no money column now, so only its VIN is dropped
    assert db.scalar(select(func.count()).select_from(ImportedCall)
                     .where(ImportedCall.total_minor.is_not(None))) == 0


def test_history_shows_imported_calls_with_money_only_for_money_roles(db: Session, shop) -> None:
    run(db, shop.owner)
    pat = db.scalar(select(Customer).where(Customer.display_name == "Pat Lee"))
    owner_view = customer_history(db, shop.owner, customer_id=pat.id)
    assert [c["call_ref"] for c in owner_view["imported_calls"]] == ["1003", "1001"]
    assert owner_view["imported_calls"][1]["total_minor"] == 18500
    assert owner_view["owed_minor"] == 0  # old-system amounts never count as owed here
    disp_view = customer_history(db, shop.disp, customer_id=pat.id)
    assert disp_view["imported_calls"][1]["total_minor"] is not None  # dispatcher has payments.view
    with pytest.raises(PermissionDenied):
        customer_history(db, shop.driver_ctx[0], customer_id=pat.id)


def test_permission_and_company_scope(db: Session, shop) -> None:
    with pytest.raises(PermissionDenied):
        read_file(db, shop.billing, filename="calls.csv", content_base64=b64(CSV))
    other = Shop(db, "b-towing")
    rival = create_customer(db, other.disp, customer_type="individual", display_name="Pat Lee")
    run(db, shop.owner)
    # The other company's Pat Lee wasn't used, and it sees none of these calls.
    assert db.scalar(select(func.count()).select_from(ImportedCall)
                     .where(ImportedCall.customer_id == rival.id)) == 0
    assert customer_history(db, other.owner, customer_id=rival.id)["imported_calls"] == []
    # The same file in the other company imports there separately.
    assert run(db, other.owner)["created"] == 3


def test_file_must_match_preview(db: Session, shop) -> None:
    with pytest.raises(DataImportError, match="previewed"):
        run_import(db, shop.owner, filename="calls.csv", content_base64=b64(CSV), mapping=FULL,
                   source="TowBook", expected_sha256="0" * 64, expected_plan_sha256="0" * 64)
    with pytest.raises(DataImportError, match="call date"):
        preview(db, shop.owner, {"call_ref": 0})


def test_http_call_import(db: Session, shop, http) -> None:
    api = sign_in(db, shop.owner)
    read = api.post("/calls/import/read", {"filename": "c.csv", "content_base64": b64(CSV)})
    assert read.status_code == 200, read.text
    body = {"filename": "c.csv", "content_base64": b64(CSV), "mapping": read.json()["suggested"],
            "source": "TowBook"}
    shown = api.post("/calls/import/preview", body)
    assert shown.status_code == 200, shown.text
    done = api.post("/calls/import", {**body, "file_sha256": shown.json()["file_sha256"],
                                      "plan_sha256": shown.json()["plan_sha256"]})
    assert done.status_code == 200 and done.json()["created"] == 3
    pat = db.scalar(select(Customer).where(Customer.display_name == "Pat Lee"))
    history = api.get(f"/customers/{pat.id}/history")
    assert history.status_code == 200
    assert history.json()["imported_calls"][0]["call_date"] == "2026-12-03"


def test_rows_sharing_a_phone_make_one_new_customer(db: Session, shop) -> None:
    """ChatGPT review on #113: two names with one phone in the same file are one customer."""
    data = (
        "Call #,Date,Customer,Phone\r\n"
        "2001,12/01/2026,Robert Smith,352-555-0199\r\n"
        "2002,12/02/2026,Bob Smith,(352) 555-0199\r\n"
        "2003,12/03/2026,Robert Smith,\r\n"
    )
    mapping = {"call_ref": 0, "call_date": 1, "customer_name": 2, "phone": 3}
    shown = preview(db, shop.owner, mapping, data)
    assert shown["counts"]["new_customers"] == 1
    assert any("Same phone" in n for n in shown["rows"][1]["notes"])
    done = run(db, shop.owner, mapping, data)
    assert done == {"created": 3, "customers_created": 1, "counts": done["counts"]}
    (robert,) = db.scalars(select(Customer).where(Customer.display_name.like("%Smith")))
    assert robert.display_name == "Robert Smith"
    assert db.scalar(select(func.count()).select_from(ImportedCall)
                     .where(ImportedCall.customer_id == robert.id)) == 3


def test_a_phone_added_by_a_later_row_still_matches(db: Session, shop) -> None:
    """ChatGPT re-review on #113: the first row has no phone, the second adds one by name,
    and a third row with another name and that phone joins the same new customer."""
    data = (
        "Call #,Date,Customer,Phone\r\n"
        "3001,12/01/2026,Robert Smith,\r\n"
        "3002,12/02/2026,Robert Smith,352-555-0177\r\n"
        "3003,12/03/2026,Bob Smith,(352) 555-0177\r\n"
    )
    mapping = {"call_ref": 0, "call_date": 1, "customer_name": 2, "phone": 3}
    shown = preview(db, shop.owner, mapping, data)
    assert shown["counts"]["new_customers"] == 1
    assert any("Same phone" in n for n in shown["rows"][2]["notes"])
    done = run(db, shop.owner, mapping, data)
    assert done["created"] == 3 and done["customers_created"] == 1
    (robert,) = db.scalars(select(Customer).where(Customer.display_name.like("%Smith")))
    assert db.scalar(select(func.count()).select_from(ImportedCall)
                     .where(ImportedCall.customer_id == robert.id)) == 3


def test_a_phone_and_name_of_two_saved_customers_are_skipped(db: Session, shop) -> None:
    """ChatGPT review on #113: never quietly pick one of two customers."""
    create_customer(db, shop.disp, customer_type="individual", display_name="Ann Cole",
                    contacts=[{"kind": "phone", "value": "352-555-0111"}])
    create_customer(db, shop.disp, customer_type="individual", display_name="Pat Lee")
    data = ("Call #,Date,Customer,Phone\r\n"
            "4001,12/01/2026,Pat Lee,352-555-0111\r\n"
            "4002,12/02/2026,Ann Cole,352-555-0111\r\n")
    mapping = {"call_ref": 0, "call_date": 1, "customer_name": 2, "phone": 3}
    rows = preview(db, shop.owner, mapping, data)["rows"]
    assert rows[0]["action"] == "skip"
    assert any("one customer and the name to another" in p for p in rows[0]["problems"])
    assert rows[1]["action"] == "create" and rows[1]["customer_action"] == "matched"


def test_a_phone_and_name_of_two_new_customers_in_the_file_are_skipped(
    db: Session, shop
) -> None:
    data = ("Call #,Date,Customer,Phone\r\n"
            "4101,12/01/2026,Ann Cole,352-555-0121\r\n"
            "4102,12/02/2026,Ben Diaz,352-555-0122\r\n"
            "4103,12/03/2026,Ann Cole,352-555-0122\r\n")
    mapping = {"call_ref": 0, "call_date": 1, "customer_name": 2, "phone": 3}
    shown = preview(db, shop.owner, mapping, data)
    assert [row["action"] for row in shown["rows"]] == ["create", "create", "skip"]
    assert shown["counts"]["new_customers"] == 2
    done = run(db, shop.owner, mapping, data)
    assert done["created"] == 2 and done["customers_created"] == 2


def test_calls_without_a_number_differ_by_destination_and_service(db: Session, shop) -> None:
    """ChatGPT review on #113: the fingerprint for a row with no call number includes the
    destination and the service, so two real calls that differ only there stay two calls."""
    data = ("Date,Customer,Service,Pickup,Tow To,Total\r\n"
            "12/01/2026,Pat Lee,Tow,1 Main St,Joe's Body Shop,100\r\n"
            "12/01/2026,Pat Lee,Tow,1 Main St,Pat's house,100\r\n"
            "12/01/2026,Pat Lee,Winch out,1 Main St,Joe's Body Shop,100\r\n"
            "12/01/2026,Pat Lee,Tow,1 Main St,Joe's Body Shop,100\r\n")
    mapping = {"call_date": 0, "customer_name": 1, "service": 2, "pickup": 3,
               "destination": 4, "total": 5}
    shown = preview(db, shop.owner, mapping, data)
    assert [row["action"] for row in shown["rows"]] == ["create", "create", "create", "repeat"]
    assert run(db, shop.owner, mapping, data)["created"] == 3
    assert run(db, shop.owner, mapping, data)["created"] == 0


def test_the_same_call_number_from_another_system_is_a_different_call(db: Session, shop) -> None:
    """ChatGPT review on #113: call numbers are only unique within one source system."""
    assert run(db, shop.owner)["created"] == 3
    other = run(db, shop.owner, source="Beacon")
    assert other["created"] == 3 and other["counts"]["exists"] == 0
    # Same system again: nothing new, even if typed with other spacing or case.
    assert run(db, shop.owner, source="  towbook ")["created"] == 0
    sources = set(db.scalars(select(ImportedCall.source_system)))
    assert sources == {"TowBook", "Beacon"}


@pytest.mark.parametrize("source", ["", "   ", "x" * 41])
def test_the_source_system_is_required(db: Session, shop, source) -> None:
    with pytest.raises(DataImportError, match="system"):
        preview(db, shop.owner, source=source)


def test_the_preview_returns_every_row_of_a_long_file(db: Session, shop) -> None:
    lines = ["Call #,Date,Customer"] + [f"{n},12/01/2026,Customer {n}" for n in range(1, 451)]
    shown = preview(db, shop.owner, {"call_ref": 0, "call_date": 1, "customer_name": 2},
                    "\r\n".join(lines) + "\r\n")
    assert shown["total"] == shown["shown"] == 450
    assert [row["row"] for row in shown["rows"]] == list(range(2, 452))


def test_an_import_whose_outcome_changed_after_the_preview_is_refused(db: Session, shop) -> None:
    shown = preview(db, shop.owner)
    # Someone adds Lou Park by hand after the owner looked: that row would now match a saved
    # customer instead of making a new one.
    create_customer(db, shop.owner, customer_type="individual", display_name="Lou Park",
                    contacts=[])
    with pytest.raises(DataImportError, match="changed since the preview"):
        run_import(db, shop.owner, filename="calls.csv", content_base64=b64(CSV), mapping=FULL,
                   source="TowBook", expected_sha256=shown["file_sha256"],
                   expected_plan_sha256=shown["plan_sha256"])
    assert db.scalar(select(func.count()).select_from(ImportedCall).where(
        ImportedCall.company_id == shop.owner.company_id)) == 0

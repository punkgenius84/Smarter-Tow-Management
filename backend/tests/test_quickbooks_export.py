# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Download for QuickBooks: invoice import files and a payments list, as a zip."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.authz import PermissionDenied
from app.fleet_upkeep import company_today
from app.job_models import Customer, Job
from app.jobs import JobError, create_customer
from app.models import AuditEvent
from app.quickbooks_export import (
    INVOICE_COLUMNS,
    MAX_INVOICES_PER_FILE,
    MAX_ROWS_PER_FILE,
    NO_CUSTOMER,
    PAYMENT_COLUMNS,
    chunk,
    dollars,
    export,
    invoice_lines,
    safe_text,
)
from app.reports import MAX_DAYS, summary
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_job_invoicing import completed_tow, issue, shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL, invoiced, pay, refund, void

# ------------------------------------------------------------------ pure helpers


def test_formula_like_text_is_defused_and_kept_on_one_line() -> None:
    for risky in ("=HYPERLINK(\"http://x\")", "+1", "-2+3", "@SUM(A1)"):
        assert safe_text(risky) == "'" + risky
    assert safe_text("Sunshine Motor Club") == "Sunshine Motor Club"
    assert safe_text("two\nlines\r\nhere") == "two lines here"
    assert safe_text("\t=cmd") == "'=cmd"  # leading whitespace is dropped, then checked
    assert safe_text(None) == ""


def test_dollars() -> None:
    assert [dollars(v) for v in (14110, 5, 0, -1000, 123456789)] == [
        "141.10", "0.05", "0.00", "-10.00", "1234567.89"]


def test_clean_lines_keep_quantity_and_rate_only_when_they_multiply_out() -> None:
    payload = {
        "lines": [
            {"code": "base_tow", "amount_minor": 12500, "billable_qty": None, "rate": None},
            {"code": "loaded_mile", "amount_minor": 1610, "billable_qty": "2.3", "rate": "7.00"},
            # A minimum charge: 1 × $10 isn't the $25 billed, so no quantity or rate.
            {"code": "wait_time", "amount_minor": 2500, "billable_qty": "1", "rate": "10.00"},
        ],
        "totals": {"subtotal_minor": 16610, "adjustments_minor": 0, "total_minor": 16610},
    }
    lines = invoice_lines(payload, 16610)
    assert [(x.description, x.amount_minor, x.quantity, x.rate) for x in lines] == [
        ("Base tow", 12500, "", ""),
        ("Loaded mile", 1610, "2.3", "7"),
        ("Wait time", 2500, "", ""),
    ]


def test_a_discount_becomes_one_line_for_the_final_total() -> None:
    payload = {
        "lines": [{"code": "base_tow", "amount_minor": 32000}],
        "totals": {"subtotal_minor": 32000, "adjustments_minor": -3200, "total_minor": 28800},
        "discount": {"percent": "10", "amount_minor": 3200},
    }
    [line] = invoice_lines(payload, 28800)
    assert line.amount_minor == 28800
    assert line.description == "Towing services: Base tow. Includes a 10% discount of $32.00"
    assert (line.quantity, line.rate) == ("", "")


def test_a_non_positive_line_or_mismatched_total_also_collapses() -> None:
    negative = {
        "lines": [{"code": "base_tow", "amount_minor": 15000},
                  {"code": "cap", "amount_minor": -2000}],
        "totals": {"adjustments_minor": 0},
    }
    assert [(x.amount_minor) for x in invoice_lines(negative, 13000)] == [13000]
    mismatch = {"lines": [{"code": "base_tow", "amount_minor": 15000}], "totals": {}}
    assert [x.amount_minor for x in invoice_lines(mismatch, 14000)] == [14000]
    assert [x.description for x in invoice_lines({}, 9900)] == ["Towing services: Charges"]


def test_files_stay_within_quickbooks_limits_without_splitting_an_invoice() -> None:
    one_row = [[{"n": str(i)}] for i in range(MAX_INVOICES_PER_FILE * 2 + 1)]
    files = chunk(one_row)
    assert [len(f) for f in files] == [MAX_INVOICES_PER_FILE, MAX_INVOICES_PER_FILE, 1]
    big = [[{"n": str(i)}] * 400 for i in range(3)]  # 400 rows each: 2 fit, the third doesn't
    assert [len(f) for f in chunk(big)] == [800, 400]
    assert all(len(f) <= MAX_ROWS_PER_FILE for f in chunk(big))
    assert chunk([]) == []


# ------------------------------------------------------------------ the export


def today(db, shop):
    return company_today(db, shop.company.id)


def unzip(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name).decode("utf-8") for name in archive.namelist()}


def rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def club(db, shop, name="Sunshine Motor Club"):
    return create_customer(db, shop.disp, customer_type="motor_club", display_name=name)


def billed_to(db, shop, customer):
    job, _ = completed_tow(db, shop)
    db.execute(update(Job).where(Job.id == job.id).values(billing_customer_id=customer.id))
    db.flush()
    issue(db, shop.owner, job)
    return job


def test_exports_invoices_and_payments_that_match_the_report(db, shop, tow_schedule) -> None:
    account = club(db, shop)
    first = billed_to(db, shop, account)
    second = invoiced(db, shop)  # no customer on the call
    pay(db, shop.billing, first, "100.00", method="check", reference="Check 1042",
        payer_name="Pat Rivera")
    refund(db, shop.owner, first, "10.00")
    bounced = pay(db, shop.billing, second, "20.00", method="check")
    void(db, shop.owner, bounced, reason="Check bounced")

    day = today(db, shop)
    filename, data = export(db, shop.billing, start=day, end=day)
    assert filename == f"smarter-tow-quickbooks-{day.isoformat()}-to-{day.isoformat()}.zip"
    files = unzip(data)
    assert sorted(files) == ["READ-ME-FIRST.txt", "payments-received.csv",
                             "quickbooks-invoices.csv"]

    invoice_rows = rows(files["quickbooks-invoices.csv"])
    assert tuple(invoice_rows[0]) == INVOICE_COLUMNS
    by_number: dict[str, list[dict[str, str]]] = {}
    for row in invoice_rows:
        by_number.setdefault(row["InvoiceNo"], []).append(row)
    assert set(by_number) == {str(first.number), str(second.number)}
    for number, lines in by_number.items():
        assert sum(round(float(r["ItemAmount"]) * 100) for r in lines) == TOTAL
        assert {r["InvoiceDate"] for r in lines} == {day.strftime("%m/%d/%Y")}
        assert {r["DueDate"] for r in lines} == {day.strftime("%m/%d/%Y")}
        assert {r["Terms"] for r in lines} == {"Due on receipt"}
        assert {r["Item(Product/Service)"] for r in lines} == {""}
        assert all(r["ItemDescription"] for r in lines)
        assert all(r["Memo"].startswith(f"Smarter Tow call {number}") for r in lines)
    assert {r["Customer"] for r in by_number[str(first.number)]} == {"Sunshine Motor Club"}
    assert {r["Customer"] for r in by_number[str(second.number)]} == {NO_CUSTOMER}

    payment_rows = rows(files["payments-received.csv"])
    assert tuple(payment_rows[0]) == PAYMENT_COLUMNS
    # The voided check never appears; the refund is negative.
    assert [(r["Type"], r["Amount"], r["InvoiceNo"]) for r in payment_rows] == [
        ("Payment", "100.00", str(first.number)), ("Refund", "-10.00", str(first.number))]
    assert payment_rows[0]["Method"] == "Check"
    assert payment_rows[0]["Reference"] == "Check 1042"
    assert payment_rows[0]["ReceivedFrom"] == "Pat Rivera"
    assert payment_rows[0]["Customer"] == "Sunshine Motor Club"

    money = summary(db, shop.billing, start=day, end=day)["money"]
    readme = files["READ-ME-FIRST.txt"]
    assert f"Invoices issued: 2, totaling ${dollars(money['invoiced_minor'])}" in readme
    assert f"Payments received: ${dollars(money['paid_minor'])}" in readme
    assert f"Refunds paid out: ${dollars(money['refunded_minor'])}" in readme
    assert "Custom transaction numbers" in readme


def test_dates_follow_issue_and_receipt_days(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    day = today(db, shop)
    pay(db, shop.billing, job, "25.00", received_on=(day - timedelta(days=2)).isoformat())
    _, earlier = export(
        db, shop.billing, start=day - timedelta(days=3), end=day - timedelta(days=1))
    files = unzip(earlier)
    assert "quickbooks-invoices.csv" not in files  # issued today, not in that range
    assert "No invoices were issued" in files["READ-ME-FIRST.txt"]
    assert [r["Amount"] for r in rows(files["payments-received.csv"])] == ["25.00"]
    _, now = export(db, shop.billing, start=day, end=day)
    assert rows(unzip(now)["payments-received.csv"]) == []


def test_customer_names_that_look_like_formulas_are_defused(db, shop, tow_schedule) -> None:
    account = club(db, shop)
    db.execute(update(Customer).where(Customer.id == account.id)
               .values(display_name='=HYPERLINK("http://evil.example","x")'))
    db.flush()
    billed_to(db, shop, account)
    day = today(db, shop)
    _, data = export(db, shop.billing, start=day, end=day)
    [row, *_] = rows(unzip(data)["quickbooks-invoices.csv"])
    assert row["Customer"].startswith("'=")


def test_every_export_is_audited_without_contents(db, shop, tow_schedule) -> None:
    invoiced(db, shop)
    day = today(db, shop)
    export(db, shop.owner, start=day, end=day)
    event = db.scalar(select(AuditEvent).where(
        AuditEvent.company_id == shop.company.id,
        AuditEvent.action == "reports.quickbooks_exported",
    ))
    assert event is not None
    assert event.actor_user_id == shop.owner.user_id
    assert event.details == {
        "start": day.isoformat(), "end": day.isoformat(), "invoice_count": 1,
        "invoice_files": 1, "payment_rows": 0,
    }


def test_needs_the_receivables_permission(db, shop, tow_schedule) -> None:
    day = today(db, shop)
    for actor in (shop.disp, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            export(db, actor, start=day, end=day)


def test_another_company_never_appears(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    pay(db, shop.billing, job, "40.00")
    other = Shop(db, "b-towing")
    day = today(db, shop)
    _, data = export(db, other.owner, start=day, end=day)
    files = unzip(data)
    assert "quickbooks-invoices.csv" not in files
    assert rows(files["payments-received.csv"]) == []


def test_range_checks(db, shop, tow_schedule) -> None:
    day = today(db, shop)
    with pytest.raises(JobError, match="before the start"):
        export(db, shop.owner, start=day, end=day - timedelta(days=1))
    with pytest.raises(JobError, match="days or fewer"):
        export(db, shop.owner, start=day - timedelta(days=MAX_DAYS), end=day)


def test_http_download(http, db, shop, tow_schedule) -> None:
    invoiced(db, shop)
    day = today(db, shop).isoformat()
    billing = sign_in(db, shop.billing)
    response = billing.post("/reports/quickbooks-export", {"start": day, "end": day})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="smarter-tow-quickbooks-{day}-to-{day}.zip"')
    assert "no-store" in response.headers["cache-control"]
    assert "quickbooks-invoices.csv" in unzip(response.content)

    assert billing.post("/reports/quickbooks-export", {"start": day, "end": day},
                        csrf=False).status_code == 403
    assert billing.post("/reports/quickbooks-export", {"start": day}).status_code == 422
    assert billing.post("/reports/quickbooks-export",
                        {"start": "2026-12-02", "end": "2026-12-01"}).status_code == 422
    assert billing.post("/reports/quickbooks-export",
                        {"start": day, "end": day, "company_id": "x"}).status_code == 422
    disp = sign_in(db, shop.disp)
    assert disp.post("/reports/quickbooks-export", {"start": day, "end": day}).status_code == 403

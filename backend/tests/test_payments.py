# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Recorded payments, refunds, voids and receivables (Milestone 7). Records only."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.authz import PermissionDenied
from app.fleet_upkeep import company_today
from app.jobs import IdempotencyConflict, JobError, JobNotFound
from app.models import AuditEvent
from app.payment_models import InvoicePayment
from app.payments import (
    PaymentConflict,
    PaymentError,
    PaymentNotFound,
    job_payments,
    receivables,
    record_payment,
    record_refund,
    void_entry,
)
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_job_invoicing import completed_tow, issue, shop, tow_schedule  # noqa: F401

TOTAL = 14110  # the owner tow schedule's invoice for a 7.3-mile tow, in cents
_keys = iter(range(1, 10_000))


def key() -> str:
    return f"pay-key-{next(_keys):05d}"


def invoiced(db, shop):
    job, _ = completed_tow(db, shop)
    issue(db, shop.owner, job)
    return job


def pay(db, actor, job, amount, method="cash", **kw):
    return record_payment(
        db, actor, job_id=job.id, amount=amount, method=method,
        idempotency_key=kw.pop("idempotency_key", key()), **kw,
    )


def refund(db, actor, job, amount, note="Customer overcharged for wait time", **kw):
    return record_refund(
        db, actor, job_id=job.id, amount=amount, method=kw.pop("method", "cash"), note=note,
        idempotency_key=kw.pop("idempotency_key", key()), **kw,
    )


def void(db, actor, entry, reason="Entered on the wrong job"):
    return void_entry(db, actor, entry_id=entry.id, reason=reason, idempotency_key=key())


# ------------------------------------------------------------------ balance


def test_partial_then_full_payment(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    before = job_payments(db, shop.billing, job_id=job.id)
    assert (before["status"], before["balance_minor"], before["total_minor"]) == (
        "unpaid", TOTAL, TOTAL)
    pay(db, shop.billing, job, "100.00", method="check", reference="Check 1042",
        payer_name="Pat Rivera")
    mid = job_payments(db, shop.billing, job_id=job.id)
    assert (mid["status"], mid["paid_minor"], mid["balance_minor"]) == ("partial", 10000, 4110)
    pay(db, shop.billing, job, "41.10", method="card_terminal", reference="Approval 55821")
    done = job_payments(db, shop.billing, job_id=job.id)
    assert (done["status"], done["balance_minor"]) == ("paid", 0)
    assert [e["method"] for e in done["entries"]] == ["check", "card_terminal"]
    assert done["entries"][0]["recorded_by"]


def test_no_overpayment(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    with pytest.raises(PaymentConflict, match="more than the balance"):
        pay(db, shop.billing, job, "141.11")
    pay(db, shop.billing, job, "141.10")
    with pytest.raises(PaymentConflict, match="more than the balance"):
        pay(db, shop.billing, job, "0.01")


def test_needs_an_issued_invoice(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    assert job_payments(db, shop.billing, job_id=job.id)["status"] == "not_invoiced"
    with pytest.raises(PaymentConflict, match="no issued invoice"):
        pay(db, shop.billing, job, "10.00")


@pytest.mark.parametrize(("amount", "message"), [
    ("0", "more than zero"), ("-5", "more than zero"), ("12.345", "2 decimal places"),
    ("ten", "dollar amount"), ("NaN", "dollar amount"), ("99999999999", "too large"),
    ("1e2", "dollar amount"), ("+5", "dollar amount"), ("1,000", "dollar amount"),
    ("00000000000000000000005.00", "5.00 ok"), ("9" * 40, "too large"),
    ("10000000.01", "too large"),
])
def test_amount_validation(db, shop, tow_schedule, amount, message) -> None:
    job = invoiced(db, shop)
    if message.endswith(" ok"):
        assert pay(db, shop.billing, job, amount).amount_minor == 500
        return
    with pytest.raises(PaymentError, match=message):
        pay(db, shop.billing, job, amount)


@pytest.mark.parametrize(
    "amount", ["1e999999", "1e999999999", "9E+999999999", "1e-999999999", "Infinity"]
)
def test_huge_exponents_are_refused_before_any_arithmetic(db, shop, tow_schedule, amount) -> None:
    import time

    job = invoiced(db, shop)
    started = time.monotonic()
    with pytest.raises(PaymentError, match="dollar amount"):
        pay(db, shop.billing, job, amount)
    assert time.monotonic() - started < 1.0
    assert db.scalar(select(InvoicePayment).where(InvoicePayment.job_id == job.id)) is None


def test_amount_must_be_text(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    with pytest.raises(PaymentError, match="as text"):
        record_payment(db, shop.billing, job_id=job.id, amount=100, method="cash",
                       idempotency_key=key())


def test_method_and_date_validation(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    with pytest.raises(PaymentError, match="Invalid method"):
        pay(db, shop.billing, job, "10.00", method="bitcoin")
    tomorrow = company_today(db, shop.company.id) + timedelta(days=1)
    with pytest.raises(PaymentError, match="future"):
        pay(db, shop.billing, job, "10.00", received_on=tomorrow.isoformat())
    with pytest.raises(PaymentError, match="date such as"):
        pay(db, shop.billing, job, "10.00", received_on="last week")
    row = pay(db, shop.billing, job, "10.00", received_on="2026-12-01")
    assert row.received_on == date(2026, 12, 1)


@pytest.mark.parametrize("value", [
    "4111111111111111", "4111 1111 1111 1111", "5500-0000-0000-0004", "card 378282246310005",
])
def test_card_numbers_are_refused(db, shop, tow_schedule, value) -> None:
    job = invoiced(db, shop)
    for field in ("reference", "note", "payer_name"):
        with pytest.raises(PaymentError, match="card number"):
            pay(db, shop.billing, job, "10.00", **{field: value})
    assert db.scalar(select(InvoicePayment).where(InvoicePayment.job_id == job.id)) is None


CARD_KEY = "4111111111111111"  # passes the shared 8–80 character key rule on its own


def test_card_number_idempotency_keys_are_refused(db, shop, tow_schedule) -> None:
    from app.jobs import _checked_key

    assert _checked_key(CARD_KEY) == CARD_KEY
    job = invoiced(db, shop)
    for bad in (CARD_KEY, "pay-4111-1111-1111-1111"):
        with pytest.raises(PaymentError, match="idempotency_key looks like a card number"):
            pay(db, shop.billing, job, "10.00", idempotency_key=bad)
        with pytest.raises(PaymentError, match="idempotency_key looks like a card number"):
            refund(db, shop.owner, job, "1.00", idempotency_key=bad)
    assert db.scalar(select(InvoicePayment).where(InvoicePayment.job_id == job.id)) is None
    entry = pay(db, shop.billing, job, "10.00")
    with pytest.raises(PaymentError, match="idempotency_key looks like a card number"):
        void_entry(db, shop.owner, entry_id=entry.id, reason="Wrong job", idempotency_key=CARD_KEY)
    rows = db.scalars(select(InvoicePayment).where(InvoicePayment.job_id == job.id)).all()
    assert [r.kind for r in rows] == ["payment"]
    stored = db.scalar(text(
        "select count(*) from invoice_payments where idempotency_key ~ '[0-9]{12}'"
    ))
    assert stored == 0


def test_short_references_are_fine(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    row = pay(db, shop.billing, job, "10.00", reference="Card ending 4242, approval 123456")
    assert row.reference == "Card ending 4242, approval 123456"


# ------------------------------------------------------------------ refunds and voids


def test_refund_limits_and_reason(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    with pytest.raises(PaymentConflict, match="more than has been paid"):
        refund(db, shop.owner, job, "1.00")
    pay(db, shop.billing, job, "141.10")
    with pytest.raises(PaymentError, match="note is required"):
        refund(db, shop.owner, job, "20.00", note=None)
    refund(db, shop.owner, job, "20.00")
    state = job_payments(db, shop.owner, job_id=job.id)
    assert (state["refunded_minor"], state["balance_minor"], state["status"]) == (
        2000, 2000, "partial")
    with pytest.raises(PaymentConflict, match="more than has been paid"):
        refund(db, shop.owner, job, "121.11")


def test_void_restores_the_balance_and_keeps_history(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    wrong = pay(db, shop.billing, job, "50.00")
    void(db, shop.owner, wrong)
    state = job_payments(db, shop.owner, job_id=job.id)
    assert (state["balance_minor"], state["status"]) == (TOTAL, "unpaid")
    original = next(e for e in state["entries"] if e["id"] == wrong.id)
    assert original["voided"] is True and original["voided_reason"] == "Entered on the wrong job"
    assert [e["kind"] for e in state["entries"]] == ["payment", "void"]


def test_void_rules(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    payment = pay(db, shop.billing, job, "100.00")
    back = refund(db, shop.owner, job, "80.00")
    with pytest.raises(PaymentConflict, match="Void the refund first"):
        void(db, shop.owner, payment)
    cancel = void(db, shop.owner, back)
    with pytest.raises(PaymentConflict, match="already voided"):
        void(db, shop.owner, back)
    with pytest.raises(PaymentConflict, match="can't be voided"):
        void(db, shop.owner, cancel)
    with pytest.raises(PaymentError, match="reason is required"):
        void_entry(db, shop.owner, entry_id=payment.id, reason="  ", idempotency_key=key())


def test_voiding_a_refund_cannot_overpay(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    pay(db, shop.billing, job, "141.10")
    back = refund(db, shop.owner, job, "41.10")
    pay(db, shop.billing, job, "41.10")
    with pytest.raises(PaymentConflict, match="overpay"):
        void(db, shop.owner, back)


# ------------------------------------------------------------------ idempotency, audit


def test_retry_returns_the_original_and_changed_retry_conflicts(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    first = pay(db, shop.billing, job, "25.00", idempotency_key="cash-desk-0001")
    again = pay(db, shop.billing, job, "25.00", idempotency_key="cash-desk-0001")
    assert again.id == first.id
    assert job_payments(db, shop.billing, job_id=job.id)["paid_minor"] == 2500
    with pytest.raises(IdempotencyConflict):
        pay(db, shop.billing, job, "26.00", idempotency_key="cash-desk-0001")
    with pytest.raises(IdempotencyConflict):
        pay(db, shop.owner, job, "25.00", idempotency_key="cash-desk-0001")
    with pytest.raises(JobError, match="idempotency_key"):
        pay(db, shop.billing, job, "25.00", idempotency_key="short")


def test_writes_are_audited(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    pay(db, shop.billing, job, "60.00")
    back = refund(db, shop.owner, job, "10.00")
    void(db, shop.owner, back)
    # One test transaction gives every row the same created_at, so match rows by action.
    rows = {r.action: r for r in db.scalars(select(AuditEvent).where(
        AuditEvent.company_id == shop.company.id, AuditEvent.action.like("payment.%"),
    ))}
    assert sorted(rows) == ["payment.recorded", "payment.refunded", "payment.voided"]
    recorded, voided = rows["payment.recorded"], rows["payment.voided"]
    assert recorded.details["amount_minor"] == 6000
    assert recorded.actor_user_id == shop.billing.user_id
    assert voided.details["voided_entry_id"] == str(back.id)
    assert voided.details["voided_kind"] == "refund"


def test_ledger_is_append_only(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    row = pay(db, shop.billing, job, "10.00")
    db.flush()
    for statement in ("UPDATE invoice_payments SET amount_minor = 1 WHERE id = :i",
                      "DELETE FROM invoice_payments WHERE id = :i"):
        with pytest.raises(DBAPIError, match="append-only|permission denied"):
            with db.begin_nested():
                db.execute(text(statement), {"i": row.id})


# ------------------------------------------------------------------ permissions, tenants


def test_permissions(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    with pytest.raises(PermissionDenied):
        pay(db, shop.disp, job, "10.00")
    with pytest.raises(PermissionDenied):
        pay(db, shop.driver_ctx[0], job, "10.00")
    payment = pay(db, shop.billing, job, "10.00")
    with pytest.raises(PermissionDenied):
        refund(db, shop.billing, job, "5.00")
    with pytest.raises(PermissionDenied):
        void(db, shop.billing, payment)
    view = job_payments(db, shop.disp, job_id=job.id)
    assert view["paid_minor"] == 1000 and view["can_record"] is False
    with pytest.raises(PermissionDenied):
        job_payments(db, shop.driver_ctx[0], job_id=job.id)
    with pytest.raises(PermissionDenied):
        receivables(db, shop.disp)
    billing_view = job_payments(db, shop.billing, job_id=job.id)
    assert billing_view["can_record"] is True and billing_view["can_adjust"] is False


def test_tenant_isolation(db, shop, tow_schedule, catalog) -> None:
    job = invoiced(db, shop)
    payment = pay(db, shop.billing, job, "10.00")
    other = Shop(db, "b-towing")
    with pytest.raises(JobNotFound):
        pay(db, other.billing, job, "10.00")
    with pytest.raises(PaymentNotFound):
        void(db, other.owner, payment)
    with pytest.raises(JobNotFound):
        job_payments(db, other.owner, job_id=job.id)
    assert receivables(db, other.owner)["rows"] == []


# ------------------------------------------------------------------ receivables


def test_receivables_and_aging(db, shop, tow_schedule) -> None:
    paid = invoiced(db, shop)
    pay(db, shop.billing, paid, "141.10")
    part = invoiced(db, shop)
    pay(db, shop.billing, part, "40.00")
    unpaid = invoiced(db, shop)
    today = company_today(db, shop.company.id)

    now = receivables(db, shop.billing)
    assert now["as_of"] == today
    by_job = {r["job_id"]: r for r in now["rows"]}
    assert set(by_job) == {part.id, unpaid.id}
    assert by_job[part.id]["balance_minor"] == TOTAL - 4000
    assert by_job[part.id]["status"] == "partial" and by_job[unpaid.id]["status"] == "unpaid"
    assert by_job[unpaid.id]["days_outstanding"] == 0 and by_job[unpaid.id]["bucket"] == "0_30"
    assert now["total_outstanding_minor"] == 2 * TOTAL - 4000
    assert now["bucket_totals_minor"]["0_30"] == 2 * TOTAL - 4000

    later = receivables(db, shop.billing, as_of=today + timedelta(days=45))
    assert {r["bucket"] for r in later["rows"]} == {"31_60"}
    assert later["bucket_totals_minor"]["31_60"] == 2 * TOTAL - 4000
    much_later = receivables(db, shop.billing, as_of=today + timedelta(days=91))
    assert {r["bucket"] for r in much_later["rows"]} == {"over_90"}


# ------------------------------------------------------------------ HTTP


def test_http_record_refund_void_and_receivables(http, db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    billing = sign_in(db, shop.billing)
    created = billing.post(f"/jobs/{job.id}/payments", {
        "amount": "100.00", "method": "check", "reference": "Check 2001",
        "idempotency_key": "http-pay-0001",
    })
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["balance_minor"] == TOTAL - 10000 and body["status"] == "partial"
    entry_id = body["entries"][0]["id"]
    assert billing.post(f"/jobs/{job.id}/payments", {
        "amount": "100.00", "method": "check", "card": "4111111111111111",
        "idempotency_key": "http-pay-0002",
    }).status_code == 422
    assert billing.post(f"/payments/{entry_id}/void", {
        "reason": "Bounced", "idempotency_key": "http-void-0001",
    }).status_code == 403
    aging = billing.get("/receivables")
    assert aging.status_code == 200 and aging.json()["rows"][0]["balance_minor"] == TOTAL - 10000

    owner = sign_in(db, shop.owner)
    voided = owner.post(f"/payments/{entry_id}/void", {
        "reason": "Check bounced", "idempotency_key": "http-void-0002",
    })
    assert voided.status_code == 201, voided.text
    assert voided.json()["balance_minor"] == TOTAL
    assert owner.post(f"/jobs/{job.id}/refunds", {
        "amount": "1.00", "method": "cash", "note": "x", "idempotency_key": "http-refund-01",
    }).status_code == 409

    count_sql = text("select count(*) from invoice_payments where job_id = :j")
    count = db.scalar(count_sql, {"j": job.id})
    for path, body in (
        (f"/jobs/{job.id}/payments",
         {"amount": "5.00", "method": "cash", "idempotency_key": CARD_KEY}),
        (f"/jobs/{job.id}/refunds",
         {"amount": "1.00", "method": "cash", "note": "x", "idempotency_key": CARD_KEY}),
        (f"/payments/{entry_id}/void", {"reason": "Again", "idempotency_key": CARD_KEY}),
    ):
        refused = owner.post(path, body)
        assert refused.status_code == 422, refused.text
        assert "card number" in refused.text and CARD_KEY not in refused.text
    huge = owner.post(f"/jobs/{job.id}/payments", {
        "amount": "1e999999999", "method": "cash", "idempotency_key": "http-pay-huge-1",
    })
    assert huge.status_code == 422, huge.text
    too_long = owner.post(f"/jobs/{job.id}/payments", {
        "amount": "1" * 33, "method": "cash", "idempotency_key": "http-pay-long-1",
    })
    assert too_long.status_code == 422
    assert db.scalar(count_sql, {"j": job.id}) == count

    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get(f"/jobs/{job.id}/payments").status_code == 403
    assert driver.get("/receivables").status_code == 403

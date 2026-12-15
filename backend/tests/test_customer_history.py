# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""A customer's calls and invoices, newest first (owner request, 2026-12-14)."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app import customer_history as history_module
from app.authz import PermissionDenied
from app.customer_history import customer_history
from app.jobs import JobNotFound, create_customer
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_job_invoicing import shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL, invoiced, pay


def link(db, job, customer, *, billing=None) -> None:
    db.execute(
        text("UPDATE jobs SET customer_id = :c, billing_customer_id = :b WHERE id = :j"),
        {"c": customer.id if customer else None, "b": billing.id if billing else None, "j": job.id},
    )
    db.expire_all()


def person(db, actor, name):
    return create_customer(db, actor, customer_type="individual", display_name=name)


def test_lists_calls_newest_first_with_invoice_balances(db, shop, tow_schedule) -> None:
    pat = person(db, shop.disp, "Pat Rivera")
    other = person(db, shop.disp, "Someone Else")
    paid_job = invoiced(db, shop)
    link(db, paid_job, pat)
    pay(db, shop.billing, paid_job, "100.00")
    open_job = shop.job("lockout")
    link(db, open_job, pat)
    stranger = shop.job("jump_start")
    link(db, stranger, other)

    result = customer_history(db, shop.disp, customer_id=pat.id)
    assert result["display_name"] == "Pat Rivera" and result["shows_money"] is True
    rows = result["jobs"]
    assert [r["job_id"] for r in rows] == [open_job.id, paid_job.id]
    lockout, tow = rows
    assert (lockout["service_type"], lockout["status"], lockout["payment_status"]) == (
        "lockout", "new", "not_invoiced")
    assert lockout["balance_minor"] is None and lockout["roles"] == ["customer"]
    assert (tow["total_minor"], tow["paid_minor"], tow["balance_minor"]) == (
        TOTAL, 10000, TOTAL - 10000)
    assert tow["payment_status"] == "partial" and tow["tow_authority"] == "consent"
    assert tow["invoiced_on"] is not None
    assert result["owed_minor"] == TOTAL - 10000


def test_billing_customer_jobs_are_included(db, shop) -> None:
    driver_customer = person(db, shop.disp, "Sam Driver")
    fleet = create_customer(db, shop.disp, customer_type="commercial", display_name="Acme Fleet")
    job = shop.job("jump_start")
    link(db, job, driver_customer, billing=fleet)
    rows = customer_history(db, shop.billing, customer_id=fleet.id)["jobs"]
    assert [(r["job_id"], r["roles"]) for r in rows] == [(job.id, ["billing"])]
    both = shop.job("lockout")
    link(db, both, fleet, billing=fleet)
    rows = customer_history(db, shop.disp, customer_id=fleet.id)["jobs"]
    assert rows[0]["roles"] == ["customer", "billing"]


def test_money_is_hidden_without_payments_view(db, shop, tow_schedule, monkeypatch) -> None:
    pat = person(db, shop.disp, "Pat Rivera")
    job = invoiced(db, shop)
    link(db, job, pat)
    real = history_module.effective_permissions
    monkeypatch.setattr(
        history_module, "effective_permissions",
        lambda db, actor: real(db, actor) - {"payments.view"},
    )
    result = customer_history(db, shop.disp, customer_id=pat.id)
    assert result["shows_money"] is False and result["owed_minor"] is None
    row = result["jobs"][0]
    assert row["job_id"] == job.id
    assert all(row[k] is None for k in (
        "total_minor", "paid_minor", "balance_minor", "payment_status", "invoiced_on"))


def test_drivers_and_other_companies_are_refused(db, shop, catalog) -> None:
    pat = person(db, shop.disp, "Pat Rivera")
    with pytest.raises(PermissionDenied):
        customer_history(db, shop.driver_ctx[0], customer_id=pat.id)
    rival = Shop(db, slug="b-towing")
    with pytest.raises(JobNotFound):
        customer_history(db, rival.disp, customer_id=pat.id)


def test_http_customer_history(http, db, shop) -> None:
    pat = person(db, shop.disp, "Pat Rivera")
    job = shop.job("lockout")
    link(db, job, pat)
    disp = sign_in(db, shop.disp)
    response = disp.get(f"/customers/{pat.id}/history")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["jobs"][0]["job_number"] == job.number
    assert disp.get(f"/customers/{pat.id}/history?limit=0").status_code == 422
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get(f"/customers/{pat.id}/history").status_code == 403

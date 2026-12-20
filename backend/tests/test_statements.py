# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Account statements: open invoices billed to one customer (read-only)."""

from __future__ import annotations

import pytest
from sqlalchemy import update

from app.authz import PermissionDenied
from app.job_models import Job, JobVehicle
from app.jobs import JobNotFound, create_customer
from app.payments import receivables
from app.statements import _vehicle, statement
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_job_invoicing import completed_tow, issue, shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL, pay


def account(db, shop, name="Sunshine Motor Club"):
    return create_customer(
        db, shop.disp, customer_type="motor_club", display_name=name,
        contacts=[{"kind": "email", "value": "claims@sunshine.example"}],
    )


def billed_to(db, shop, customer, *, as_customer=False):
    job, _ = completed_tow(db, shop)
    column = Job.customer_id if as_customer else Job.billing_customer_id
    db.execute(update(Job).where(Job.id == job.id).values({column: customer.id}))
    db.flush()
    issue(db, shop.owner, job)
    return job


def test_lists_only_open_invoices_billed_to_the_customer(db, shop, tow_schedule) -> None:
    club = account(db, shop)
    other = account(db, shop, name="Fleet Rentals LLC")
    first = billed_to(db, shop, club)
    second = billed_to(db, shop, club)
    paid_off = billed_to(db, shop, club)
    billed_to(db, shop, other)
    pay(db, shop.billing, first, "41.10")
    pay(db, shop.billing, paid_off, "141.10")

    result = statement(db, shop.billing, customer_id=club.id)
    assert result["display_name"] == "Sunshine Motor Club"
    assert result["contacts"] == [{"kind": "email", "value": "claims@sunshine.example"}]
    assert [row["job_number"] for row in result["rows"]] == [first.number, second.number]
    assert [row["balance_minor"] for row in result["rows"]] == [TOTAL - 4110, TOTAL]
    assert result["total_due_minor"] == 2 * TOTAL - 4110
    assert result["bucket_totals_minor"]["0_30"] == 2 * TOTAL - 4110
    assert "vehicle" in result["rows"][0]
    # The statement is a filter of receivables, so the two always agree.
    club_rows = [r for r in receivables(db, shop.billing)["rows"] if r["customer_id"] == club.id]
    assert sum(r["balance_minor"] for r in club_rows) == result["total_due_minor"]


def test_a_job_with_a_separate_billing_customer_is_not_on_the_callers_statement(
    db, shop, tow_schedule
) -> None:
    driver_customer = account(db, shop, name="Pat Rivera")
    club = account(db, shop)
    job = billed_to(db, shop, driver_customer, as_customer=True)
    db.execute(update(Job).where(Job.id == job.id).values(billing_customer_id=club.id))
    db.flush()
    assert statement(db, shop.billing, customer_id=driver_customer.id)["rows"] == []
    assert [r["job_id"] for r in statement(db, shop.billing, customer_id=club.id)["rows"]] == [
        job.id
    ]


def test_with_nothing_owed_the_statement_is_empty(db, shop, tow_schedule) -> None:
    club = account(db, shop)
    result = statement(db, shop.owner, customer_id=club.id)
    assert (result["rows"], result["total_due_minor"]) == ([], 0)


def test_permissions_and_tenancy(db, shop, tow_schedule) -> None:
    club = account(db, shop)
    for actor in (shop.disp, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            statement(db, actor, customer_id=club.id)
    other = Shop(db, "b-towing")
    with pytest.raises(JobNotFound):
        statement(db, other.owner, customer_id=club.id)


def test_http_statement(http, db, shop, tow_schedule) -> None:
    club = account(db, shop)
    billed_to(db, shop, club)
    billing = sign_in(db, shop.billing)
    response = billing.get(f"/customers/{club.id}/statement")
    assert response.status_code == 200, response.text
    assert response.json()["total_due_minor"] == TOTAL
    aging = billing.get("/receivables").json()
    assert aging["rows"][0]["customer_id"] == str(club.id)
    assert sign_in(db, shop.disp).get(f"/customers/{club.id}/statement").status_code == 403


def test_vehicle_line() -> None:
    assert _vehicle(None) is None
    car = JobVehicle(model_year=2014, make="Mazda", model="6", color="Red",
                     plate="ABC123", plate_state="FL")
    assert _vehicle(car) == "2014 Mazda 6 Red, plate FL ABC123"
    assert _vehicle(JobVehicle(plate="XYZ9")) == "Plate XYZ9"
    assert _vehicle(JobVehicle()) is None

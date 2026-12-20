# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Billing can open finished calls to invoice them and record payments (flow check, 2026-12-20).

Before this, billing had no jobs.view_all, so the board fell back to a driver screen and no
job could be opened: the invoice and payment panels were out of reach.
"""

from __future__ import annotations

import pytest

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.customer_history import customer_history
from app.jobs import change_job_status, create_customer, get_job, list_jobs
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, shop  # noqa: F401


def test_billing_lists_and_opens_jobs_but_cannot_dispatch(db, shop) -> None:
    job = shop.job()
    assert job.id in {j.id for j in list_jobs(db, shop.billing)}
    assert get_job(db, shop.billing, job_id=job.id).id == job.id
    with pytest.raises(PermissionDenied):
        assign_job(
            db, shop.billing, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
        )
    with pytest.raises(PermissionDenied):
        change_job_status(
            db,
            shop.billing,
            job_id=job.id,
            expected_version=job.version,
            to_status="cancelled",
            reason="no",
        )


def test_statement_link_only_for_receivables_roles(db, shop) -> None:
    cust = create_customer(db, shop.disp, customer_type="commercial", display_name="Fleet Co")
    assert customer_history(db, shop.billing, customer_id=cust.id)["can_print_statement"] is True
    assert customer_history(db, shop.owner, customer_id=cust.id)["can_print_statement"] is True
    seen = customer_history(db, shop.disp, customer_id=cust.id)
    assert seen["shows_money"] is True and seen["can_print_statement"] is False


def test_http_billing_board(http, db, shop) -> None:
    job = shop.job()
    billing = sign_in(db, shop.billing)
    assert job.number in {row["number"] for row in billing.get("/jobs?limit=200").json()}
    assert billing.get(f"/jobs/{job.id}").status_code == 200
    assert billing.get(f"/jobs/{job.id}/history").status_code == 200
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get("/jobs?limit=200").status_code == 403


def test_http_my_permissions(http, db, shop) -> None:
    other = Shop(db, "b-towing")
    billing = sign_in(db, shop.billing).get("/me/permissions").json()["permissions"]
    assert "jobs.view_all" in billing and "pricing.invoice.issue" in billing
    assert "jobs.dispatch" not in billing and "jobs.edit" not in billing
    driver = sign_in(db, shop.driver_ctx[0])
    assert set(driver.get("/me/permissions").json()["permissions"]) == {
        "jobs.view",
        "jobs.update_status",
    }
    # Another company's path never answers for this member.
    assert driver.other_company(other.company.id).get("/me/permissions").status_code in (403, 404)

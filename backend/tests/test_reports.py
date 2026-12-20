# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Company reports: calls, money invoiced and collected, work per driver (read-only)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.authz import PermissionDenied
from app.fleet_upkeep import company_today
from app.jobs import JobError
from app.reports import MAX_DAYS, summary
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_job_invoicing import shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL, invoiced, pay, refund, void


def today(db, shop):
    return company_today(db, shop.company.id)


def test_counts_calls_money_and_drivers(db, shop, tow_schedule) -> None:
    first = invoiced(db, shop)
    second = invoiced(db, shop)
    pay(db, shop.billing, first, "100.00", method="check")
    refund(db, shop.owner, first, "10.00")
    bounced = pay(db, shop.billing, second, "20.00", method="check")
    void(db, shop.owner, bounced, reason="Check bounced")

    day = today(db, shop)
    report = summary(db, shop.billing, start=day, end=day)

    assert report["calls"] == {
        "total": 2, "completed": 2, "cancelled": 0, "unable_to_service": 0, "open": 0,
        "by_service": {"tow": 2},
    }
    money = report["money"]
    assert (money["invoiced_minor"], money["invoice_count"]) == (2 * TOTAL, 2)
    # The voided check never counts; the refund comes off what was collected.
    assert (money["paid_minor"], money["refunded_minor"], money["collected_minor"]) == (
        10000, 1000, 9000)
    assert money["outstanding_now_minor"] == 2 * TOTAL - 9000
    assert report["days"] == [{
        "date": day, "calls": 2, "invoiced_minor": 2 * TOTAL, "collected_minor": 9000,
    }]
    [driver] = report["drivers"]
    assert driver["driver_id"] == shop.drivers[0].id
    assert (driver["completed_calls"], driver["invoiced_minor"], driver["uninvoiced_calls"]) == (
        2, 2 * TOTAL, 0)
    assert driver["name"]


def test_a_range_without_activity_is_empty_but_still_owed_is_today(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    pay(db, shop.billing, job, "40.00")
    day = today(db, shop)
    report = summary(db, shop.owner, start=day - timedelta(days=7), end=day - timedelta(days=1))
    assert report["calls"]["total"] == 0
    assert (report["money"]["invoiced_minor"], report["money"]["collected_minor"]) == (0, 0)
    assert report["drivers"] == []
    assert len(report["days"]) == 7 and all(d["calls"] == 0 for d in report["days"])
    assert report["money"]["outstanding_now_minor"] == TOTAL - 4000


def test_a_payment_dated_earlier_counts_on_its_own_day(db, shop, tow_schedule) -> None:
    job = invoiced(db, shop)
    day = today(db, shop)
    pay(db, shop.billing, job, "25.00", received_on=(day - timedelta(days=2)).isoformat())
    report = summary(db, shop.billing, start=day - timedelta(days=2), end=day)
    collected = {row["date"]: row["collected_minor"] for row in report["days"]}
    assert collected == {day - timedelta(days=2): 2500, day - timedelta(days=1): 0, day: 0}


def test_another_company_is_never_counted(db, shop, tow_schedule) -> None:
    invoiced(db, shop)
    other = Shop(db, "b-towing")
    day = today(db, shop)
    report = summary(db, other.owner, start=day, end=day)
    assert report["calls"]["total"] == 0
    assert report["money"]["invoiced_minor"] == 0
    assert report["money"]["outstanding_now_minor"] == 0
    assert report["drivers"] == []


def test_needs_the_receivables_permission(db, shop, tow_schedule) -> None:
    day = today(db, shop)
    for actor in (shop.disp, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            summary(db, actor, start=day, end=day)


def test_range_checks(db, shop, tow_schedule) -> None:
    day = today(db, shop)
    with pytest.raises(JobError, match="before the start"):
        summary(db, shop.owner, start=day, end=day - timedelta(days=1))
    with pytest.raises(JobError, match="days or fewer"):
        summary(db, shop.owner, start=day - timedelta(days=MAX_DAYS), end=day)
    assert len(summary(db, shop.owner, start=day - timedelta(days=MAX_DAYS - 1), end=day)["days"]) \
        == MAX_DAYS


def test_http_report(http, db, shop, tow_schedule) -> None:
    invoiced(db, shop)
    day = today(db, shop).isoformat()
    billing = sign_in(db, shop.billing)
    response = billing.get(f"/reports/summary?start={day}&end={day}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["money"]["invoiced_minor"] == TOTAL and body["calls"]["completed"] == 1
    assert billing.get(f"/reports/summary?start={day}").status_code == 422
    assert billing.get("/reports/summary?start=2026-12-02&end=2026-12-01").status_code == 422
    assert sign_in(db, shop.disp).get(f"/reports/summary?start={day}&end={day}").status_code == 403

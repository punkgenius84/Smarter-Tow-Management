# ruff: noqa: F811 - pytest fixtures are imported from tests.test_api
"""Live driver locations: only the driver, only on an active job, dispatch sees latest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.authz import PermissionDenied
from app.field_models import DriverLocation
from app.jobs import JobError
from app.locations import NotOnActiveJob, latest_locations, purge_old, report_location
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture
from tests.test_attachments import assigned_tow
from tests.test_job_invoicing import drive_to

T0 = datetime.now(UTC).replace(microsecond=0)


def active_job(db, shop):
    """A tow the first driver has accepted (an active assignment, not finished)."""
    from tests.pricing_fixtures import publish_owner_tow_schedule, quote_job

    publish_owner_tow_schedule(db, shop.owner)
    job = assigned_tow(db, shop)
    quote_job(db, shop.disp, job, miles="5")
    drive_to(db, shop, job, "accepted")
    return job


def report(db, actor, at=T0, lat=29.187, lng=-82.140, **kw):
    return report_location(db, actor, latitude=lat, longitude=lng, accuracy_m=kw.pop("acc", 12),
                           recorded_at=at, now=kw.pop("now", at), **kw)


def test_driver_on_active_job_reports_and_dispatch_sees_latest(db, shop) -> None:
    job = active_job(db, shop)
    driver = shop.driver_ctx[0]
    row, stored = report(db, driver)
    assert stored and row.job_id == job.id and row.latitude == Decimal("29.187000")
    report(db, driver, at=T0 + timedelta(seconds=30), lat=29.2, now=T0 + timedelta(seconds=30))
    live = latest_locations(db, shop.disp, now=T0 + timedelta(minutes=1))
    assert len(live) == 1
    assert live[0].latitude == Decimal("29.200000") and live[0].job_number == job.number
    assert live[0].display_name == "dee"


def test_reports_are_throttled(db, shop) -> None:
    active_job(db, shop)
    driver = shop.driver_ctx[0]
    report(db, driver)
    _, stored = report(db, driver, at=T0 + timedelta(seconds=3), now=T0 + timedelta(seconds=3))
    assert stored is False
    assert len(db.scalars(select(DriverLocation)).all()) >= 1


def test_nothing_accepted_without_an_active_job(db, shop) -> None:
    assigned_tow(db, shop)  # assigned but never dispatched/accepted: not active
    with pytest.raises(NotOnActiveJob):
        report(db, shop.driver_ctx[1])


def test_only_drivers_report(db, shop) -> None:
    with pytest.raises(PermissionDenied, match="Only drivers"):
        report(db, shop.disp)


@pytest.mark.parametrize("lat, lng", [(91, 0), (0, -181), ("nan", 0), ("abc", 0)])
def test_coordinates_validated(db, shop, lat, lng) -> None:
    active_job(db, shop)
    with pytest.raises(JobError):
        report(db, shop.driver_ctx[0], lat=lat, lng=lng)


def test_clock_skew_refused(db, shop) -> None:
    active_job(db, shop)
    with pytest.raises(JobError, match="clock"):
        report(db, shop.driver_ctx[0], at=T0 - timedelta(hours=1), now=T0)


def test_live_view_needs_fleet_view_and_is_company_scoped(db, shop) -> None:
    other = Shop(db, "b-towing")
    active_job(db, shop)
    report(db, shop.driver_ctx[0])
    assert latest_locations(db, other.disp, now=T0) == []
    with pytest.raises(PermissionDenied):
        latest_locations(db, shop.driver_ctx[1], now=T0)


def test_stale_positions_drop_off_and_purge(db, shop) -> None:
    active_job(db, shop)
    report(db, shop.driver_ctx[0])
    assert latest_locations(db, shop.disp, now=T0 + timedelta(minutes=45)) == []
    removed = purge_old(db, now=T0 + timedelta(days=31))
    assert removed >= 1


def test_http_report_and_live_view(http, db, shop) -> None:
    active_job(db, shop)
    driver = sign_in(db, shop.driver_ctx[0])
    now = datetime.now(UTC).isoformat()
    response = driver.post("/me/location", {"latitude": 29.18, "longitude": -82.14,
                                            "accuracy_m": 8.5, "recorded_at": now})
    assert response.status_code == 200, response.text
    assert response.json() == {"stored": True}
    disp = sign_in(db, shop.disp)
    live = disp.get("/fleet/locations")
    assert live.status_code == 200 and live.json()[0]["latitude"] == 29.18
    assert driver.get("/fleet/locations").status_code == 403

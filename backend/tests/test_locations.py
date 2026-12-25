# ruff: noqa: F811 - pytest fixtures are imported from tests.test_api
"""Live driver locations: only the driver, only on an active job, dispatch sees latest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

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


# ------------------------------------------------------------------ concurrency (commits)


def test_parallel_reports_serialize_and_store_one_point(pg_engine) -> None:
    """Two transactions report at once: the second waits on the driver-row lock, then sees
    the first point and is throttled. Setup rows are committed with raw inserts (no audit or
    event rows, which are append-only) under a unique slug and deleted afterwards."""
    import os
    import threading
    import uuid

    from sqlalchemy import create_engine, delete
    from sqlalchemy.orm import Session

    from app.fleet_models import Driver, Truck
    from app.job_models import Job, JobAssignment
    from app.models import Company, CompanyMembership, User
    from app.tenant import load_active_membership

    engine = create_engine(os.environ["DATABASE_URL"], pool_size=4)
    tag = uuid.uuid4().hex[:10]
    with Session(engine) as s:
        company = Company(name=f"GPS race {tag}", slug=f"gps-race-{tag}")
        user = User(email=f"driver-{tag}@race.test", display_name="racer")
        s.add_all([company, user])
        s.flush()
        member = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
        s.add(member)
        s.flush()
        driver = Driver(company_id=company.id, membership_id=member.id)
        truck = Truck(company_id=company.id, unit_number="R1", truck_class="light",
                      body_type="rollback")
        job = Job(company_id=company.id, number=1, source="phone", service_type="lockout",
                  pickup_address="1 Test St", status="en_route")
        s.add_all([driver, job, truck])
        s.flush()
        s.add(JobAssignment(company_id=company.id, job_id=job.id, driver_id=driver.id,
                            truck_id=truck.id, state="active", activated_at=datetime.now(UTC)))
        s.commit()
        ids = dict(company=company.id, user=user.id, driver=driver.id)

    now = datetime.now(UTC)
    result: dict = {}
    first = Session(engine)
    try:
        actor1 = load_active_membership(first, user_id=ids["user"], company_id=ids["company"])
        _, stored1 = report_location(first, actor1, latitude=1, longitude=1, accuracy_m=5,
                                     recorded_at=now, now=now)
        assert stored1  # holds the driver-row lock until commit

        def second() -> None:
            with Session(engine) as s2:
                actor2 = load_active_membership(s2, user_id=ids["user"],
                                                company_id=ids["company"])
                _, result["stored"] = report_location(
                    s2, actor2, latitude=2, longitude=2, accuracy_m=5, recorded_at=now,
                    now=now + timedelta(seconds=1),
                )
                s2.commit()

        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), "the second report should wait for the first's lock"
        first.commit()
        thread.join(timeout=10)
        assert result == {"stored": False}
        with Session(engine) as s:
            count = s.scalar(select(func.count()).select_from(DriverLocation)
                             .where(DriverLocation.driver_id == ids["driver"]))
        assert count == 1
    finally:
        first.close()
        with Session(engine) as s:
            cid = ids["company"]
            for model in (DriverLocation, JobAssignment, Job, Truck, Driver,
                          CompanyMembership):
                s.execute(delete(model).where(model.company_id == cid))
            s.execute(delete(User).where(User.id == ids["user"]))
            s.execute(delete(Company).where(Company.id == cid))
            s.commit()
        engine.dispose()


def test_the_scheduled_purge_deletes_old_rows_and_keeps_running(db, shop) -> None:
    import threading

    from sqlalchemy.orm import Session

    from app.locations import LocationPurger, purge_pass

    active_job(db, shop)
    report(db, shop.driver_ctx[0])

    def factory():
        return Session(bind=db.connection(), join_transaction_mode="create_savepoint")

    assert purge_pass(factory, now=T0 + timedelta(days=1)) == 0  # not old yet
    assert purge_pass(factory, now=T0 + timedelta(days=31)) >= 1

    # The background loop survives a failed pass and keeps going until stopped.
    passes = threading.Event()
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database briefly unavailable")
        if len(calls) >= 3:
            passes.set()
        return Session(bind=db.connection(), join_transaction_mode="create_savepoint")

    purger = LocationPurger(flaky, interval=0.01, first_delay=0)
    purger.start()
    try:
        assert passes.wait(5)
    finally:
        purger.stop()

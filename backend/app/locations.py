"""Live driver locations (Milestone 3; owner decision 2026-12-08: live driver GPS).

Privacy rules, enforced here rather than trusted to the app:

- Only a driver reports, and only their **own** position (resolved from the session, never a
  driver id from the browser).
- Only while they hold an **active** assignment on a job that isn't finished; the position is
  tied to that job. Off the clock, nothing is accepted.
- The app shares only after the driver turns sharing on and the browser grants permission.
  Browsers can't track a closed or backgrounded page reliably, and the app doesn't claim to.
- Dispatch (``fleet.view``) sees each driver's **latest** position from the last 30 minutes.
- Rows are deleted after ``LOCATION_RETENTION_DAYS``. The web app runs that purge on a
  schedule (``LocationPurger``, every ``PURGE_INTERVAL``); ``python -m app.locations purge``
  runs it once by hand.
"""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.assignments import _actor_driver
from app.authz import PermissionDenied, require_permission
from app.field_models import LOCATION_RETENTION_DAYS, DriverLocation
from app.fleet_models import Driver
from app.job_models import TERMINAL_STATUSES, AssignmentState, Job, JobAssignment
from app.jobs import JobError
from app.models import CompanyMembership, User
from app.tenant import TenantContext, scope_to_company

FLEET_VIEW = "fleet.view"
MIN_INTERVAL_SECONDS = 10
MAX_CLOCK_SKEW = timedelta(minutes=10)
LIVE_WINDOW = timedelta(minutes=30)
PURGE_INTERVAL = timedelta(hours=6)
PURGE_FIRST_DELAY = timedelta(minutes=1)

logger = logging.getLogger("stm.locations")


class NotOnActiveJob(JobError):
    """Location sharing is only for drivers working an active job."""


@dataclass(frozen=True)
class LiveLocation:
    driver_id: UUID
    display_name: str
    job_id: UUID
    job_number: int
    job_status: str
    latitude: Decimal
    longitude: Decimal
    accuracy_m: int | None
    recorded_at: datetime
    received_at: datetime


def _coordinate(value: object, low: int, high: int, name: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise JobError(f"{name} must be a number.") from exc
    if not number.is_finite() or not low <= number <= high:
        raise JobError(f"{name} must be between {low} and {high}.")
    return number.quantize(Decimal("0.000001"))


def report_location(
    db: Session,
    actor: TenantContext,
    *,
    latitude: object,
    longitude: object,
    accuracy_m: float | None,
    recorded_at: datetime,
    now: datetime | None = None,
) -> tuple[DriverLocation | None, bool]:
    """Store the actor's position. Returns ``(row, stored)``; too-frequent reports are skipped."""
    driver = _actor_driver(db, actor)
    if driver is None:
        raise PermissionDenied("Only drivers share their location.")
    lat = _coordinate(latitude, -90, 90, "Latitude")
    lng = _coordinate(longitude, -180, 180, "Longitude")
    accuracy = None
    if accuracy_m is not None:
        if not 0 <= float(accuracy_m) <= 100000:
            raise JobError("Accuracy must be between 0 and 100000 metres.")
        accuracy = round(float(accuracy_m))
    current = now or datetime.now(UTC)
    if recorded_at.tzinfo is None or abs(recorded_at - current) > MAX_CLOCK_SKEW:
        raise JobError("The position's time is too far from now; check the phone's clock.")
    job = db.scalar(
        select(Job)
        .join(JobAssignment, (JobAssignment.job_id == Job.id)
              & (JobAssignment.company_id == Job.company_id))
        .where(
            JobAssignment.company_id == actor.company_id,
            JobAssignment.driver_id == driver.id,
            JobAssignment.state == AssignmentState.ACTIVE.value,
            Job.status.not_in([s.value for s in TERMINAL_STATUSES]),
        )
    )
    if job is None:
        raise NotOnActiveJob("Your location is shared only while you're working an active job.")
    # Serialize reports per driver on the driver row, so parallel requests can't all pass
    # the interval check against the same previous point.
    db.execute(select(Driver.id).where(Driver.id == driver.id).with_for_update())
    last = db.scalar(
        select(func.max(DriverLocation.received_at)).where(
            DriverLocation.company_id == actor.company_id, DriverLocation.driver_id == driver.id
        )
    )
    if last is not None and current - last < timedelta(seconds=MIN_INTERVAL_SECONDS):
        return None, False
    row = DriverLocation(
        company_id=actor.company_id, driver_id=driver.id, job_id=job.id,
        latitude=lat, longitude=lng, accuracy_m=accuracy, recorded_at=recorded_at,
        received_at=current,
    )
    db.add(row)
    db.flush()
    return row, True


def latest_locations(
    db: Session, actor: TenantContext, *, now: datetime | None = None
) -> list[LiveLocation]:
    """Each driver's most recent position from the last 30 minutes (dispatch view)."""
    require_permission(db, actor, FLEET_VIEW)
    since = (now or datetime.now(UTC)) - LIVE_WINDOW
    latest = (
        scope_to_company(
            select(DriverLocation)
            .where(DriverLocation.received_at >= since)
            .order_by(
                DriverLocation.driver_id,
                DriverLocation.received_at.desc(),
                DriverLocation.id.desc(),
            )
            .distinct(DriverLocation.driver_id),
            DriverLocation,
            actor,
        )
    ).subquery()
    rows = db.execute(
        select(latest, User.display_name, Job.number, Job.status)
        .join(
            Driver,
            (Driver.id == latest.c.driver_id) & (Driver.company_id == latest.c.company_id),
        )
        .join(CompanyMembership, CompanyMembership.id == Driver.membership_id)
        .join(User, User.id == CompanyMembership.user_id)
        .join(Job, (Job.id == latest.c.job_id) & (Job.company_id == latest.c.company_id))
        .where(Driver.company_id == actor.company_id)
        .order_by(User.display_name)
    ).all()
    return [
        LiveLocation(
            driver_id=r.driver_id, display_name=r.display_name, job_id=r.job_id,
            job_number=r.number, job_status=r.status, latitude=r.latitude,
            longitude=r.longitude, accuracy_m=r.accuracy_m, recorded_at=r.recorded_at,
            received_at=r.received_at,
        )
        for r in rows
    ]


def purge_old(db: Session, *, now: datetime | None = None,
              days: int = LOCATION_RETENTION_DAYS) -> int:
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)
    result = db.execute(delete(DriverLocation).where(DriverLocation.received_at < cutoff))
    return result.rowcount or 0


def purge_pass(session_factory: Callable[[], Session], *, now: datetime | None = None) -> int:
    """One scheduled purge: delete expired rows in their own session and commit."""
    with session_factory() as db:
        removed = purge_old(db, now=now)
        db.commit()
    logger.info("Location purge removed old rows", extra={"rows_removed": removed})
    return removed


class LocationPurger:
    """Background thread that deletes expired location rows on a schedule.

    Every web process runs one; the delete is idempotent, so several replicas are safe. A
    failed pass is logged at ERROR ("Location purge failed") and the next pass retries.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        *,
        interval: float = PURGE_INTERVAL.total_seconds(),
        first_delay: float = PURGE_FIRST_DELAY.total_seconds(),
    ) -> None:
        self._factory = session_factory
        self._interval = interval
        self._first_delay = first_delay
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="location-purger", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        wait = self._first_delay
        while not self._stop.wait(wait):
            try:
                purge_pass(self._factory)
            except Exception:  # keep the loop alive; the next pass retries
                logger.exception("Location purge failed")
            wait = self._interval


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["purge"]:
        print("usage: python -m app.locations purge", file=sys.stderr)
        return 2
    from app.db import SessionLocal

    with SessionLocal() as db:
        removed = purge_old(db)
        db.commit()
    print(f"Deleted {removed} location rows older than {LOCATION_RETENTION_DAYS} days.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

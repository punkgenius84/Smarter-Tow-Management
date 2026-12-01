"""Paper back-entry of calls taken during an outage (issue #55).

``received_at`` is when the company received the call; ``created_at`` and the event's
``occurred_at`` stay the server's entry time. ``paper_ref`` (the run-sheet reference) is
unique per company so a paper call is entered exactly once. Back-entry never rewrites
existing history or financial snapshots, and neither field can be edited later.
"""

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.job_models import Job, JobEvent
from app.job_pricing import send_estimate
from app.jobs import (
    IdempotencyConflict,
    JobConflict,
    JobError,
    create_job,
    list_jobs,
    update_job_details,
)
from app.pricing_models import PricingSnapshot
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.scratch_db import BACKEND, _with_db
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def db_now(db) -> datetime:
    return db.scalar(select(func.now()))


def call(db, actor, address="1 Main St", **extra):
    return create_job(
        db, actor, source="phone", service_type="lockout", pickup_address=address, **extra
    )


def paper(db, actor, ago=timedelta(hours=3), ref="2026-12-01 A-07", **extra):
    return call(db, actor, received_at=db_now(db) - ago, paper_ref=ref, **extra)


def created_event(db, job) -> JobEvent:
    return db.scalar(
        select(JobEvent).where(JobEvent.job_id == job.id, JobEvent.event_type == "job_created")
    )


# ------------------------------------------------------------------ semantics


def test_live_intake_is_received_when_it_is_entered(db: Session, shop) -> None:
    job = call(db, shop.disp)
    db.refresh(job)
    assert job.received_at == job.created_at and job.paper_ref is None
    assert created_event(db, job).reported_at is None


def test_paper_call_keeps_its_received_time_and_the_server_entry_time(db: Session, shop) -> None:
    now = db_now(db)
    received = now - timedelta(hours=3, minutes=12)
    job = call(db, shop.disp, received_at=received, paper_ref="  2026-12-01   A-07 ")
    db.refresh(job)
    assert job.received_at == received
    assert job.received_at.utcoffset() == timedelta(0)
    assert job.created_at == now  # the server's entry time is untouched
    assert job.paper_ref == "2026-12-01 A-07"
    event = created_event(db, job)
    assert event.reported_at == received
    assert event.occurred_at >= now
    assert event.payload["back_entry"] == {
        "received_at": received.astimezone(UTC).isoformat(),
        "paper_ref": "2026-12-01 A-07",
    }


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"received_at": "set"}, "both received_at"),
        ({"paper_ref": "A-07"}, "both received_at"),
        ({"received_at": datetime(2026, 12, 1, 9, 0), "paper_ref": "A-07"}, "timezone-aware"),
        ({"received_at": "future", "paper_ref": "A-07"}, "future"),
        ({"received_at": "too_old", "paper_ref": "A-07"}, "more than 7 days"),
        ({"received_at": "set", "paper_ref": "A;07<script>"}, "paper_ref must be"),
        ({"received_at": "set", "paper_ref": "x" * 41}, "paper_ref must be"),
        ({"received_at": "set", "paper_ref": "  "}, "paper_ref must be"),
    ],
)
def test_back_entry_is_validated(db: Session, shop, extra, message) -> None:
    now = db_now(db)
    values = {
        "set": now - timedelta(hours=1),
        "future": now + timedelta(minutes=10),
        "too_old": now - timedelta(days=7, minutes=1),
    }
    resolved = {k: values.get(v, v) if isinstance(v, str) else v for k, v in extra.items()}
    if "paper_ref" in extra:
        resolved["paper_ref"] = extra["paper_ref"]
    with pytest.raises(JobError, match=message):
        call(db, shop.disp, **resolved)
    assert (
        db.scalar(select(func.count()).select_from(Job).where(Job.company_id == shop.company.id))
        == 0
    )


def test_small_clock_skew_and_a_six_day_old_call_are_accepted(db: Session, shop) -> None:
    now = db_now(db)
    call(db, shop.disp, received_at=now + timedelta(minutes=1), paper_ref="skew-1")
    call(db, shop.disp, received_at=now - timedelta(days=6, hours=23), paper_ref="old-1")


def test_reported_at_must_agree_with_received_at(db: Session, shop) -> None:
    received = db_now(db) - timedelta(hours=1)
    with pytest.raises(JobError, match="received_at only"):
        call(
            db,
            shop.disp,
            received_at=received,
            paper_ref="A-08",
            reported_at=received - timedelta(minutes=5),
        )
    call(db, shop.disp, received_at=received, paper_ref="A-08", reported_at=received)


# ------------------------------------------------------------------ exactly once


def test_a_paper_call_can_only_be_entered_once(db: Session, shop) -> None:
    first = paper(db, shop.disp, ref="Sheet 3 #12")
    with pytest.raises(JobConflict, match=rf"already entered as job #{first.number}"):
        paper(db, shop.owner, ago=timedelta(hours=2), ref="Sheet 3 #12", address="Other St")


def test_paper_refs_are_per_company(db: Session, shop) -> None:
    other = Shop(db, slug="b-towing")
    mine = paper(db, shop.disp, ref="A-01")
    theirs = paper(db, other.disp, ref="A-01")
    assert mine.id != theirs.id and theirs.company_id == other.company.id
    assert [j.id for j in list_jobs(db, shop.disp)] == [mine.id]


def test_retrying_a_back_entry_with_its_key_replays_it(db: Session, shop) -> None:
    received = db_now(db) - timedelta(hours=2)
    first = call(
        db, shop.disp, received_at=received, paper_ref="A-09", idempotency_key="paper-retry-01"
    )
    # The same instant written with another UTC offset is the same request.
    eastern = received.astimezone(timezone(timedelta(hours=-5)))
    again = call(
        db, shop.disp, received_at=eastern, paper_ref="A-09", idempotency_key="paper-retry-01"
    )
    assert again.id == first.id
    with pytest.raises(IdempotencyConflict):
        call(
            db,
            shop.disp,
            received_at=received - timedelta(minutes=30),
            paper_ref="A-09",
            idempotency_key="paper-retry-01",
        )


def test_create_job_key_covers_reported_at(db: Session, shop) -> None:
    """A keyed retry with a different reported time is a conflict, not a silent replay."""
    reported = db_now(db) - timedelta(minutes=20)
    first = call(db, shop.disp, reported_at=reported, idempotency_key="reported-key-01")
    same_instant = reported.astimezone(timezone(timedelta(hours=-5)))
    assert call(db, shop.disp, reported_at=same_instant, idempotency_key="reported-key-01").id == (
        first.id
    )
    with pytest.raises(IdempotencyConflict):
        call(
            db,
            shop.disp,
            reported_at=reported - timedelta(minutes=5),
            idempotency_key="reported-key-01",
        )
    with pytest.raises(IdempotencyConflict):
        call(db, shop.disp, idempotency_key="reported-key-01")


# ------------------------------------------------------------------ ordering and immutability


def test_job_board_orders_by_when_the_call_was_received(db: Session, shop) -> None:
    live = call(db, shop.disp, address="Live call")
    earlier = paper(db, shop.disp, ago=timedelta(hours=5), ref="A-10", address="Paper 5h ago")
    later = paper(db, shop.disp, ago=timedelta(hours=1), ref="A-11", address="Paper 1h ago")
    assert earlier.number > live.number  # numbered in entry order...
    assert [j.id for j in list_jobs(db, shop.disp)] == [
        live.id,
        later.id,
        earlier.id,
    ]  # ...shown by time


def test_received_time_and_paper_ref_cannot_be_edited(db: Session, shop) -> None:
    job = paper(db, shop.disp, ref="A-12")
    for field, value in (("received_at", db_now(db)), ("paper_ref", "A-99")):
        with pytest.raises(JobError, match="Unknown job field"):
            update_job_details(
                db, shop.disp, job_id=job.id, expected_version=job.version, changes={field: value}
            )


def test_back_entry_does_not_touch_existing_history_or_snapshots(db: Session, shop) -> None:
    publish_owner_tow_schedule(db, shop.owner)
    existing = create_job(
        db,
        shop.disp,
        source="phone",
        service_type="tow",
        tow_authority="consent",
        pickup_address="9 Old Rd",
    )
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=existing.id,
        loaded_miles="7.30",
        loaded_miles_source="dispatcher_entered",
    )
    events_before = db.execute(
        select(JobEvent.id, JobEvent.event_type, JobEvent.occurred_at, JobEvent.payload)
        .where(JobEvent.company_id == shop.company.id)
        .order_by(JobEvent.seq)
    ).all()
    snapshot_before = (estimate.payload_sha256, estimate.total_minor, dict(estimate.payload))
    db.refresh(existing)
    job_before = (existing.version, existing.received_at, existing.created_at)

    paper(db, shop.disp, ago=timedelta(days=1), ref="A-13")

    events_after = db.execute(
        select(JobEvent.id, JobEvent.event_type, JobEvent.occurred_at, JobEvent.payload)
        .where(JobEvent.company_id == shop.company.id)
        .order_by(JobEvent.seq)
    ).all()
    assert events_after[: len(events_before)] == events_before
    assert len(events_after) == len(events_before) + 1
    db.expire_all()
    snap = db.get(PricingSnapshot, estimate.id)
    assert (snap.payload_sha256, snap.total_minor, dict(snap.payload)) == snapshot_before
    db.refresh(existing)
    assert (existing.version, existing.received_at, existing.created_at) == job_before


def test_the_database_refuses_a_received_time_after_entry(db: Session, shop) -> None:
    job = paper(db, shop.disp, ref="A-14")
    with pytest.raises(Exception, match="ck_job_received_not_future"):
        with db.begin_nested():
            db.execute(
                text("UPDATE jobs SET received_at = created_at + interval '1 hour' WHERE id = :j"),
                {"j": job.id},
            )


# ------------------------------------------------------------------ migration backfill


def test_migration_backfills_existing_jobs_and_rolls_back() -> None:
    admin = os.getenv("STM_DB_ADMIN_URL")
    if not admin or not os.getenv("MIGRATION_DATABASE_URL"):
        pytest.skip("needs STM_DB_ADMIN_URL and MIGRATION_DATABASE_URL (set in CI)")
    name = f"stm_mig_{uuid.uuid4().hex[:10]}"
    engine = create_engine(admin, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    env = {
        **os.environ,
        "STM_DB_ADMIN_URL": _with_db(admin, name),
        "MIGRATION_DATABASE_URL": _with_db(os.environ["MIGRATION_DATABASE_URL"], name),
        "DATABASE_URL": _with_db(os.environ["DATABASE_URL"], name),
    }

    def run(*command):
        done = subprocess.run(command, cwd=BACKEND, env=env, capture_output=True, text=True)
        assert done.returncode == 0, (command, done.stderr[-2000:])

    scratch = create_engine(make_url(_with_db(admin, name)))
    try:
        run(sys.executable, "-m", "app.db_roles", "bootstrap")
        run("alembic", "upgrade", "0014_customer_idempotency")
        with scratch.begin() as conn:
            company = conn.execute(
                text(
                    "INSERT INTO companies (id, name, slug)"
                    " VALUES (gen_random_uuid(), 'Old', 'old') RETURNING id"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO jobs (id, company_id, number, source, service_type,"
                    " pickup_address, created_at)"
                    " VALUES (gen_random_uuid(), :c, 1, 'phone', 'lockout', '1 Old St',"
                    " now() - interval '30 days')"
                ),
                {"c": company},
            )
        run("alembic", "upgrade", "head")
        with scratch.connect() as conn:
            row = conn.execute(text("SELECT received_at = created_at, paper_ref FROM jobs")).one()
            assert row == (True, None)
        run("alembic", "downgrade", "0014_customer_idempotency")
        with scratch.connect() as conn:
            columns = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = 'jobs'"
                    " AND column_name IN ('received_at', 'paper_ref')"
                )
            ).all()
            assert columns == []
            assert conn.execute(text("SELECT count(*) FROM jobs")).scalar_one() == 1
    finally:
        scratch.dispose()
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        engine.dispose()

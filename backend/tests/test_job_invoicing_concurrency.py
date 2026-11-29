"""Two-connection races on invoice issuance (step 5b).

Two clerks issue the same completed job's invoice at once: exactly one invoice exists,
and the other gets ``JobConflict`` (job row lock plus ``expected_version``, backed by the
one-invoice-per-job unique index). Two retries with the same idempotency key both return
that one invoice. COMMITs, so it uses its own company; snapshots, measurements and events
are append-only and stay behind.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.fleet_models import Driver
from app.job_invoicing import correct_odometer_reading, issue_invoice, record_odometer_reading
from app.jobs import JobConflict, change_job_status, create_job, set_job_vehicle
from app.models import CompanyMembership, MembershipRole, Role
from app.pricing_models import JobMeasurement, JobPriceLink, PricingSnapshot
from app.tenant import load_active_membership
from tests.pricing_fixtures import publish_owner_tow_schedule, quote_job
from tests.test_assignments import KNOWN_CAR
from tests.test_assignments_concurrency import yard  # noqa: F401 - fixture


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=4)
    yield eng
    eng.dispose()


def _move(s, actor, job, to):
    version = s.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id})
    change_job_status(s, actor, job_id=job.id, expected_version=version, to_status=to)


def _completed_job(engine, yard):  # noqa: F811
    """Commit a completed tow with both odometer readings; return (owner uid, job id, version)."""
    company = yard["company"]
    with Session(engine) as s:
        owner_uid = s.scalar(
            select(CompanyMembership.user_id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(Role, Role.id == MembershipRole.role_id)
            .where(Role.company_id == company, Role.key == "owner")
        )
        owner = load_active_membership(s, user_id=owner_uid, company_id=company)
        publish_owner_tow_schedule(s, owner)
        disp = load_active_membership(s, user_id=yard["dispatchers"][0], company_id=company)
        driver_id = yard["drivers"][0]
        driver_uid = s.scalar(
            select(CompanyMembership.user_id)
            .join(Driver, Driver.membership_id == CompanyMembership.id)
            .where(Driver.id == driver_id)
        )
        driver = load_active_membership(s, user_id=driver_uid, company_id=company)
        job = create_job(
            s,
            disp,
            source="phone",
            service_type="tow",
            tow_authority="consent",
            pickup_address="1 Race Way",
        )
        set_job_vehicle(
            s, disp, job_id=job.id, expected_version=job.version, vehicle=dict(KNOWN_CAR)
        )
        s.refresh(job)
        assign_job(
            s,
            disp,
            job_id=job.id,
            driver_id=driver_id,
            truck_id=yard["trucks"][0],
            override_reason="race fixture truck has no recorded capacity",
        )
        quote_job(s, disp, job)
        _move(s, disp, job, "dispatched")
        for step in ("accepted", "en_route", "on_scene", "loaded"):
            _move(s, driver, job, step)
        record_odometer_reading(s, driver, job_id=job.id, stage="loaded", reading="1000.0")
        _move(s, driver, job, "en_route_to_dest")
        _move(s, driver, job, "at_dest")
        record_odometer_reading(s, driver, job_id=job.id, stage="at_dest", reading="1007.3")
        _move(s, driver, job, "completed")
        version = s.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id})
        s.commit()
        return owner_uid, job.id, version


def _race(engine, company, owner_uid, job_id, version, keys):
    barrier = threading.Barrier(2)

    def attempt(key):
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '10s'"))
            actor = load_active_membership(s, user_id=owner_uid, company_id=company)
            barrier.wait()
            try:
                invoice = issue_invoice(
                    s,
                    actor,
                    job_id=job_id,
                    expected_version=version,
                    miles_source="odometer",
                    idempotency_key=key,
                )
                s.commit()
                return str(invoice.id)
            except JobConflict:
                s.rollback()
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(attempt, keys))


def _invoices(engine, job_id):
    with Session(engine) as s:
        rows = s.scalars(
            select(PricingSnapshot.id).where(
                PricingSnapshot.job_id == job_id,
                PricingSnapshot.document_type == "invoice_issued",
            )
        ).all()
        s.execute(delete(JobPriceLink).where(JobPriceLink.job_id == job_id))
        s.commit()
        return [str(r) for r in rows]


def test_two_invoice_issues_on_one_job(engine, yard) -> None:  # noqa: F811
    owner_uid, job_id, version = _completed_job(engine, yard)
    out = _race(engine, yard["company"], owner_uid, job_id, version, [None, None])
    invoices = _invoices(engine, job_id)
    assert len(invoices) == 1
    assert sorted(out) == sorted(["conflict", invoices[0]]), out


def test_same_idempotency_key_twice_returns_one_invoice(engine, yard) -> None:  # noqa: F811
    owner_uid, job_id, version = _completed_job(engine, yard)
    out = _race(
        engine, yard["company"], owner_uid, job_id, version, ["inv-race-0001", "inv-race-0001"]
    )
    invoices = _invoices(engine, job_id)
    assert len(invoices) == 1
    assert out == [invoices[0], invoices[0]], out


def test_two_corrections_of_one_reading(engine, yard) -> None:  # noqa: F811
    """Both correct the same reading: one supersedes it, the other gets JobConflict."""
    owner_uid, job_id, _ = _completed_job(engine, yard)
    company = yard["company"]
    with Session(engine) as s:
        original = s.scalar(
            select(JobMeasurement).where(
                JobMeasurement.job_id == job_id, JobMeasurement.kind == "odometer_at_dest"
            )
        )
        original_id = original.id
    barrier = threading.Barrier(2)

    def attempt(value):
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '10s'"))
            actor = load_active_membership(s, user_id=owner_uid, company_id=company)
            barrier.wait()
            try:
                correct_odometer_reading(
                    s,
                    actor,
                    job_id=job_id,
                    stage="at_dest",
                    corrects_id=original_id,
                    reading=value,
                    reason="race",
                )
                s.commit()
                return "ok"
            except JobConflict:
                s.rollback()
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(attempt, ["1008.0", "1009.0"]))
    assert sorted(out) == ["conflict", "ok"], out
    with Session(engine) as s:
        corrections = s.scalars(
            select(JobMeasurement).where(JobMeasurement.supersedes_id == original_id)
        ).all()
        assert len(corrections) == 1


def test_parallel_pin_guesses_cannot_exceed_the_budget(engine, yard, monkeypatch) -> None:  # noqa: F811
    """10 simultaneous wrong PINs: at most MAX_FAILURES are ever checked against the hash."""
    import app.price_approval as pa
    from app.job_pricing import create_schedule_draft
    from tests.pricing_fixtures import EPOCH, OWNER_TOW_RULES, approve

    company = yard["company"]
    with Session(engine) as s:
        owner_uid = s.scalar(
            select(CompanyMembership.user_id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(Role, Role.id == MembershipRole.role_id)
            .where(Role.company_id == company, Role.key == "owner")
        )
        owner = load_active_membership(s, user_id=owner_uid, company_id=company)
        approve(s, owner)
        version = create_schedule_draft(
            s,
            owner,
            schedule_key="burst",
            service_types=["tow"],
            effective_from=EPOCH,
            rules=OWNER_TOW_RULES,
        ).id
        s.commit()
    checked, lock = [], threading.Lock()
    real = pa._hash_check

    def counting(pin, stored):
        with lock:
            checked.append(pin)
        return real(pin, stored)

    monkeypatch.setattr(pa, "_hash_check", counting)
    barrier = threading.Barrier(10)

    def guess(_):
        with Session(engine) as s:
            actor = load_active_membership(s, user_id=owner_uid, company_id=company)
            barrier.wait()
            try:
                from app.job_pricing import publish_schedule

                publish_schedule(
                    s, actor, version_id=version, approval=pa.PinApproval(owner_uid, "000000")
                )
                return "published"
            except pa.PriceApprovalFailed:
                return "refused"

    with ThreadPoolExecutor(max_workers=10) as pool:
        out = list(pool.map(guess, range(10)))
    assert out == ["refused"] * 10
    assert len(checked) <= pa.MAX_FAILURES, len(checked)

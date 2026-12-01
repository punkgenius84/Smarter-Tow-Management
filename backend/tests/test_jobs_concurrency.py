"""Two-transaction PostgreSQL tests: job numbers and idempotent creates under concurrency.

Like ``test_authz_concurrency.py`` these COMMIT, so they use unique names and remove the
role/catalog rows afterwards. Jobs and their append-only events can't be deleted, so they
(and the company and users they reference) stay behind under a random company name.
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session

from app.authz import provision_company_roles, sync_permission_catalog
from app.job_models import Job, JobEvent
from app.jobs import IdempotencyConflict, JobConflict, change_job_status, create_job
from app.models import (
    Company,
    CompanyMembership,
    MembershipRole,
    Permission,
    Role,
    RoleTemplate,
    User,
    role_permissions,
    role_template_permissions,
)
from app.tenant import load_active_membership


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=12, max_overflow=4)
    yield eng
    eng.dispose()


@pytest.fixture
def desk(engine):
    """A committed company with two dispatchers."""
    tag = uuid.uuid4().hex[:10]
    with Session(engine) as s:
        catalog_existed = s.scalar(select(Permission.id).limit(1)) is not None
        sync_permission_catalog(s)
        company = Company(name=f"Jobs race {tag}", slug=f"jobs-race-{tag}")
        s.add(company)
        s.flush()
        provision_company_roles(s, company_id=company.id, actor_user_id=None)
        role = s.scalar(select(Role).where(Role.company_id == company.id, Role.key == "dispatcher"))
        users = []
        for name in ("one", "two"):
            user = User(email=f"{name}-{tag}@race.test", display_name=name)
            s.add(user)
            s.flush()
            m = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
            s.add(m)
            s.flush()
            s.add(MembershipRole(company_id=company.id, membership_id=m.id, role_id=role.id))
            users.append(user.id)
        s.commit()
        company_id = company.id
    yield company_id, users
    with Session(engine) as s:
        role_ids = select(Role.id).where(Role.company_id == company_id)
        s.execute(delete(MembershipRole).where(MembershipRole.company_id == company_id))
        s.execute(delete(role_permissions).where(role_permissions.c.role_id.in_(role_ids)))
        s.execute(delete(Role).where(Role.company_id == company_id))
        if not catalog_existed:
            s.execute(delete(role_template_permissions))
            s.execute(delete(RoleTemplate))
            s.execute(delete(Permission))
        s.commit()


def _create(engine, company_id, user_id, **kwargs):
    with Session(engine) as s:
        actor = load_active_membership(s, user_id=user_id, company_id=company_id)
        job = create_job(
            s,
            actor,
            source="phone",
            service_type="lockout",
            pickup_address=kwargs.pop("pickup_address", "1 Race Way"),
            **kwargs,
        )
        s.commit()
        return job.id, job.number


def test_concurrent_creates_get_distinct_consecutive_numbers(engine, desk) -> None:
    company_id, (u1, u2) = desk
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda i: _create(engine, company_id, (u1, u2)[i % 2]), range(20)))
    numbers = sorted(n for _, n in results)
    assert numbers == list(range(1, 21))


def test_concurrent_retries_with_one_key_create_one_job(engine, desk) -> None:
    company_id, (u1, _u2) = desk
    barrier = threading.Barrier(8)

    def retry(_):
        barrier.wait()
        return _create(engine, company_id, u1, idempotency_key="flaky-phone-retry-1")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(retry, range(8)))
    assert len({job_id for job_id, _ in results}) == 1
    with Session(engine) as s:
        assert s.scalar(select(Job.id).where(Job.company_id == company_id, Job.number > 1)) is None
        keyed = s.scalars(
            select(JobEvent.id).where(
                JobEvent.company_id == company_id,
                JobEvent.idempotency_key == "flaky-phone-retry-1",
            )
        ).all()
        assert len(keyed) == 1


def test_concurrent_key_reuse_with_different_payload_conflicts(engine, desk) -> None:
    company_id, (u1, _u2) = desk
    barrier = threading.Barrier(2)

    def attempt(address):
        barrier.wait()
        try:
            return _create(
                engine,
                company_id,
                u1,
                idempotency_key="flaky-phone-retry-2",
                pickup_address=address,
            )
        except IdempotencyConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ["1 Race Way", "2 Other Rd"]))
    assert outcomes.count("conflict") == 1, outcomes


def test_second_create_waits_for_the_first_and_takes_the_next_number(engine, desk) -> None:
    """Deterministic: while one create is uncommitted, another must block, not guess."""
    company_id, (u1, u2) = desk
    outcome: dict[str, object] = {}
    started = threading.Event()
    s1 = Session(engine)
    try:
        actor1 = load_active_membership(s1, user_id=u1, company_id=company_id)
        first_number = create_job(
            s1, actor1, source="phone", service_type="lockout", pickup_address="A"
        ).number

        def second() -> None:
            started.set()
            try:
                outcome["number"] = _create(engine, company_id, u2)[1]
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion message
                outcome["number"] = f"error: {type(exc).__name__}: {exc}"

        thread = threading.Thread(target=second)
        thread.start()
        assert started.wait(10)
        thread.join(timeout=1.0)
        outcome["blocked"] = thread.is_alive()
        s1.commit()
        thread.join(timeout=15)
        assert not thread.is_alive()
    finally:
        s1.close()
    assert first_number == 1
    assert outcome == {"blocked": True, "number": 2}, outcome


def _status(engine, company_id, user_id, job_id, **kwargs):
    with Session(engine) as s:
        actor = load_active_membership(s, user_id=user_id, company_id=company_id)
        try:
            job = change_job_status(s, actor, job_id=job_id, **kwargs)
            s.commit()
            return ("ok", job.status, job.version)
        except JobConflict as exc:
            s.rollback()
            return ("conflict", type(exc).__name__)


def test_two_dispatchers_same_version_exactly_one_wins(engine, desk) -> None:
    company_id, (u1, u2) = desk
    job_id, _ = _create(engine, company_id, u1)
    barrier = threading.Barrier(2)

    def attempt(args):
        user, target, reason = args
        barrier.wait()
        return _status(
            engine, company_id, user, job_id, expected_version=1, to_status=target, reason=reason
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, [(u1, "on_hold", None), (u2, "cancelled", "dup")]))
    assert sorted(o[0] for o in outcomes) == ["conflict", "ok"], outcomes
    assert [o for o in outcomes if o[0] == "conflict"][0][1] == "JobConflict"
    with Session(engine) as s:
        changes = s.scalars(
            select(JobEvent.id).where(
                JobEvent.job_id == job_id, JobEvent.event_type == "status_changed"
            )
        ).all()
        assert len(changes) == 1


def test_concurrent_status_retries_with_one_key_apply_once(engine, desk) -> None:
    company_id, (u1, _u2) = desk
    job_id, _ = _create(engine, company_id, u1)
    barrier = threading.Barrier(6)

    def retry(_):
        barrier.wait()
        return _status(
            engine,
            company_id,
            u1,
            job_id,
            expected_version=1,
            to_status="on_hold",
            idempotency_key="phone-retry-hold-1",
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(retry, range(6)))
    assert outcomes == [("ok", "on_hold", 2)] * 6, outcomes
    with Session(engine) as s:
        changes = s.scalars(
            select(JobEvent.id).where(
                JobEvent.job_id == job_id, JobEvent.event_type == "status_changed"
            )
        ).all()
        assert len(changes) == 1


# ------------------------------------------------------------------ paper back-entry (#55)


def _two_hours_ago():
    from datetime import UTC, datetime, timedelta

    return datetime.now(UTC) - timedelta(hours=2)


def _paper(engine, company_id, user_id, ref, received, key=None, address="1 Paper Rd"):
    from sqlalchemy import text

    with Session(engine) as s:
        s.execute(text("SET lock_timeout = '10s'"))
        actor = load_active_membership(s, user_id=user_id, company_id=company_id)
        try:
            job = create_job(
                s,
                actor,
                source="phone",
                service_type="lockout",
                pickup_address=address,
                received_at=received,
                paper_ref=ref,
                idempotency_key=key,
            )
            s.commit()
            return job.id
        except JobConflict as exc:
            s.rollback()
            return f"conflict: {exc}"


def test_two_dispatchers_entering_one_paper_call_get_one_job(engine, desk) -> None:
    company_id, (u1, u2) = desk
    barrier = threading.Barrier(2)
    received = _two_hours_ago()

    def attempt(args):
        user, address = args
        barrier.wait()
        return _paper(engine, company_id, user, "Sheet 1 #4", received, address=address)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, [(u1, "1 Paper Rd"), (u2, "1 Paper Road")]))
    conflicts = [o for o in outcomes if isinstance(o, str)]
    assert len(conflicts) == 1, outcomes
    assert "already entered as job #" in conflicts[0]
    with Session(engine) as s:
        assert (
            s.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.company_id == company_id, Job.paper_ref == "Sheet 1 #4")
            )
            == 1
        )


def test_concurrent_retries_of_one_paper_entry_replay(engine, desk) -> None:
    company_id, (u1, _u2) = desk
    barrier = threading.Barrier(6)
    received = _two_hours_ago()  # a retry resends exactly the same request

    def retry(_):
        barrier.wait()
        return _paper(engine, company_id, u1, "Sheet 1 #5", received, key="paper-flaky-retry-1")

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(retry, range(6)))
    assert len(set(outcomes)) == 1 and not isinstance(outcomes[0], str), outcomes

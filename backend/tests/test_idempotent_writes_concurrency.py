"""Two-connection races for keyed customer create, job notes and sent estimates (issue #52).

Concurrent retries with one key create at most one customer, note or estimate and all
return it; concurrent reuse of a key with a different payload yields exactly one record
and one ``IdempotencyConflict``. The same key in two companies never collides. These
COMMIT, so they use their own companies; customers, append-only events and snapshots
stay behind.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from app.job_models import Customer, JobEvent
from app.job_pricing import send_estimate
from app.jobs import IdempotencyConflict, add_job_note, create_customer, create_job
from app.models import CompanyMembership, MembershipRole, Role
from app.pricing_models import PricingSnapshot
from app.tenant import load_active_membership
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.test_assignments_concurrency import yard  # noqa: F401 - fixture
from tests.test_jobs_concurrency import desk  # noqa: F401 - fixture

WORKERS = 8


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=12, max_overflow=4)
    yield eng
    eng.dispose()


def race(engine, company_id, user_id, calls):
    """Run each ``fn(session, actor)`` at the same instant; return ids or "conflict"."""
    barrier = threading.Barrier(len(calls))

    def attempt(fn):
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '10s'"))
            actor = load_active_membership(s, user_id=user_id, company_id=company_id)
            barrier.wait()
            try:
                result = fn(s, actor)
                s.commit()
                return result.id
            except IdempotencyConflict:
                s.rollback()
                return "conflict"

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(attempt, calls))


def scalar(engine, statement):
    with Session(engine) as s:
        return s.scalar(statement)


def tow_job(engine, company_id, user_id, address):
    with Session(engine) as s:
        actor = load_active_membership(s, user_id=user_id, company_id=company_id)
        job = create_job(
            s,
            actor,
            source="phone",
            service_type="tow",
            tow_authority="consent",
            pickup_address=address,
        )
        s.commit()
        return job.id


def customer(name="Race Customer", phone="(352) 555-0100", key="race-customer-key"):
    def fn(s, actor):
        return create_customer(
            s,
            actor,
            customer_type="individual",
            display_name=name,
            contacts=[{"kind": "phone", "value": phone}],
            idempotency_key=key,
        )

    return fn


# ------------------------------------------------------------------ customers


def test_concurrent_customer_retries_create_one_customer(engine, yard) -> None:  # noqa: F811
    company, user = yard["company"], yard["dispatchers"][0]
    results = race(engine, company, user, [customer(key="cust-retry-001")] * WORKERS)
    assert "conflict" not in results and len(set(results)) == 1
    stored = scalar(
        engine,
        select(func.count())
        .select_from(Customer)
        .where(Customer.company_id == company, Customer.idempotency_key == "cust-retry-001"),
    )
    assert stored == 1


def test_concurrent_customer_key_reuse_with_different_payload(engine, yard) -> None:  # noqa: F811
    company, user = yard["company"], yard["dispatchers"][0]
    results = race(
        engine,
        company,
        user,
        [customer(name="First Caller", key="cust-reuse-001"), customer(key="cust-reuse-001")],
    )
    assert results.count("conflict") == 1, results
    assert (
        scalar(
            engine,
            select(func.count())
            .select_from(Customer)
            .where(Customer.company_id == company, Customer.idempotency_key == "cust-reuse-001"),
        )
        == 1
    )


def test_same_customer_key_in_two_companies_never_collides(engine, yard, desk) -> None:  # noqa: F811
    barrier = threading.Barrier(2)

    def attempt(args):
        company_id, user_id = args
        with Session(engine) as s:
            actor = load_active_membership(s, user_id=user_id, company_id=company_id)
            barrier.wait()
            created = customer(key="cust-tenant-001")(s, actor)
            s.commit()
            return created.id, created.company_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(attempt, [(yard["company"], yard["dispatchers"][0]), (desk[0], desk[1][0])])
        )
    (a_id, a_company), (b_id, b_company) = results
    assert a_id != b_id
    assert {a_company, b_company} == {yard["company"], desk[0]}


# ------------------------------------------------------------------ job notes


def note(job_id, text_value="Gate code 1234", key="race-note-key"):
    return lambda s, actor: add_job_note(
        s, actor, job_id=job_id, note=text_value, idempotency_key=key
    )


def keyed_notes(engine, company, key):
    return scalar(
        engine,
        select(func.count())
        .select_from(JobEvent)
        .where(JobEvent.company_id == company, JobEvent.idempotency_key == key),
    )


def test_concurrent_note_retries_append_one_note(engine, yard) -> None:  # noqa: F811
    company, user, job = yard["company"], yard["dispatchers"][0], yard["jobs"][0]
    results = race(engine, company, user, [note(job, key="note-retry-001")] * WORKERS)
    assert "conflict" not in results and len(set(results)) == 1
    assert keyed_notes(engine, company, "note-retry-001") == 1


def test_concurrent_note_key_reuse_on_two_jobs(engine, yard) -> None:  # noqa: F811
    company, user, jobs = yard["company"], yard["dispatchers"][0], yard["jobs"]
    results = race(
        engine,
        company,
        user,
        [note(jobs[1], key="note-reuse-001"), note(jobs[2], key="note-reuse-001")],
    )
    assert results.count("conflict") == 1, results
    assert keyed_notes(engine, company, "note-reuse-001") == 1


# ------------------------------------------------------------------ sent estimates


@pytest.fixture
def priced_yard(engine, yard):  # noqa: F811
    with Session(engine) as s:
        owner_uid = s.scalar(
            select(CompanyMembership.user_id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(Role, Role.id == MembershipRole.role_id)
            .where(Role.company_id == yard["company"], Role.key == "owner")
        )
        owner = load_active_membership(s, user_id=owner_uid, company_id=yard["company"])
        publish_owner_tow_schedule(s, owner)
        s.commit()
    return yard


def send(job_id, miles="7.30", key="race-estimate-key"):
    return lambda s, actor: send_estimate(
        s,
        actor,
        job_id=job_id,
        loaded_miles=miles,
        loaded_miles_source="dispatcher_entered",
        idempotency_key=key,
    )


def sent(engine, job_id):
    return scalar(
        engine,
        select(func.count())
        .select_from(PricingSnapshot)
        .where(PricingSnapshot.job_id == job_id, PricingSnapshot.document_type == "estimate_sent"),
    )


def test_concurrent_estimate_retries_send_one_estimate(engine, priced_yard) -> None:
    company, user = priced_yard["company"], priced_yard["dispatchers"][0]
    job = tow_job(engine, company, user, "10 Race Way")
    results = race(engine, company, user, [send(job, key="est-retry-001")] * WORKERS)
    assert "conflict" not in results and len(set(results)) == 1
    assert sent(engine, job) == 1


def test_concurrent_estimate_key_reuse_with_different_miles(engine, priced_yard) -> None:
    company, user = priced_yard["company"], priced_yard["dispatchers"][0]
    job = tow_job(engine, company, user, "11 Race Way")
    results = race(
        engine,
        company,
        user,
        [
            send(job, miles="7.30", key="est-reuse-001"),
            send(job, miles="12.00", key="est-reuse-001"),
        ],
    )
    assert results.count("conflict") == 1, results
    assert sent(engine, job) == 1


def test_concurrent_estimate_key_reuse_on_two_jobs(engine, priced_yard) -> None:
    # Different jobs don't share a row lock, so this exercises the unique-index path.
    company, user = priced_yard["company"], priced_yard["dispatchers"][0]
    a = tow_job(engine, company, user, "12 Race Way")
    b = tow_job(engine, company, user, "13 Race Way")
    results = race(
        engine, company, user, [send(a, key="est-reuse-002"), send(b, key="est-reuse-002")]
    )
    assert results.count("conflict") == 1, results
    assert sent(engine, a) + sent(engine, b) == 1

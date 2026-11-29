"""Two-connection race: two dispatchers accept different estimates for one job at once.

Exactly one becomes the job's accepted quote; the other gets ``JobConflict`` (the job row
lock plus ``expected_version``), and the partial unique index allows only one current
quote. COMMITs, so it uses its own company; snapshots are append-only and stay behind.
"""

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session

from app.job_pricing import accept_quote, send_estimate
from app.jobs import JobConflict, create_job
from app.models import CompanyMembership, MembershipRole, Role
from app.pricing_models import JobPriceLink
from app.tenant import load_active_membership
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.test_assignments_concurrency import yard  # noqa: F401 - fixture


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=4)
    yield eng
    eng.dispose()


def test_two_quote_acceptances_on_one_job(engine, yard) -> None:  # noqa: F811
    company, (d1, d2) = yard["company"], yard["dispatchers"]
    with Session(engine) as s:
        owner_uid = s.scalar(
            select(CompanyMembership.user_id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(Role, Role.id == MembershipRole.role_id)
            .where(Role.company_id == company, Role.key == "owner")
        )
        owner = load_active_membership(s, user_id=owner_uid, company_id=company)
        publish_owner_tow_schedule(s, owner)
        disp = load_active_membership(s, user_id=d1, company_id=company)
        job = create_job(
            s,
            disp,
            source="phone",
            service_type="tow",
            tow_authority="consent",
            pickup_address="1 Race Way",
        )
        a = send_estimate(
            s, disp, job_id=job.id, loaded_miles="7.30", loaded_miles_source="dispatcher_entered"
        )
        b = send_estimate(
            s, disp, job_id=job.id, loaded_miles="10.00", loaded_miles_source="dispatcher_entered"
        )
        s.commit()
        job_id, version, estimates = (
            job.id,
            s.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id}),
            (a.id, b.id),
        )

    barrier = threading.Barrier(2)

    def accept(args):
        user, estimate = args
        with Session(engine) as s:
            s.execute(text("SET lock_timeout = '10s'"))
            actor = load_active_membership(s, user_id=user, company_id=company)
            barrier.wait()
            try:
                accept_quote(
                    s, actor, job_id=job_id, estimate_id=estimate, expected_version=version
                )
                s.commit()
                return "ok"
            except JobConflict:
                s.rollback()
                return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        out = list(pool.map(accept, [(d1, estimates[0]), (d2, estimates[1])]))
    assert sorted(out) == ["conflict", "ok"], out
    with Session(engine) as s:
        current = s.scalars(
            select(JobPriceLink).where(
                JobPriceLink.job_id == job_id,
                JobPriceLink.role == "accepted_quote",
                JobPriceLink.superseded_at.is_(None),
            )
        ).all()
        assert len(current) == 1
        s.execute(delete(JobPriceLink).where(JobPriceLink.job_id == job_id))
        s.commit()

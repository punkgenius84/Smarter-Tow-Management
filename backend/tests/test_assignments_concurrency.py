"""Two-connection PostgreSQL races for assignments (DISPATCH.md §5).

(a) two dispatchers assign the same job; (b) two jobs grab one truck; (c) two jobs try to
become one driver's active job; (d) automatic promotion races a manual activation.
Each test COMMITs, so it uses its own company and cleans up what it can. Jobs and their
append-only events stay behind under a random company name.
"""

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session

from app.assignments import AssignmentRejected, activate_assignment, assign_job
from app.authz import provision_company_roles, sync_permission_catalog
from app.fleet import create_driver_profile, create_truck, set_duty_status
from app.fleet_models import Driver, Truck
from app.job_models import JobAssignment
from app.jobs import JobConflict, change_job_status, create_job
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
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=8)
    yield eng
    eng.dispose()


@pytest.fixture
def yard(engine):
    tag = uuid.uuid4().hex[:10]
    with Session(engine) as s:
        catalog_existed = s.scalar(select(Permission.id).limit(1)) is not None
        sync_permission_catalog(s)
        company = Company(name=f"Assign race {tag}", slug=f"assign-race-{tag}")
        s.add(company)
        s.flush()
        provision_company_roles(s, company_id=company.id, actor_user_id=None)

        def person(name, role_key):
            user = User(email=f"{name}-{tag}@race.test", display_name=name)
            s.add(user)
            s.flush()
            m = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
            s.add(m)
            s.flush()
            role = s.scalar(select(Role).where(Role.company_id == company.id, Role.key == role_key))
            s.add(MembershipRole(company_id=company.id, membership_id=m.id, role_id=role.id))
            s.flush()
            return m

        owner = load_active_membership(
            s, user_id=person("owner", "owner").user_id, company_id=company.id
        )
        dispatchers = [person(f"disp{i}", "dispatcher").user_id for i in (1, 2)]
        drivers = []
        for i in (1, 2):
            m = person(f"drv{i}", "driver")
            d = create_driver_profile(s, owner, membership_id=m.id)
            set_duty_status(s, owner, driver_id=d.id, status="on_duty")
            drivers.append(d.id)
        trucks = [
            create_truck(
                s, owner, unit_number=f"T{i}", truck_class="light", body_type="rollback"
            ).id
            for i in (1, 2)
        ]
        jobs = [
            create_job(
                s, owner, source="phone", service_type="lockout", pickup_address=f"{i} Race Way"
            ).id
            for i in range(4)
        ]
        s.commit()
        company_id = company.id
    yield {
        "company": company_id,
        "dispatchers": dispatchers,
        "drivers": drivers,
        "trucks": trucks,
        "jobs": jobs,
    }
    with Session(engine) as s:
        role_ids = select(Role.id).where(Role.company_id == company_id)
        s.execute(delete(JobAssignment).where(JobAssignment.company_id == company_id))
        s.execute(delete(Driver).where(Driver.company_id == company_id))
        s.execute(delete(Truck).where(Truck.company_id == company_id))
        s.execute(delete(MembershipRole).where(MembershipRole.company_id == company_id))
        s.execute(delete(role_permissions).where(role_permissions.c.role_id.in_(role_ids)))
        s.execute(delete(Role).where(Role.company_id == company_id))
        if not catalog_existed:
            s.execute(delete(role_template_permissions))
            s.execute(delete(RoleTemplate))
            s.execute(delete(Permission))
        s.commit()


def _run(engine, company_id, user_id, fn, **kwargs):
    with Session(engine) as s:
        s.execute(text("SET lock_timeout = '10s'"))
        actor = load_active_membership(s, user_id=user_id, company_id=company_id)
        try:
            result = fn(s, actor, **kwargs)
            s.commit()
            return ("ok", getattr(result, "state", None))
        except (JobConflict, AssignmentRejected) as exc:
            s.rollback()
            return (type(exc).__name__, str(exc))


def _race(engine, y, calls):
    barrier = threading.Barrier(len(calls))

    def go(call):
        user, fn, kwargs = call
        barrier.wait()
        return _run(engine, y["company"], user, fn, **kwargs)

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(go, calls))


def _active(engine, company_id):
    with Session(engine) as s:
        return s.execute(
            select(JobAssignment.job_id, JobAssignment.driver_id, JobAssignment.truck_id).where(
                JobAssignment.company_id == company_id, JobAssignment.state == "active"
            )
        ).all()


def test_a_two_dispatchers_assign_the_same_job(engine, yard) -> None:
    d1, d2 = yard["dispatchers"]
    job = yard["jobs"][0]
    out = _race(
        engine,
        yard,
        [
            (
                d1,
                assign_job,
                dict(job_id=job, driver_id=yard["drivers"][0], truck_id=yard["trucks"][0]),
            ),
            (
                d2,
                assign_job,
                dict(job_id=job, driver_id=yard["drivers"][1], truck_id=yard["trucks"][1]),
            ),
        ],
    )
    assert sorted(o[0] for o in out) == ["JobConflict", "ok"], out
    assert len(_active(engine, yard["company"])) == 1


def test_b_two_jobs_grab_one_truck(engine, yard) -> None:
    d1, d2 = yard["dispatchers"]
    truck = yard["trucks"][0]
    out = _race(
        engine,
        yard,
        [
            (
                d1,
                assign_job,
                dict(job_id=yard["jobs"][0], driver_id=yard["drivers"][0], truck_id=truck),
            ),
            (
                d2,
                assign_job,
                dict(job_id=yard["jobs"][1], driver_id=yard["drivers"][1], truck_id=truck),
            ),
        ],
    )
    assert sorted(o[0] for o in out) == ["AssignmentRejected", "ok"], out
    assert "already on another active job" in [o for o in out if o[0] != "ok"][0][1]
    active = _active(engine, yard["company"])
    assert len(active) == 1 and active[0].truck_id == truck


def test_c_two_jobs_for_one_driver_exactly_one_active(engine, yard) -> None:
    d1, d2 = yard["dispatchers"]
    driver = yard["drivers"][0]
    out = _race(
        engine,
        yard,
        [
            (
                d1,
                assign_job,
                dict(job_id=yard["jobs"][0], driver_id=driver, truck_id=yard["trucks"][0]),
            ),
            (
                d2,
                assign_job,
                dict(job_id=yard["jobs"][1], driver_id=driver, truck_id=yard["trucks"][1]),
            ),
        ],
    )
    assert sorted(o[1] for o in out) == ["active", "queued"], out  # loser joins the queue
    assert len(_active(engine, yard["company"])) == 1


def test_d_promotion_races_manual_activation(engine, yard) -> None:
    d1, d2 = yard["dispatchers"]
    driver = yard["drivers"][0]
    a_job, b_job = yard["jobs"][0], yard["jobs"][1]
    assert (
        _run(
            engine,
            yard["company"],
            d1,
            assign_job,
            job_id=a_job,
            driver_id=driver,
            truck_id=yard["trucks"][0],
        )[0]
        == "ok"
    )
    with Session(engine) as s:
        actor = load_active_membership(s, user_id=d1, company_id=yard["company"])
        queued = assign_job(s, actor, job_id=b_job, driver_id=driver, truck_id=yard["trucks"][1])
        s.commit()
        queued_id = queued.id

    def cancel(s, actor):
        return change_job_status(
            s, actor, job_id=a_job, expected_version=1, to_status="cancelled", reason="race"
        )

    out = _race(
        engine,
        yard,
        [
            (d1, cancel, {}),
            (d2, activate_assignment, dict(assignment_id=queued_id)),
        ],
    )
    # Either the manual activation lost (driver still busy, or already promoted) or it won
    # after the cancel; never two active jobs for the driver, and never a deadlock.
    assert out[0][0] == "ok", out
    active = _active(engine, yard["company"])
    assert [(row.job_id, row.driver_id) for row in active] == [(b_job, driver)], (out, active)

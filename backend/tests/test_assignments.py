"""Dispatch step 4 service tests: assignments, queues, activation, suitability, driver access.

Run against migrated PostgreSQL (as ``stm_app`` in CI), so the partial unique indexes,
composite foreign keys and fleet lifecycle triggers are all exercised.
"""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.assignments import (
    AssignmentRejected,
    activate_assignment,
    assign_job,
    change_assignment_truck,
    check_truck_for_job,
    driver_queue,
    my_jobs,
    reorder_queue,
    unassign_job,
)
from app.authz import PermissionDenied, provision_company_roles, sync_permission_catalog
from app.fleet import (
    FleetError,
    create_driver_profile,
    create_truck,
    set_duty_status,
    set_truck_status,
)
from app.job_models import JobAssignment, JobEvent
from app.jobs import (
    IdempotencyConflict,
    JobConflict,
    JobError,
    JobNotFound,
    StatusChangeRejected,
    change_job_status,
    create_job,
    get_job,
    job_history,
    set_job_vehicle,
)
from app.models import Company, CompanyMembership, MembershipRole, Role, User
from app.tenant import TenantContext, load_active_membership
from tests.pricing_fixtures import publish_owner_tow_schedule, quote_job


@pytest.fixture
def catalog(db: Session) -> None:
    sync_permission_catalog(db)


def company(db: Session, slug: str) -> Company:
    c = Company(name=slug.title(), slug=slug)
    db.add(c)
    db.flush()
    provision_company_roles(db, company_id=c.id, actor_user_id=None)
    return c


def member(db: Session, c: Company, email: str, *roles: str) -> CompanyMembership:
    u = User(email=email, display_name=email.split("@")[0])
    db.add(u)
    db.flush()
    m = CompanyMembership(company_id=c.id, user_id=u.id, status="active")
    db.add(m)
    db.flush()
    for key in roles:
        role = db.scalar(select(Role).where(Role.company_id == c.id, Role.key == key))
        db.add(MembershipRole(company_id=c.id, membership_id=m.id, role_id=role.id))
    db.flush()
    return m


def ctx(db: Session, m: CompanyMembership) -> TenantContext:
    return load_active_membership(db, user_id=m.user_id, company_id=m.company_id)


class Shop:
    """A company with an owner, a dispatcher, two on-duty drivers and three trucks."""

    def __init__(self, db: Session, slug: str = "a-towing") -> None:
        self.db = db
        self.company = company(db, slug)
        self.owner = ctx(db, member(db, self.company, f"owner@{slug}.test", "owner"))
        self.disp = ctx(db, member(db, self.company, f"disp@{slug}.test", "dispatcher"))
        self.billing = ctx(db, member(db, self.company, f"bill@{slug}.test", "billing"))
        self.drivers, self.driver_ctx = [], []
        for name in ("dee", "eli"):
            m = member(db, self.company, f"{name}@{slug}.test", "driver")
            d = create_driver_profile(db, self.owner, membership_id=m.id)
            self.driver_ctx.append(ctx(db, m))
            set_duty_status(db, self.driver_ctx[-1], driver_id=d.id, status="on_duty")
            self.drivers.append(d)
        self.light = create_truck(
            db,
            self.owner,
            unit_number="T1",
            truck_class="light",
            body_type="rollback",
            low_clearance_capable=True,
            max_tow_weight_lbs=10000,
        )
        self.light2 = create_truck(
            db,
            self.owner,
            unit_number="T2",
            truck_class="light",
            body_type="rollback",
            max_tow_weight_lbs=10000,
        )
        self.heavy = create_truck(
            db,
            self.owner,
            unit_number="H1",
            truck_class="heavy",
            body_type="heavy_wrecker",
            has_winch=True,
            max_tow_weight_lbs=60000,
        )

    def job(self, service="lockout", **kw):
        return create_job(
            self.db,
            self.disp,
            source="phone",
            service_type=service,
            tow_authority="consent" if service == "tow" else None,
            pickup_address="1 Main St",
            **kw,
        )

    def tow(self, **vehicle):
        job = self.job("tow")
        if vehicle:
            set_job_vehicle(
                self.db, self.disp, job_id=job.id, expected_version=job.version, vehicle=vehicle
            )
        return job


@pytest.fixture
def shop(db: Session, catalog) -> Shop:
    return Shop(db)


def force(db, job, status):
    db.execute(text("UPDATE jobs SET status = :s WHERE id = :j"), {"s": status, "j": job.id})
    db.expire_all()


def move(db, actor, job, to, reason=None):
    current = db.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id})
    return change_job_status(
        db, actor, job_id=job.id, expected_version=current, to_status=to, reason=reason
    )


def actions(db, job) -> list[str]:
    return [
        e.payload["action"]
        for e in db.scalars(
            select(JobEvent)
            .where(JobEvent.job_id == job.id, JobEvent.event_type == "assignment_changed")
            .order_by(JobEvent.seq)
        )
    ]


KNOWN_CAR = {"vehicle_class": "light", "weight_lbs": 3500, "low_clearance": False}


def can_operate(db, driver, **classes):
    for cls, allowed in classes.items():
        setattr(driver, f"can_operate_{cls}", allowed)
    db.flush()


# ------------------------------------------------------------------ assign + activate


def test_free_driver_with_suitable_truck_goes_active(db: Session, shop: Shop) -> None:
    job = shop.job()
    a = assign_job(
        db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
    )
    assert (a.state, a.truck_id, a.queue_position) == ("active", shop.light.id, None)
    assert a.activated_at is not None and a.suitability_override_reason is None
    (event,) = [
        e for e in job_history(db, shop.disp, job_id=job.id) if e.event_type == "assignment_changed"
    ]
    assert event.payload["action"] == "assigned"
    assert event.payload["suitability"]["verdict"] == "suitable"


def test_towing_with_unknown_vehicle_needs_an_override(db: Session, shop: Shop) -> None:
    job = shop.tow()
    with pytest.raises(AssignmentRejected) as exc:
        assign_job(
            db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
        )
    assert "unknown" in str(exc.value) and exc.value.suitability.verdict == "unknown"
    a = assign_job(
        db,
        shop.disp,
        job_id=job.id,
        driver_id=shop.drivers[0].id,
        truck_id=shop.light.id,
        override_reason="Customer says small sedan",
    )
    assert a.suitability_override_reason == "Customer says small sedan"


def test_known_facts_can_make_a_truck_suitable_or_unsuitable(db: Session, shop: Shop) -> None:
    ok = shop.tow(**KNOWN_CAR)
    assert check_truck_for_job(db, shop.disp, job_id=ok.id, truck_id=shop.light.id).verdict == (
        "suitable"
    )
    big = shop.tow(vehicle_class="heavy", weight_lbs=33000, low_clearance=False)
    result = check_truck_for_job(db, shop.disp, job_id=big.id, truck_id=shop.light.id)
    assert result.verdict == "unsuitable"
    with pytest.raises(AssignmentRejected, match="unsuitable"):
        assign_job(
            db, shop.disp, job_id=big.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
        )
    can_operate(db, shop.drivers[0], heavy=True)
    assert (
        assign_job(
            db, shop.disp, job_id=big.id, driver_id=shop.drivers[0].id, truck_id=shop.heavy.id
        ).state
        == "active"
    )


@pytest.mark.parametrize("problem", ["driver_off_duty", "truck_out_of_service", "truck_busy"])
def test_activation_checks(db: Session, shop: Shop, problem: str) -> None:
    job = shop.job()
    if problem == "driver_off_duty":
        set_duty_status(db, shop.driver_ctx[0], driver_id=shop.drivers[0].id, status="off_duty")
        expected = "off duty"
    elif problem == "truck_out_of_service":
        set_truck_status(
            db, shop.owner, truck_id=shop.light.id, status="out_of_service", reason="Brakes"
        )
        expected = "out of service"
    else:
        assign_job(
            db,
            shop.disp,
            job_id=shop.job().id,
            driver_id=shop.drivers[1].id,
            truck_id=shop.light.id,
        )
        expected = "already on another active job"
    with pytest.raises(AssignmentRejected, match=expected):
        assign_job(
            db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
        )
    assert db.scalar(select(JobAssignment.id).where(JobAssignment.job_id == job.id)) is None


def test_suspended_driver_cannot_be_assigned(db: Session, shop: Shop) -> None:
    db.execute(
        text("UPDATE company_memberships SET status = 'suspended' WHERE id = :m"),
        {"m": shop.drivers[0].membership_id},
    )
    db.expire_all()
    with pytest.raises(AssignmentRejected, match="membership"):
        assign_job(
            db,
            shop.disp,
            job_id=shop.job().id,
            driver_id=shop.drivers[0].id,
            truck_id=shop.light.id,
        )


def test_busy_driver_gets_a_queue_and_planned_trucks_are_not_reserved(db: Session, shop) -> None:
    dee = shop.drivers[0]
    first = assign_job(
        db, shop.disp, job_id=shop.job().id, driver_id=dee.id, truck_id=shop.light.id
    )
    q1 = assign_job(db, shop.disp, job_id=shop.job().id, driver_id=dee.id, truck_id=shop.light2.id)
    q2 = assign_job(db, shop.disp, job_id=shop.job().id, driver_id=dee.id)
    assert (first.state, q1.state, q2.state) == ("active", "queued", "queued")
    assert (q1.queue_position, q2.queue_position) == (1, 2)
    # T2 is only planned for Dee's queued job, so Eli can take it now.
    other = assign_job(
        db, shop.disp, job_id=shop.job().id, driver_id=shop.drivers[1].id, truck_id=shop.light2.id
    )
    assert other.state == "active"
    assert [a.id for a in driver_queue(db, shop.disp, driver_id=dee.id)] == [first.id, q1.id, q2.id]


def test_job_can_only_have_one_live_assignment(db: Session, shop: Shop) -> None:
    job = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    with pytest.raises(JobConflict, match="already has a driver"):
        assign_job(
            db, shop.disp, job_id=job.id, driver_id=shop.drivers[1].id, truck_id=shop.light2.id
        )


def test_only_undispatched_jobs_can_be_assigned(db: Session, shop: Shop) -> None:
    job = shop.job()
    force(db, job, "en_route")
    with pytest.raises(JobError, match="Only new or quoted"):
        assign_job(
            db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
        )


def test_manual_activation_and_reorder(db: Session, shop: Shop) -> None:
    dee = shop.drivers[0]
    q1 = assign_job(db, shop.disp, job_id=shop.job().id, driver_id=dee.id)  # no truck: queued
    q2 = assign_job(db, shop.disp, job_id=shop.job().id, driver_id=dee.id)
    reorder_queue(db, shop.disp, driver_id=dee.id, assignment_ids=[q2.id, q1.id])
    assert [a.id for a in driver_queue(db, shop.disp, driver_id=dee.id)] == [q2.id, q1.id]
    with pytest.raises(JobConflict):
        reorder_queue(db, shop.disp, driver_id=dee.id, assignment_ids=[q2.id])
    with pytest.raises(AssignmentRejected, match="Choose a truck"):
        activate_assignment(db, shop.disp, assignment_id=q2.id)
    active = activate_assignment(db, shop.disp, assignment_id=q2.id, truck_id=shop.light.id)
    assert active.state == "active"
    with pytest.raises(AssignmentRejected, match="already has an active job"):
        activate_assignment(db, shop.disp, assignment_id=q1.id, truck_id=shop.light2.id)


# ------------------------------------------------------------------ lifecycle integration


def test_full_tow_with_assignment_then_queue_promotes(db: Session, shop: Shop) -> None:
    dee, dee_ctx = shop.drivers[0], shop.driver_ctx[0]
    job = shop.tow(**KNOWN_CAR)
    nxt = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    queued = assign_job(db, shop.disp, job_id=nxt.id, driver_id=dee.id, truck_id=shop.light2.id)
    publish_owner_tow_schedule(db, shop.owner)
    quote_job(db, shop.disp, job)
    move(db, shop.disp, job, "dispatched")
    with pytest.raises(StatusChangeRejected) as exc:  # DD1: only the driver accepts
        move(db, shop.disp, job, "accepted", reason="said yes on radio")
    assert exc.value.code == "driver_must_accept"
    for step in (
        "accepted",
        "en_route",
        "on_scene",
        "loaded",
        "en_route_to_dest",
        "at_dest",
        "completed",
    ):
        move(db, dee_ctx, job, step)
    ended = db.scalar(select(JobAssignment).where(JobAssignment.job_id == job.id))
    assert (ended.state, ended.end_reason) == ("ended", "completed")
    db.refresh(queued)
    assert queued.state == "active" and queued.truck_id == shop.light2.id
    assert actions(db, nxt) == ["assigned", "promoted"]


def test_dispatch_needs_a_ready_assignment(db: Session, shop: Shop) -> None:
    job = shop.tow(**KNOWN_CAR)
    publish_owner_tow_schedule(db, shop.owner)
    quote_job(db, shop.disp, job)
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, shop.disp, job, "dispatched")
    assert exc.value.code == "assignment_required"
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    set_truck_status(
        db, shop.owner, truck_id=shop.light.id, status="out_of_service", reason="Flat tire"
    )
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, shop.disp, job, "dispatched")
    assert exc.value.code == "assignment_required"
    change_assignment_truck(
        db, shop.disp, job_id=job.id, truck_id=shop.light2.id, reason="T1 flat tire"
    )
    assert move(db, shop.disp, job, "dispatched").status == "dispatched"


def test_jobs_cannot_be_quoted_without_an_accepted_quote(db: Session, shop: Shop) -> None:
    job = shop.job()
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, shop.disp, job, "quoted")  # only accept_quote can quote a job
    assert exc.value.code == "quote_required"


def test_driver_declines_and_queue_promotes(db: Session, shop: Shop) -> None:
    dee, dee_ctx = shop.drivers[0], shop.driver_ctx[0]
    job, nxt = shop.tow(**KNOWN_CAR), shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    queued = assign_job(db, shop.disp, job_id=nxt.id, driver_id=dee.id, truck_id=shop.light.id)
    publish_owner_tow_schedule(db, shop.owner)
    quote_job(db, shop.disp, job)
    move(db, shop.disp, job, "dispatched")
    with pytest.raises(JobNotFound):  # the other driver can't decline it, or even see it
        move(db, shop.driver_ctx[1], job, "new", reason="not mine")
    declined = move(db, dee_ctx, job, "new", reason="Too far away")
    assert declined.status == "new"
    ended = db.scalar(select(JobAssignment).where(JobAssignment.job_id == job.id))
    assert ended.end_reason == "declined"
    db.refresh(queued)
    assert queued.state == "active"  # T1 was freed by the decline


def test_cancel_ends_assignment(db: Session, shop: Shop) -> None:
    job = shop.job()
    a = assign_job(
        db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
    )
    move(db, shop.disp, job, "cancelled", reason="Customer left")
    db.refresh(a)
    assert (a.state, a.end_reason) == ("ended", "cancelled")
    assert actions(db, job) == ["assigned", "ended"]


def test_promotion_blocked_keeps_job_queued_with_reason(db: Session, shop: Shop) -> None:
    dee = shop.drivers[0]
    job, nxt = shop.job(), shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    queued = assign_job(db, shop.disp, job_id=nxt.id, driver_id=dee.id, truck_id=shop.light2.id)
    set_truck_status(
        db, shop.owner, truck_id=shop.light2.id, status="out_of_service", reason="Hydraulics"
    )
    move(db, shop.disp, job, "cancelled", reason="Duplicate")
    db.refresh(queued)
    assert queued.state == "queued"  # nothing auto-picks a different truck
    blocked = [
        e for e in job_history(db, shop.disp, job_id=nxt.id) if e.event_type == "assignment_changed"
    ][-1]
    assert blocked.payload["action"] == "promotion_blocked"
    assert any("out of service" in p for p in blocked.payload["problems"])


def test_hold_keeps_the_assignment(db: Session, shop: Shop) -> None:
    job = shop.job()
    a = assign_job(
        db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
    )
    move(db, shop.disp, job, "on_hold", reason="Waiting on gate code")
    db.refresh(a)
    assert a.state == "active"


def test_unassign_and_change_truck(db: Session, shop: Shop) -> None:
    job = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    with pytest.raises(JobError, match="already on this job"):
        change_assignment_truck(db, shop.disp, job_id=job.id, truck_id=shop.light.id, reason="x")
    moved = change_assignment_truck(
        db, shop.disp, job_id=job.id, truck_id=shop.light2.id, reason="Closer truck"
    )
    assert moved.truck_id == shop.light2.id
    ended = unassign_job(db, shop.disp, job_id=job.id, reason="Wrong driver")
    assert ended.end_reason == "unassigned"
    with pytest.raises(JobError, match="no driver"):
        unassign_job(db, shop.disp, job_id=job.id, reason="again")
    assert actions(db, job) == ["assigned", "truck_changed", "ended"]


# ------------------------------------------------------------------ driver access + duty


def test_driver_sees_only_their_own_jobs(db: Session, shop: Shop) -> None:
    dee_ctx, eli_ctx = shop.driver_ctx
    mine, queued, theirs = shop.job(), shop.job(), shop.job()
    assign_job(db, shop.disp, job_id=mine.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    assign_job(db, shop.disp, job_id=queued.id, driver_id=shop.drivers[0].id)
    assign_job(
        db, shop.disp, job_id=theirs.id, driver_id=shop.drivers[1].id, truck_id=shop.light2.id
    )
    assert [j.id for j in my_jobs(db, dee_ctx)] == [mine.id, queued.id]
    assert get_job(db, dee_ctx, job_id=queued.id).id == queued.id
    assert job_history(db, dee_ctx, job_id=mine.id)
    with pytest.raises(JobError, match="not found"):
        get_job(db, dee_ctx, job_id=theirs.id)
    # Billing isn't assigned anything, so its own driver list is empty; it reads the office
    # board instead (jobs.view_all), to invoice and record payments.
    assert my_jobs(db, shop.billing) == []
    assert get_job(db, shop.billing, job_id=mine.id).id == mine.id
    assert my_jobs(db, eli_ctx)[0].id == theirs.id


def test_driver_cannot_go_off_duty_with_an_active_job(db: Session, shop: Shop) -> None:
    dee, dee_ctx = shop.drivers[0], shop.driver_ctx[0]
    job = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    with pytest.raises(FleetError, match="active job"):
        set_duty_status(db, dee_ctx, driver_id=dee.id, status="off_duty")
    move(db, shop.disp, job, "cancelled", reason="done")
    assert set_duty_status(db, dee_ctx, driver_id=dee.id, status="off_duty").duty_status == (
        "off_duty"
    )


def test_assignment_permissions(db: Session, shop: Shop) -> None:
    job = shop.job()
    for actor in (shop.driver_ctx[0], shop.billing):
        with pytest.raises(PermissionDenied):
            assign_job(
                db, actor, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id
            )


def test_other_companys_driver_truck_and_job_are_not_found(db: Session, shop: Shop) -> None:
    other = Shop(db, "b-towing")
    job = shop.job()
    with pytest.raises(JobError, match="Driver not found"):
        assign_job(db, shop.disp, job_id=job.id, driver_id=other.drivers[0].id)
    with pytest.raises(JobError, match="Truck not found"):
        assign_job(
            db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=other.light.id
        )
    with pytest.raises(JobError, match="Job not found"):
        assign_job(db, shop.disp, job_id=other.job().id, driver_id=shop.drivers[0].id)


# ------------------------------------------------------------------ idempotency + database


def test_assign_idempotency(db: Session, shop: Shop) -> None:
    job = shop.job()
    kw = dict(
        job_id=job.id,
        driver_id=shop.drivers[0].id,
        truck_id=shop.light.id,
        idempotency_key="assign-key-001",
    )
    first = assign_job(db, shop.disp, **kw)
    assert assign_job(db, shop.disp, **kw).id == first.id
    with pytest.raises(IdempotencyConflict):
        assign_job(db, shop.disp, **{**kw, "truck_id": shop.light2.id})


@pytest.mark.parametrize("index", ["truck", "driver", "job"])
def test_database_allows_one_active_per_truck_driver_and_job(db, shop: Shop, index) -> None:
    j1, j2 = shop.job(), shop.job()
    assign_job(db, shop.disp, job_id=j1.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    clash = {
        "truck": dict(job_id=j2.id, driver_id=shop.drivers[1].id, truck_id=shop.light.id),
        "driver": dict(job_id=j2.id, driver_id=shop.drivers[0].id, truck_id=shop.light2.id),
        "job": dict(job_id=j1.id, driver_id=shop.drivers[1].id, truck_id=shop.light2.id),
    }[index]
    with pytest.raises(IntegrityError, match=f"uq_assignment_(active|live)_{index}"):
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO job_assignments (id, company_id, job_id, driver_id, truck_id, "
                    "state, activated_at) VALUES (gen_random_uuid(), :c, :job_id, :driver_id, "
                    ":truck_id, 'active', now())"
                ),
                {"c": shop.company.id, **clash},
            )


def test_composite_fks_block_cross_company_assignments(db: Session, shop: Shop) -> None:
    other = Shop(db, "b-towing")
    with pytest.raises(IntegrityError, match="fk_assignment_"):
        with db.begin_nested():
            db.add(
                JobAssignment(
                    id=uuid.uuid4(),
                    company_id=shop.company.id,
                    job_id=shop.job().id,
                    driver_id=other.drivers[0].id,
                    state="queued",
                    queue_position=1,
                )
            )
            db.flush()


def test_assignment_checks_enforced_by_database(db: Session, shop: Shop) -> None:
    job = shop.job()
    bad = [
        "INSERT INTO job_assignments (id, company_id, job_id, driver_id, state) "
        "VALUES (gen_random_uuid(), :c, :j, :d, 'active')",  # active needs a truck
        "INSERT INTO job_assignments (id, company_id, job_id, driver_id, state) "
        "VALUES (gen_random_uuid(), :c, :j, :d, 'queued')",  # queued needs a position
        "INSERT INTO job_assignments (id, company_id, job_id, driver_id, state, ended_at) "
        "VALUES (gen_random_uuid(), :c, :j, :d, 'ended', now())",  # ended needs a reason
    ]
    for sql in bad:
        with pytest.raises(IntegrityError, match="ck_assignment_"):
            with db.begin_nested():
                db.execute(text(sql), {"c": shop.company.id, "j": job.id, "d": shop.drivers[0].id})


def test_vehicle_suitability_inputs_validated(db: Session, shop: Shop) -> None:
    job = shop.job("tow")
    for bad, msg in [
        ({"vehicle_class": "huge"}, "vehicle class"),
        ({"weight_lbs": 0}, "weight_lbs"),
        ({"weight_lbs": 3.5}, "weight_lbs"),
        ({"low_clearance": "yes"}, "low_clearance"),
    ]:
        with pytest.raises(JobError, match=msg):
            set_job_vehicle(db, shop.disp, job_id=job.id, expected_version=1, vehicle=bad)


# ------------------------------------------------------------------ operator qualification


@pytest.mark.parametrize("truck_class", ["medium", "heavy"])
def test_driver_must_be_set_up_for_the_truck_class(db: Session, shop: Shop, truck_class) -> None:
    truck = create_truck(
        db,
        shop.owner,
        unit_number=f"Q-{truck_class}",
        truck_class=truck_class,
        body_type="wheel_lift",
        max_tow_weight_lbs=30000,
    )
    dee = shop.drivers[0]  # profile default: light only
    job = shop.job()
    with pytest.raises(AssignmentRejected, match=f"set up to operate {truck_class}-duty"):
        assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=truck.id)
    # The suitability override is about the vehicle; it can't bypass driver qualification.
    with pytest.raises(AssignmentRejected, match=f"set up to operate {truck_class}-duty"):
        assign_job(
            db,
            shop.disp,
            job_id=job.id,
            driver_id=dee.id,
            truck_id=truck.id,
            override_reason="Dispatcher says it's fine",
        )
    can_operate(db, dee, **{truck_class: True})
    assert (
        assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=truck.id).state
        == "active"
    )


def test_light_only_flag_can_be_revoked_too(db: Session, shop: Shop) -> None:
    can_operate(db, shop.drivers[0], light=False)
    with pytest.raises(AssignmentRejected, match="light-duty"):
        assign_job(
            db,
            shop.disp,
            job_id=shop.job().id,
            driver_id=shop.drivers[0].id,
            truck_id=shop.light.id,
        )


def test_qualification_checked_on_manual_activation(db: Session, shop: Shop) -> None:
    queued = assign_job(db, shop.disp, job_id=shop.job().id, driver_id=shop.drivers[0].id)
    with pytest.raises(AssignmentRejected, match="heavy-duty"):
        activate_assignment(db, shop.disp, assignment_id=queued.id, truck_id=shop.heavy.id)
    db.refresh(queued)
    assert queued.state == "queued"


def test_qualification_checked_on_queue_promotion(db: Session, shop: Shop) -> None:
    dee = shop.drivers[0]
    job, nxt = shop.job(), shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    # Queued with a planned heavy truck the driver can't operate: allowed to wait in queue.
    queued = assign_job(db, shop.disp, job_id=nxt.id, driver_id=dee.id, truck_id=shop.heavy.id)
    assert queued.state == "queued"
    move(db, shop.disp, job, "cancelled", reason="Customer left")
    db.refresh(queued)
    assert queued.state == "queued"
    blocked = [
        e for e in job_history(db, shop.disp, job_id=nxt.id) if e.event_type == "assignment_changed"
    ][-1]
    assert blocked.payload["action"] == "promotion_blocked"
    assert any("heavy-duty" in p for p in blocked.payload["problems"])
    can_operate(db, dee, heavy=True)
    assert activate_assignment(db, shop.disp, assignment_id=queued.id).state == "active"


def test_qualification_checked_on_truck_change(db: Session, shop: Shop) -> None:
    job = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    with pytest.raises(AssignmentRejected, match="heavy-duty"):
        change_assignment_truck(
            db, shop.disp, job_id=job.id, truck_id=shop.heavy.id, reason="Need the wrecker"
        )


def test_revoked_qualification_blocks_dispatch(db: Session, shop: Shop) -> None:
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    publish_owner_tow_schedule(db, shop.owner)
    quote_job(db, shop.disp, job)
    can_operate(db, shop.drivers[0], light=False)
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, shop.disp, job, "dispatched")
    assert exc.value.code == "assignment_required"

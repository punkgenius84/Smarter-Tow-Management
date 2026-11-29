"""Service tests for job status changes (dispatch step 3) against migrated PostgreSQL."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, provision_company_roles, sync_permission_catalog
from app.job_models import JobEvent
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
    update_job_details,
)
from app.models import Company, CompanyMembership, MembershipRole, Role, User
from app.tenant import TenantContext, load_active_membership


@pytest.fixture
def catalog(db: Session) -> None:
    sync_permission_catalog(db)


def company(db: Session, slug: str) -> Company:
    c = Company(name=slug.title(), slug=slug)
    db.add(c)
    db.flush()
    provision_company_roles(db, company_id=c.id, actor_user_id=None)
    return c


def member(db: Session, c: Company, email: str, *roles: str) -> TenantContext:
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
    return load_active_membership(db, user_id=m.user_id, company_id=m.company_id)


@pytest.fixture
def shop(db: Session, catalog):
    a = company(db, "a-towing")
    return {
        "dispatcher": member(db, a, "disp@a.test", "dispatcher"),
        "driver": member(db, a, "drv@a.test", "driver"),
        "billing": member(db, a, "bill@a.test", "billing"),
    }


def new_job(db, actor, service="tow"):
    return create_job(
        db,
        actor,
        source="phone",
        service_type=service,
        tow_authority="consent" if service == "tow" else None,
        pickup_address="100 Main St, Ocala, FL",
    )


def force(db, job, status, held=None):
    """Put a job in a later state directly (assignments arrive in step 4)."""
    db.execute(
        text("UPDATE jobs SET status = :s, held_from_status = :h WHERE id = :j"),
        {"s": status, "h": held, "j": job.id},
    )
    db.expire_all()


def move(db, actor, job, to, **kw):
    current = get_job(db, actor, job_id=job.id) if "expected_version" not in kw else None
    version = kw.pop("expected_version", current.version if current else None)
    return change_job_status(db, actor, job_id=job.id, expected_version=version, to_status=to, **kw)


# ------------------------------------------------------------------ hold / resume / cancel


def test_hold_and_resume_record_events_and_restore_exactly(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    held = move(db, d, job, "on_hold", reason="Waiting on customer callback")
    assert (held.status, held.held_from_status, held.version) == ("on_hold", "new", 2)
    resumed = move(db, d, job, "new")
    assert (resumed.status, resumed.held_from_status, resumed.version) == ("new", None, 3)
    hold_event, resume_event = job_history(db, d, job_id=job.id)[-2:]
    assert (hold_event.event_type, hold_event.from_status, hold_event.to_status) == (
        "status_changed",
        "new",
        "on_hold",
    )
    assert hold_event.payload == {
        "transition": "hold",
        "kind": "office",
        "reason": "Waiting on customer callback",
        "on_behalf_of_driver": False,
    }
    assert (resume_event.payload["transition"], resume_event.to_status) == ("resume", "new")


def test_resume_to_the_wrong_status_is_rejected(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    force(db, job, "on_hold", held="en_route")
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, "new")
    assert exc.value.code == "resume_mismatch"
    assert move(db, d, job, "en_route").status == "en_route"


def test_cancel_needs_reason_and_closes_the_job(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, "cancelled")
    assert exc.value.code == "reason_required"
    closed = move(db, d, job, "cancelled", reason="Customer found another ride")
    assert closed.status == "cancelled"
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, "on_hold")
    assert exc.value.code == "job_closed"
    with pytest.raises(JobError, match="closed"):
        update_job_details(
            db,
            d,
            job_id=job.id,
            expected_version=closed.version,
            changes={"pickup_notes": "x"},
            reason="late",
        )


def test_cancel_from_hold_clears_held_from(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    move(db, d, job, "on_hold")
    done = move(db, d, job, "cancelled", reason="Duplicate call")
    assert (done.status, done.held_from_status) == ("cancelled", None)


# ------------------------------------------------------------------ step-3 guards fail closed


@pytest.mark.parametrize(
    "status, target, code",
    [
        ("new", "quoted", "quote_required"),
        ("new", "dispatched", "quote_required"),
        ("quoted", "dispatched", "assignment_required"),
    ],
)
def test_quote_and_dispatch_blocked_until_pricing_and_assignments(db, shop, status, target, code):
    d = shop["dispatcher"]
    job = new_job(db, d)
    force(db, job, status)
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, target)
    assert exc.value.code == code
    assert get_job(db, d, job_id=job.id).status == status


def test_driver_cannot_move_jobs_until_assignments_exist(db: Session, shop) -> None:
    job = new_job(db, shop["dispatcher"])
    force(db, job, "dispatched")
    # A job that isn't theirs is "not found" for a driver, for writes as for reads, so a
    # rejected change can't reveal its status or version. (The state machine's own
    # not_assignee/forbidden codes are covered in test_job_lifecycle.)
    for target in ("accepted", "on_hold"):
        with pytest.raises(JobNotFound):
            change_job_status(
                db, shop["driver"], job_id=job.id, expected_version=1, to_status=target
            )
        with pytest.raises(JobNotFound):
            change_job_status(
                db, shop["driver"], job_id=job.id, expected_version=99, to_status=target
            )


def test_dispatcher_can_move_a_field_step_on_behalf_with_reason(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    force(db, job, "en_route")
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, "on_scene")
    assert exc.value.code == "reason_required"
    on_scene = move(db, d, job, "on_scene", reason="Driver radioed arrival; phone dead")
    assert on_scene.status == "on_scene"
    event = job_history(db, d, job_id=job.id)[-1]
    assert (event.payload["kind"], event.payload["on_behalf_of_driver"]) == ("field", True)


def test_roadside_profile_completes_from_scene(db: Session, shop) -> None:
    d = shop["dispatcher"]
    lockout = new_job(db, d, service="lockout")
    force(db, lockout, "on_scene")
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, lockout, "loaded", reason="x")
    assert exc.value.code == "invalid_transition"
    assert move(db, d, lockout, "completed", reason="Driver confirmed by phone").status == (
        "completed"
    )


def test_permissions(db: Session, shop) -> None:
    job = new_job(db, shop["dispatcher"])
    with pytest.raises(PermissionDenied):
        change_job_status(
            db, shop["billing"], job_id=job.id, expected_version=1, to_status="on_hold"
        )


def test_other_companys_job_is_not_found(db: Session, shop) -> None:
    b = company(db, "b-towing")
    theirs = new_job(db, member(db, b, "disp@b.test", "dispatcher"))
    with pytest.raises(JobError, match="not found"):
        change_job_status(
            db, shop["dispatcher"], job_id=theirs.id, expected_version=1, to_status="on_hold"
        )


# ------------------------------------------------------------------ versions and idempotency


def test_stale_version_is_a_conflict(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    move(db, d, job, "on_hold", expected_version=1)
    with pytest.raises(JobConflict):
        move(db, d, job, "cancelled", expected_version=1, reason="x")


def test_same_key_same_change_is_applied_once(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    first = move(db, d, job, "on_hold", expected_version=1, idempotency_key="hold-0001-abc")
    again = move(db, d, job, "on_hold", expected_version=1, idempotency_key="hold-0001-abc")
    assert again.id == first.id and again.version == 2
    assert [e.event_type for e in job_history(db, d, job_id=job.id)] == [
        "job_created",
        "status_changed",
    ]


def test_same_key_different_change_is_a_conflict(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    move(db, d, job, "on_hold", expected_version=1, idempotency_key="hold-0002-abc")
    with pytest.raises(IdempotencyConflict):
        move(
            db, d, job, "cancelled", expected_version=2, reason="x", idempotency_key="hold-0002-abc"
        )


def test_key_from_create_cannot_be_reused_for_status(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = create_job(
        db,
        d,
        source="phone",
        service_type="lockout",
        pickup_address="x",
        idempotency_key="shared-key-0003",
    )
    with pytest.raises(IdempotencyConflict):
        move(db, d, job, "on_hold", expected_version=1, idempotency_key="shared-key-0003")


def test_rejected_change_does_not_consume_key(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    with pytest.raises(StatusChangeRejected):
        move(db, d, job, "cancelled", expected_version=1, idempotency_key="cancel-0004-abc")
    done = move(
        db,
        d,
        job,
        "cancelled",
        expected_version=1,
        reason="Duplicate",
        idempotency_key="cancel-0004-abc",
    )
    assert done.status == "cancelled"


def test_reported_at_is_stored_but_not_used_for_ordering(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    late = datetime(2020, 1, 1, tzinfo=UTC)
    move(db, d, job, "on_hold", reported_at=late)
    event = job_history(db, d, job_id=job.id)[-1]
    assert event.reported_at == late and event.occurred_at > late
    with pytest.raises(JobError, match="timezone-aware"):
        move(db, d, job, "new", reported_at=datetime(2026, 1, 1))


# ------------------------------------------------------------------ profile-safe corrections


def test_service_type_change_cannot_strand_a_job_mid_profile(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    force(db, job, "loaded")
    with pytest.raises(JobError, match="can't become a lockout job"):
        update_job_details(
            db,
            d,
            job_id=job.id,
            expected_version=1,
            changes={"service_type": "lockout", "tow_authority": None},
            reason="Wrong service",
        )
    force(db, job, "on_hold", held="loaded")
    with pytest.raises(JobError, match="can't become a lockout job"):
        update_job_details(
            db,
            d,
            job_id=job.id,
            expected_version=1,
            changes={"service_type": "lockout", "tow_authority": None},
            reason="Wrong service",
        )
    force(db, job, "en_route")
    ok = update_job_details(
        db,
        d,
        job_id=job.id,
        expected_version=1,
        changes={"service_type": "lockout", "tow_authority": None},
        reason="Customer only locked out",
    )
    assert ok.service_type == "lockout"


def test_every_status_change_writes_exactly_one_event(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    for to, reason in [
        ("on_hold", None),
        ("new", None),
        ("on_hold", "again"),
        ("new", None),
        ("cancelled", "done"),
    ]:
        move(db, d, job, to, reason=reason)
    n = db.scalar(
        select(text("count(*)"))
        .select_from(JobEvent)
        .where(JobEvent.job_id == job.id, JobEvent.event_type == "status_changed")
    )
    assert n == 5
    assert get_job(db, d, job_id=job.id).version == 6


def test_dispatcher_cannot_accept_for_a_driver_even_with_reason(db: Session, shop) -> None:
    d = shop["dispatcher"]
    job = new_job(db, d)
    force(db, job, "dispatched")
    with pytest.raises(StatusChangeRejected) as exc:
        move(db, d, job, "accepted", reason="Driver said yes on the radio")
    assert exc.value.code == "driver_must_accept"
    assert get_job(db, d, job_id=job.id).status == "dispatched"

"""Dispatch step 4: driver/truck assignments, queues and suitability (DISPATCH.md §4, §4.1).

An assignment puts one driver (and, once active, one truck) on one job and moves
``queued`` → ``active`` → ``ended``. A driver holds at most one active job plus a queue
(DD3); a truck is on at most one active job; queued jobs don't reserve a truck. PostgreSQL
enforces those limits with partial unique indexes. This module also takes row locks in a
fixed order (**job → driver → truck**), so concurrent dispatchers serialize and the loser
gets a clean ``JobConflict`` instead of a constraint error or a deadlock.

Activation (by hand, or automatically when the driver's active job ends) needs: the
driver's membership ACTIVE and the driver on duty, the driver set up to operate the
truck's class (``can_operate_light/medium/heavy`` on the driver profile; never
overridable), the truck in service with no other active job, and a suitable truck, or a
dispatcher override with a reason (§4). When the
next queued job can't be activated, it stays queued and an event records why; nothing
auto-picks a different truck.

Every change writes one ``assignment_changed`` event on the affected job. Same tenant rules
as ``app.jobs``: ``TenantContext``, explicit permissions, company-pinned queries, and "not
found" for other companies' rows. Functions flush but never commit.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import effective_permissions, require_permission
from app.fleet_models import Driver, DutyStatus, Truck, TruckStatus
from app.job_lifecycle import TransitionFacts
from app.job_models import (
    AssignmentEndReason,
    AssignmentState,
    Job,
    JobAssignment,
    JobEventType,
    JobStatus,
    JobVehicle,
)
from app.jobs import (
    _IDEMPOTENCY_KEY,
    JOBS_DISPATCH,
    JOBS_VIEW_ALL,
    IdempotencyConflict,
    JobConflict,
    JobError,
    JobNotFound,
    _company_job,
    _event,
    _request_hash,
    _text,
    _uuid,
)
from app.models import CompanyMembership, MembershipStatus
from app.suitability import Suitability, TruckFacts, VehicleFacts, check_suitability
from app.tenant import TenantContext, scope_to_company

JOBS_VIEW = "jobs.view"
_ASSIGNABLE = frozenset({JobStatus.NEW.value, JobStatus.QUOTED.value})


class AssignmentRejected(JobError):
    """The assignment can't be made or activated; ``problems`` lists every reason (422)."""

    def __init__(self, problems: list[str], suitability: Suitability | None = None) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems
        self.suitability = suitability


# ------------------------------------------------------------------ lookups and locks


def _company_driver(db: Session, actor: TenantContext, driver_id: Any, *, lock: bool) -> Driver:
    did = _uuid(driver_id, "driver_id")
    statement = scope_to_company(select(Driver).where(Driver.id == did), Driver, actor)
    driver = db.scalar(statement.with_for_update() if lock else statement)
    if driver is None:
        raise JobNotFound("Driver not found in this company.")
    return driver


def _company_truck(db: Session, actor: TenantContext, truck_id: Any, *, lock: bool) -> Truck:
    tid = _uuid(truck_id, "truck_id")
    statement = scope_to_company(select(Truck).where(Truck.id == tid), Truck, actor)
    truck = db.scalar(statement.with_for_update() if lock else statement)
    if truck is None:
        raise JobNotFound("Truck not found in this company.")
    return truck


def _live_assignment(db: Session, company_id: UUID, job_id: UUID) -> JobAssignment | None:
    return db.scalar(
        select(JobAssignment).where(
            JobAssignment.company_id == company_id,
            JobAssignment.job_id == job_id,
            JobAssignment.state != AssignmentState.ENDED.value,
        )
    )


def _active_for(db: Session, company_id: UUID, **match: UUID) -> JobAssignment | None:
    ((column, value),) = match.items()
    return db.scalar(
        select(JobAssignment).where(
            JobAssignment.company_id == company_id,
            getattr(JobAssignment, column) == value,
            JobAssignment.state == AssignmentState.ACTIVE.value,
        )
    )


def _membership(db: Session, driver: Driver) -> CompanyMembership:
    return db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.id == driver.membership_id,
            CompanyMembership.company_id == driver.company_id,
        )
    )


# ------------------------------------------------------------------ suitability


def _vehicle_facts(db: Session, job: Job) -> VehicleFacts | None:
    vehicle = db.scalar(
        select(JobVehicle).where(
            JobVehicle.company_id == job.company_id, JobVehicle.job_id == job.id
        )
    )
    if vehicle is None:
        return None
    return VehicleFacts(
        vehicle_class=vehicle.vehicle_class,
        weight_lbs=vehicle.weight_lbs,
        low_clearance=vehicle.low_clearance,
    )


def evaluate_truck(db: Session, job: Job, truck: Truck) -> Suitability:
    return check_suitability(
        service_type=job.service_type,
        truck=TruckFacts(
            truck_class=truck.truck_class,
            body_type=truck.body_type,
            has_winch=truck.has_winch,
            low_clearance_capable=truck.low_clearance_capable,
            max_tow_weight_lbs=truck.max_tow_weight_lbs,
        ),
        vehicle=_vehicle_facts(db, job),
    )


def check_truck_for_job(
    db: Session, actor: TenantContext, *, job_id: UUID, truck_id: UUID
) -> Suitability:
    """Read-only suitability preview for the dispatch board."""
    require_permission(db, actor, JOBS_DISPATCH)
    return evaluate_truck(
        db, _company_job(db, actor, job_id), _company_truck(db, actor, truck_id, lock=False)
    )


def _activation_problems(
    db: Session,
    job: Job,
    driver: Driver,
    truck: Truck | None,
    override_reason: str | None,
    *,
    ignore_assignment: UUID | None = None,
) -> tuple[list[str], Suitability | None]:
    problems: list[str] = []
    if _membership(db, driver).status != MembershipStatus.ACTIVE.value:
        problems.append("The driver's company membership isn't active.")
    if driver.duty_status != DutyStatus.ON_DUTY.value:
        problems.append("The driver is off duty.")
    if truck is None:
        return problems + ["Choose a truck before activating."], None
    # Operator qualification: the driver profile's can_operate_<class> flags. Fail closed,
    # and not covered by the suitability override (that's about the vehicle, not the driver).
    if not getattr(driver, f"can_operate_{truck.truck_class}", False):
        problems.append(
            f"This driver isn't set up to operate {truck.truck_class}-duty trucks "
            f"(truck {truck.unit_number}). Update the driver profile first."
        )
    if truck.status != TruckStatus.IN_SERVICE.value:
        problems.append(f"Truck {truck.unit_number} is out of service.")
    busy = _active_for(db, job.company_id, truck_id=truck.id)
    if busy is not None and busy.id != ignore_assignment:
        problems.append(f"Truck {truck.unit_number} is already on another active job.")
    suitability = evaluate_truck(db, job, truck)
    if suitability.needs_override and not override_reason:
        detail = "; ".join(suitability.reasons) or "missing " + ", ".join(suitability.missing)
        problems.append(
            f"Truck {truck.unit_number} is {suitability.verdict.value} ({detail}). "
            "Give an override reason to use it anyway."
        )
    return problems, suitability


# ------------------------------------------------------------------ events


def _assignment_event(
    db: Session,
    actor: TenantContext,
    job: Job,
    action: str,
    assignment: JobAssignment,
    **payload: Any,
) -> None:
    extra = payload.pop("_event_extra", {})
    _event(
        db,
        actor,
        job,
        JobEventType.ASSIGNMENT_CHANGED,
        {
            "action": action,
            "assignment_id": assignment.id,
            "driver_id": assignment.driver_id,
            "truck_id": assignment.truck_id,
            "state": assignment.state,
            **payload,
        },
        **extra,
    )


def _job_by_id(db: Session, company_id: UUID, job_id: UUID) -> Job:
    return db.scalar(select(Job).where(Job.company_id == company_id, Job.id == job_id))


# ------------------------------------------------------------------ assign


def _next_queue_position(db: Session, company_id: UUID, driver_id: UUID) -> int:
    current = db.scalar(
        select(func.max(JobAssignment.queue_position)).where(
            JobAssignment.company_id == company_id,
            JobAssignment.driver_id == driver_id,
            JobAssignment.state == AssignmentState.QUEUED.value,
        )
    )
    return (current or 0) + 1


def _replay_assignment(
    db: Session, actor: TenantContext, key: str, request_hash: str
) -> JobAssignment | None:
    from app.job_models import JobEvent

    event = db.scalar(
        select(JobEvent).where(
            JobEvent.company_id == actor.company_id, JobEvent.idempotency_key == key
        )
    )
    if event is None:
        return None
    if (
        event.event_type != JobEventType.ASSIGNMENT_CHANGED.value
        or event.actor_user_id != actor.user_id
        or event.request_hash != request_hash
    ):
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return db.scalar(
        select(JobAssignment).where(
            JobAssignment.company_id == actor.company_id,
            JobAssignment.id == UUID(event.payload["assignment_id"]),
        )
    )


def assign_job(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    driver_id: UUID,
    truck_id: UUID | None = None,
    override_reason: str | None = None,
    idempotency_key: str | None = None,
) -> JobAssignment:
    """Put a driver (and truck) on a job that hasn't been dispatched yet.

    If the driver has no active job and a truck is given, the assignment becomes
    **active** immediately and must pass every activation check (or carry an override
    reason for suitability). Otherwise it joins the end of the driver's **queue**, with the
    truck recorded as planned but not reserved.
    """
    require_permission(db, actor, JOBS_DISPATCH)
    jid, did = _uuid(job_id, "job_id"), _uuid(driver_id, "driver_id")
    tid = _uuid(truck_id, "truck_id")
    reason = _text(override_reason, "override_reason", max_len=500)
    request_hash = None
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.match(idempotency_key):
            raise JobError("idempotency_key must be 8–80 letters, digits or . _ : -")
        request_hash = _request_hash(
            "assign_job",
            {"job_id": jid, "driver_id": did, "truck_id": tid, "override_reason": reason},
        )
        replay = _replay_assignment(db, actor, idempotency_key, request_hash)
        if replay is not None:
            return replay

    job = _company_job(db, actor, jid, lock=True)  # lock order: job → driver → truck
    if idempotency_key is not None:
        replay = _replay_assignment(db, actor, idempotency_key, request_hash)
        if replay is not None:
            return replay
    if job.status not in _ASSIGNABLE:
        raise JobError(
            f"Only new or quoted jobs can be assigned (this one is {job.status}). "
            "Return it to the queue first, or change the truck on its assignment."
        )
    if _live_assignment(db, actor.company_id, job.id) is not None:
        raise JobConflict("This job already has a driver. Unassign it first.")
    driver = _company_driver(db, actor, did, lock=True)
    if _membership(db, driver).status != MembershipStatus.ACTIVE.value:
        raise AssignmentRejected(["The driver's company membership isn't active."])
    truck = _company_truck(db, actor, tid, lock=True) if tid is not None else None

    activate = truck is not None and _active_for(db, actor.company_id, driver_id=driver.id) is None
    suitability = None
    if activate:
        problems, suitability = _activation_problems(db, job, driver, truck, reason)
        if problems:
            raise AssignmentRejected(problems, suitability)
    elif truck is not None:
        suitability = evaluate_truck(db, job, truck)

    assignment = JobAssignment(
        company_id=actor.company_id,
        job_id=job.id,
        driver_id=driver.id,
        truck_id=truck.id if truck else None,
        state=AssignmentState.ACTIVE.value if activate else AssignmentState.QUEUED.value,
        queue_position=None if activate else _next_queue_position(db, actor.company_id, driver.id),
        suitability_override_reason=reason if suitability and suitability.needs_override else None,
        assigned_by_user_id=actor.user_id,
        activated_at=func.now() if activate else None,
    )
    try:
        with db.begin_nested():
            db.add(assignment)
            db.flush()
            _assignment_event(
                db,
                actor,
                job,
                "assigned",
                assignment,
                suitability=suitability.as_dict() if suitability else None,
                override_reason=assignment.suitability_override_reason,
                _event_extra={"idempotency_key": idempotency_key, "request_hash": request_hash},
            )
            db.flush()
    except IntegrityError as exc:
        if idempotency_key is not None and "uq_job_event_idempotency" in str(exc.orig):
            replay = _replay_assignment(db, actor, idempotency_key, request_hash)
            if replay is not None:
                return replay
        if "uq_assignment_" in str(exc.orig):  # pragma: no cover - locks prevent this
            raise JobConflict("The driver, truck or job was just assigned elsewhere.") from exc
        raise
    db.refresh(assignment)
    return assignment


# ------------------------------------------------------------------ activate / promote


def _activate(
    db: Session,
    actor: TenantContext,
    job: Job,
    assignment: JobAssignment,
    driver: Driver,
    truck: Truck | None,
    override_reason: str | None,
    action: str,
) -> list[str]:
    """Activate if every check passes; return the problems otherwise (nothing changes)."""
    if _active_for(db, job.company_id, driver_id=driver.id) is not None:
        return ["The driver already has an active job."]
    problems, suitability = _activation_problems(db, job, driver, truck, override_reason)
    if problems:
        return problems
    assignment.truck_id = truck.id
    assignment.state = AssignmentState.ACTIVE.value
    assignment.queue_position = None
    assignment.activated_at = func.now()
    if suitability.needs_override:
        assignment.suitability_override_reason = override_reason
    db.flush()
    _assignment_event(
        db,
        actor,
        job,
        action,
        assignment,
        suitability=suitability.as_dict(),
        override_reason=assignment.suitability_override_reason,
    )
    return []


def activate_assignment(
    db: Session,
    actor: TenantContext,
    *,
    assignment_id: UUID,
    truck_id: UUID | None = None,
    override_reason: str | None = None,
) -> JobAssignment:
    """Activate a specific queued assignment by hand (the driver must be free)."""
    require_permission(db, actor, JOBS_DISPATCH)
    aid = _uuid(assignment_id, "assignment_id")
    found = db.scalar(
        scope_to_company(select(JobAssignment).where(JobAssignment.id == aid), JobAssignment, actor)
    )
    if found is None:
        raise JobNotFound("Assignment not found in this company.")
    job = _company_job(db, actor, found.job_id, lock=True)
    driver = _company_driver(db, actor, found.driver_id, lock=True)
    db.refresh(found)
    if found.state != AssignmentState.QUEUED.value:
        raise JobConflict(f"This assignment is {found.state}, not queued.")
    chosen = truck_id if truck_id is not None else found.truck_id
    truck = _company_truck(db, actor, chosen, lock=True) if chosen is not None else None
    reason = _text(override_reason, "override_reason", max_len=500)
    reason = reason or found.suitability_override_reason
    problems = _activate(db, actor, job, found, driver, truck, reason, "activated")
    if problems:
        raise AssignmentRejected(problems)
    db.refresh(found)
    return found


def _promote_next(db: Session, actor: TenantContext, driver_id: UUID) -> None:
    """After a driver's active job ends, try to activate the first job in their queue."""
    driver = db.scalar(
        select(Driver)
        .where(Driver.company_id == actor.company_id, Driver.id == driver_id)
        .with_for_update()
    )
    if _active_for(db, actor.company_id, driver_id=driver_id) is not None:
        return
    nxt = db.scalar(
        select(JobAssignment)
        .where(
            JobAssignment.company_id == actor.company_id,
            JobAssignment.driver_id == driver_id,
            JobAssignment.state == AssignmentState.QUEUED.value,
        )
        .order_by(JobAssignment.queue_position, JobAssignment.assigned_at, JobAssignment.id)
        .limit(1)
        .with_for_update()
    )
    if nxt is None:
        return
    job = _job_by_id(db, actor.company_id, nxt.job_id)
    truck = (
        db.scalar(
            select(Truck)
            .where(Truck.company_id == actor.company_id, Truck.id == nxt.truck_id)
            .with_for_update()
        )
        if nxt.truck_id is not None
        else None
    )
    problems = _activate(
        db, actor, job, nxt, driver, truck, nxt.suitability_override_reason, "promoted"
    )
    if problems:
        _assignment_event(db, actor, job, "promotion_blocked", nxt, problems=problems)


def end_job_assignment(
    db: Session, actor: TenantContext, job: Job, reason: AssignmentEndReason
) -> JobAssignment | None:
    """End the job's live assignment (if any) and promote the driver's next queued job.

    Called by ``change_job_status`` when a job ends or goes back to the queue, inside the
    same transaction. The caller already holds the job row lock (job → driver → truck).
    """
    live = db.scalar(
        select(JobAssignment)
        .where(
            JobAssignment.company_id == job.company_id,
            JobAssignment.job_id == job.id,
            JobAssignment.state != AssignmentState.ENDED.value,
        )
        .with_for_update()
    )
    if live is None:
        return None
    was_active = live.state == AssignmentState.ACTIVE.value
    live.state = AssignmentState.ENDED.value
    live.queue_position = None
    live.ended_at = func.now()
    live.end_reason = reason.value
    db.flush()
    _assignment_event(db, actor, job, "ended", live, end_reason=reason.value)
    if was_active:
        _promote_next(db, actor, live.driver_id)
    return live


def unassign_job(db: Session, actor: TenantContext, *, job_id: UUID, reason: str) -> JobAssignment:
    """Remove the driver from a job that hasn't been dispatched yet."""
    require_permission(db, actor, JOBS_DISPATCH)
    cleaned = _text(reason, "reason", max_len=500, required=True)
    job = _company_job(db, actor, job_id, lock=True)
    if job.status not in _ASSIGNABLE:
        raise JobError(
            "Only new or quoted jobs can be unassigned; return a dispatched job to the "
            "queue instead."
        )
    ended = end_job_assignment(db, actor, job, AssignmentEndReason.UNASSIGNED)
    if ended is None:
        raise JobError("This job has no driver to remove.")
    _event(db, actor, job, JobEventType.NOTE_ADDED, {"note": f"Unassigned: {cleaned}"})
    db.flush()
    return ended


def change_assignment_truck(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    truck_id: UUID,
    reason: str,
    override_reason: str | None = None,
) -> JobAssignment:
    """Swap the truck on a job's active assignment (e.g. a breakdown en route, §8)."""
    require_permission(db, actor, JOBS_DISPATCH)
    cleaned = _text(reason, "reason", max_len=500, required=True)
    job = _company_job(db, actor, job_id, lock=True)
    live = _active_for(db, actor.company_id, job_id=job.id)
    if live is None:
        raise JobError("This job has no active assignment.")
    driver = _company_driver(db, actor, live.driver_id, lock=True)
    truck = _company_truck(db, actor, truck_id, lock=True)
    if truck.id == live.truck_id:
        raise JobError("That truck is already on this job.")
    override = _text(override_reason, "override_reason", max_len=500)
    problems, suitability = _activation_problems(
        db, job, driver, truck, override, ignore_assignment=live.id
    )
    if problems:
        raise AssignmentRejected(problems, suitability)
    previous = live.truck_id
    live.truck_id = truck.id
    live.suitability_override_reason = override if suitability.needs_override else None
    db.flush()
    _assignment_event(
        db,
        actor,
        job,
        "truck_changed",
        live,
        previous_truck_id=previous,
        reason=cleaned,
        suitability=suitability.as_dict(),
        override_reason=live.suitability_override_reason,
    )
    db.flush()
    return live


def reorder_queue(
    db: Session, actor: TenantContext, *, driver_id: UUID, assignment_ids: list[UUID]
) -> list[JobAssignment]:
    """Set the order of a driver's queued jobs. The list must be exactly their queue."""
    require_permission(db, actor, JOBS_DISPATCH)
    driver = _company_driver(db, actor, driver_id, lock=True)
    queued = list(
        db.scalars(
            select(JobAssignment)
            .where(
                JobAssignment.company_id == actor.company_id,
                JobAssignment.driver_id == driver.id,
                JobAssignment.state == AssignmentState.QUEUED.value,
            )
            .with_for_update()
        )
    )
    wanted = [_uuid(a, "assignment_id") for a in assignment_ids]
    by_id = {a.id: a for a in queued}
    if sorted(map(str, wanted)) != sorted(map(str, by_id)) or len(set(wanted)) != len(wanted):
        raise JobConflict("The queue changed; reload it and list every queued job once.")
    for position, aid in enumerate(wanted, start=1):
        assignment = by_id[aid]
        if assignment.queue_position != position:
            assignment.queue_position = position
            _assignment_event(
                db,
                actor,
                _job_by_id(db, actor.company_id, assignment.job_id),
                "requeued",
                assignment,
                queue_position=position,
            )
    db.flush()
    return [by_id[a] for a in wanted]


# ------------------------------------------------------------------ reads and facts


def job_assignment(db: Session, actor: TenantContext, *, job_id: Any) -> JobAssignment | None:
    """The job's current (active or queued) assignment, for the dispatch job panel.

    Office view (``jobs.view_all``), like a driver's queue: dispatch uses it to see who has
    the call and to phone them. ``None`` when nobody is assigned.
    """
    require_permission(db, actor, JOBS_VIEW_ALL)
    job = _company_job(db, actor, job_id)
    return _live_assignment(db, actor.company_id, job.id)


def driver_queue(db: Session, actor: TenantContext, *, driver_id: UUID) -> list[JobAssignment]:
    """The driver's active assignment (if any) followed by their queue, in order."""
    require_permission(db, actor, JOBS_VIEW_ALL)
    driver = _company_driver(db, actor, driver_id, lock=False)
    statement = (
        select(JobAssignment)
        .where(
            JobAssignment.driver_id == driver.id,
            JobAssignment.state != AssignmentState.ENDED.value,
        )
        .order_by(
            (JobAssignment.state != AssignmentState.ACTIVE.value),
            JobAssignment.queue_position,
            JobAssignment.assigned_at,
        )
    )
    return list(db.scalars(scope_to_company(statement, JobAssignment, actor)))


def _actor_driver(db: Session, actor: TenantContext) -> Driver | None:
    return db.scalar(
        select(Driver)
        .join(
            CompanyMembership,
            (CompanyMembership.id == Driver.membership_id)
            & (CompanyMembership.company_id == Driver.company_id),
        )
        .where(
            Driver.company_id == actor.company_id,
            CompanyMembership.user_id == actor.user_id,
        )
    )


def my_jobs(db: Session, actor: TenantContext) -> list[Job]:
    """Jobs assigned to the calling driver: the active one first, then their queue."""
    require_permission(db, actor, JOBS_VIEW)
    driver = _actor_driver(db, actor)
    if driver is None:
        return []
    statement = (
        select(Job)
        .join(
            JobAssignment,
            (JobAssignment.job_id == Job.id) & (JobAssignment.company_id == Job.company_id),
        )
        .where(
            Job.company_id == actor.company_id,
            JobAssignment.driver_id == driver.id,
            JobAssignment.state != AssignmentState.ENDED.value,
        )
        .order_by(
            (JobAssignment.state != AssignmentState.ACTIVE.value),
            JobAssignment.queue_position,
        )
    )
    return list(db.scalars(statement))


def is_assignee(db: Session, actor: TenantContext, job: Job, *, active_only: bool) -> bool:
    driver = _actor_driver(db, actor)
    if driver is None:
        return False
    states = [AssignmentState.ACTIVE.value]
    if not active_only:
        states.append(AssignmentState.QUEUED.value)
    return (
        db.scalar(
            select(JobAssignment.id).where(
                JobAssignment.company_id == actor.company_id,
                JobAssignment.job_id == job.id,
                JobAssignment.driver_id == driver.id,
                JobAssignment.state.in_(states),
            )
        )
        is not None
    )


def can_view_job(db: Session, actor: TenantContext, job: Job) -> bool:
    granted = effective_permissions(db, actor)
    if JOBS_VIEW_ALL in granted:
        return True
    return JOBS_VIEW in granted and is_assignee(db, actor, job, active_only=False)


def transition_facts(db: Session, actor: TenantContext, job: Job) -> TransitionFacts:
    """Assignment facts for the state machine (pricing facts arrive in step 5)."""
    live = _active_for(db, job.company_id, job_id=job.id)
    ready = False
    if live is not None:
        driver = db.scalar(
            select(Driver).where(Driver.company_id == job.company_id, Driver.id == live.driver_id)
        )
        truck = db.scalar(
            select(Truck).where(Truck.company_id == job.company_id, Truck.id == live.truck_id)
        )
        problems, _ = _activation_problems(
            db, job, driver, truck, live.suitability_override_reason, ignore_assignment=live.id
        )
        ready = not problems
    return TransitionFacts(
        assignment_ready=ready,
        actor_is_assignee=is_assignee(db, actor, job, active_only=True),
    )


def has_active_assignment(db: Session, company_id: UUID, driver_id: UUID) -> bool:
    return _active_for(db, company_id, driver_id=driver_id) is not None

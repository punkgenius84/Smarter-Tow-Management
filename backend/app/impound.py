"""Impound lot custody (Milestone 5) and parties on a call (issue #67).

Tenant rules as everywhere else: every query is pinned to ``actor.company_id`` and another
company's record, job or party is "not found". Everything here is append-only; current state
(where the vehicle is, which holds are active, whether it has left) is derived from the event
history. Every change locks the job row first, so two staff members can't race a release
against a new hold (the runtime role can't lock the append-only rows themselves).

Who may do what:

- ``impound.view``: the lot list, a vehicle's history, the parties on a call.
- ``impound.manage``: take a vehicle into impound, move it, place a hold, add a note, record
  or correct a party.
- ``impound.release``: lift a hold and release the vehicle.

Release fails closed: it is refused while any hold is active, once the vehicle has already
been released, and unless staff confirm they checked the photo ID of the person collecting it.
ID numbers are never stored.

What this module deliberately does not do: no storage charges, no legal deadlines, no notice
letters, no lien or title steps. The day count shown to staff is plain calendar days in the
company's time zone, for information only. Milestone 6 adds cited, configurable timelines on
top of these records; nothing here decides a legal outcome.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import effective_permissions, require_permission
from app.dispatch_validation import InvalidValue, normalize_email, normalize_phone
from app.fleet_upkeep import company_today
from app.impound_models import (
    HoldKind,
    ImpoundEvent,
    ImpoundEventKind,
    ImpoundRecord,
    JobParty,
    PartyRole,
    ReleasedToRole,
)
from app.job_models import TOWING_SERVICES, Job, JobStatus, JobVehicle
from app.jobs import JobConflict, JobError, JobNotFound, _company_job
from app.models import AuditEvent, Company, User
from app.payments import PAYMENTS_VIEW, bill_status
from app.tenant import TenantContext, scope_to_company

IMPOUND_VIEW = "impound.view"
IMPOUND_MANAGE = "impound.manage"
IMPOUND_RELEASE = "impound.release"

INTAKE_STATUSES = frozenset({JobStatus.AT_DEST.value, JobStatus.COMPLETED.value})
LIST_STATES = ("in_custody", "released", "all")
LIST_LIMIT = 500
VEHICLE_FIELDS = (
    "vin", "model_year", "make", "model", "color", "plate", "plate_state", "drivable",
    "keys_present", "condition_notes",
)


class ImpoundError(JobError):
    """Bad impound request (message is safe to show): HTTP 422."""


class ImpoundNotFound(JobNotFound):
    """No such impound record, hold or party in this company: HTTP 404."""


class ImpoundConflict(JobConflict):
    """The record changed in a way that blocks this action (already released etc.): 409."""


# ----------------------------------------------------------------- helpers


def _text(value: Any, field: str, *, max_len: int, required: bool) -> str | None:
    if value is None:
        if required:
            raise ImpoundError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise ImpoundError(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise ImpoundError(f"{field} is required.")
        return None
    if len(cleaned) > max_len:
        raise ImpoundError(f"{field} can be at most {max_len} characters.")
    return cleaned


def _choice(value: Any, kind: type, field: str) -> str:
    try:
        return kind(value).value
    except ValueError as exc:
        allowed = ", ".join(v.value for v in kind)
        raise ImpoundError(f"Invalid {field} {value!r}; expected one of: {allowed}.") from exc


def _audit(db: Session, actor: TenantContext, action: str, target_type: str, target_id, **details):
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details,
        )
    )


def _names(db: Session, user_ids: set[UUID]) -> dict[UUID, str]:
    if not user_ids:
        return {}
    return dict(db.execute(select(User.id, User.display_name).where(User.id.in_(user_ids))).all())


def _record(
    db: Session, actor: TenantContext, impound_id: UUID, *, lock_job: bool = False
) -> ImpoundRecord:
    record = db.scalar(
        scope_to_company(
            select(ImpoundRecord).where(ImpoundRecord.id == impound_id), ImpoundRecord, actor
        )
    )
    if record is None:
        raise ImpoundNotFound("Impound record not found in this company.")
    if lock_job:
        _company_job(db, actor, record.job_id, lock=True)
    return record


def _events(db: Session, record: ImpoundRecord) -> list[ImpoundEvent]:
    return list(
        db.scalars(
            select(ImpoundEvent)
            .where(
                ImpoundEvent.company_id == record.company_id,
                ImpoundEvent.impound_id == record.id,
            )
            .order_by(ImpoundEvent.created_at, ImpoundEvent.id)
        )
    )


def _state(record: ImpoundRecord, events: list[ImpoundEvent]) -> dict:
    lifted = {e.lifts_hold_id for e in events if e.kind == ImpoundEventKind.HOLD_LIFTED.value}
    active = [
        e for e in events if e.kind == ImpoundEventKind.HOLD_PLACED.value and e.id not in lifted
    ]
    location = record.location
    for e in events:
        if e.kind == ImpoundEventKind.MOVED.value:
            location = e.details.get("to", location)
    released = next((e for e in events if e.kind == ImpoundEventKind.RELEASED.value), None)
    return {"active_holds": active, "location": location, "released": released}


def _days_held(db: Session, record: ImpoundRecord, released_at: datetime | None) -> int:
    """Calendar days between intake and release (or today), company time zone. Informational."""
    start = _local_date(db, record.company_id, record.intake_at)
    end = _local_date(db, record.company_id, released_at) if released_at else company_today(
        db, record.company_id
    )
    return max((end - start).days, 0)


def _local_date(db: Session, company_id: UUID, moment: datetime) -> date:
    return company_today(db, company_id, now=moment.astimezone(UTC))


def _not_released(state: dict) -> None:
    if state["released"] is not None:
        raise ImpoundConflict("This vehicle has already been released.")


def _event(
    db: Session,
    actor: TenantContext,
    record: ImpoundRecord,
    kind: ImpoundEventKind,
    details: dict,
    *,
    lifts_hold_id: UUID | None = None,
) -> ImpoundEvent:
    event = ImpoundEvent(
        company_id=actor.company_id,
        impound_id=record.id,
        kind=kind.value,
        lifts_hold_id=lifts_hold_id,
        details=details,
        actor_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
    except IntegrityError as exc:
        # Unique guards: one release per vehicle, one lift per hold. The job lock makes these
        # unreachable in practice; the database still has the last word.
        raise ImpoundConflict("Someone else just changed this vehicle; reload and retry.") from exc
    return event


# ----------------------------------------------------------------- intake


def take_into_impound(
    db: Session,
    actor: TenantContext,
    *,
    job_id: Any,
    location: Any,
    condition_notes: Any = None,
    keys_present: bool | None = None,
) -> ImpoundRecord:
    """Record that the towed vehicle on ``job_id`` is now held at the company's lot.

    The job must be a towing service that has reached its destination (or is completed), and
    must have the vehicle recorded with a VIN or a plate. The vehicle details are copied as
    they stand now, so later corrections to the job don't rewrite what was taken in.
    """
    require_permission(db, actor, IMPOUND_MANAGE)
    job = _company_job(db, actor, job_id, lock=True)
    if job.service_type not in {s.value for s in TOWING_SERVICES}:
        raise ImpoundError("Only a tow, transport or accident recovery can go into impound.")
    if job.status not in INTAKE_STATUSES:
        raise ImpoundError(
            "The vehicle can go into impound once the job is at its destination or completed."
        )
    where = _text(location, "Lot location", max_len=80, required=True)
    notes = _text(condition_notes, "Condition notes", max_len=2000, required=False)
    if keys_present is not None and not isinstance(keys_present, bool):
        raise ImpoundError("Keys present must be yes, no or unknown.")
    vehicle = db.scalar(
        select(JobVehicle).where(
            JobVehicle.company_id == actor.company_id, JobVehicle.job_id == job.id
        )
    )
    if vehicle is None or not (vehicle.vin or vehicle.plate):
        raise ImpoundError("Record the vehicle's VIN or plate on the job before impounding it.")
    snapshot = {field: getattr(vehicle, field) for field in VEHICLE_FIELDS}
    existing = db.scalar(
        select(ImpoundRecord.id).where(
            ImpoundRecord.company_id == actor.company_id, ImpoundRecord.job_id == job.id
        )
    )
    if existing is not None:
        raise ImpoundConflict("This job's vehicle is already in the impound records.")
    record = ImpoundRecord(
        company_id=actor.company_id,
        job_id=job.id,
        vehicle=snapshot,
        location=where,
        condition_notes=notes,
        keys_present=vehicle.keys_present if keys_present is None else keys_present,
        intake_by_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(record)
            db.flush()
    except IntegrityError as exc:
        raise ImpoundConflict("This job's vehicle is already in the impound records.") from exc
    _audit(
        db, actor, "impound.intake", "impound_record", record.id,
        job_id=str(job.id), job_number=job.number, location=where,
    )
    db.flush()
    return record


# ----------------------------------------------------------------- custody events


def move_vehicle(
    db: Session, actor: TenantContext, *, impound_id: UUID, location: Any, note: Any = None
) -> ImpoundEvent:
    require_permission(db, actor, IMPOUND_MANAGE)
    record = _record(db, actor, impound_id, lock_job=True)
    state = _state(record, _events(db, record))
    _not_released(state)
    to = _text(location, "New lot location", max_len=80, required=True)
    if to == state["location"]:
        raise ImpoundError("The vehicle is already at that location.")
    details = {"from": state["location"], "to": to}
    why = _text(note, "Note", max_len=500, required=False)
    if why:
        details["note"] = why
    event = _event(db, actor, record, ImpoundEventKind.MOVED, details)
    _audit(db, actor, "impound.moved", "impound_record", record.id, **details)
    db.flush()
    return event


def place_hold(
    db: Session,
    actor: TenantContext,
    *,
    impound_id: UUID,
    kind: Any,
    reason: Any,
    requested_by: Any = None,
    reference: Any = None,
) -> ImpoundEvent:
    """Block release until the hold is lifted (police hold, insurer, dispute, unpaid, other)."""
    require_permission(db, actor, IMPOUND_MANAGE)
    record = _record(db, actor, impound_id, lock_job=True)
    _not_released(_state(record, _events(db, record)))
    details = {
        "hold_kind": _choice(kind, HoldKind, "hold kind"),
        "reason": _text(reason, "Reason", max_len=500, required=True),
    }
    who = _text(requested_by, "Requested by", max_len=120, required=False)
    ref = _text(reference, "Reference", max_len=60, required=False)
    if who:
        details["requested_by"] = who
    if ref:
        details["reference"] = ref
    event = _event(db, actor, record, ImpoundEventKind.HOLD_PLACED, details)
    _audit(db, actor, "impound.hold_placed", "impound_record", record.id,
           hold_id=str(event.id), **details)
    db.flush()
    return event


def lift_hold(
    db: Session, actor: TenantContext, *, impound_id: UUID, hold_id: UUID, reason: Any
) -> ImpoundEvent:
    require_permission(db, actor, IMPOUND_RELEASE)
    record = _record(db, actor, impound_id, lock_job=True)
    events = _events(db, record)
    state = _state(record, events)
    _not_released(state)
    hold = next(
        (e for e in events if e.id == hold_id and e.kind == ImpoundEventKind.HOLD_PLACED.value),
        None,
    )
    if hold is None:
        raise ImpoundNotFound("Hold not found on this vehicle.")
    if hold not in state["active_holds"]:
        raise ImpoundConflict("That hold has already been lifted.")
    details = {
        "hold_kind": hold.details.get("hold_kind"),
        "reason": _text(reason, "Reason", max_len=500, required=True),
    }
    event = _event(db, actor, record, ImpoundEventKind.HOLD_LIFTED, details, lifts_hold_id=hold.id)
    _audit(db, actor, "impound.hold_lifted", "impound_record", record.id,
           hold_id=str(hold.id), **details)
    db.flush()
    return event


def add_note(db: Session, actor: TenantContext, *, impound_id: UUID, note: Any) -> ImpoundEvent:
    require_permission(db, actor, IMPOUND_MANAGE)
    record = _record(db, actor, impound_id, lock_job=True)
    text = _text(note, "Note", max_len=1000, required=True)
    return _event(db, actor, record, ImpoundEventKind.NOTE, {"note": text})


def release_vehicle(
    db: Session,
    actor: TenantContext,
    *,
    impound_id: UUID,
    released_to_name: Any,
    released_to_role: Any,
    id_checked: Any,
    note: Any = None,
    unpaid_acknowledged: Any = False,
) -> ImpoundEvent:
    """Hand the vehicle over. Refused while any hold is active or without an ID check.

    The tow bill is checked too: while it isn't paid in full (or isn't invoiced yet), the
    release needs ``unpaid_acknowledged`` so nobody lets a vehicle go without seeing that.
    What was owed at that moment is kept on the release. A vehicle that mustn't leave
    unpaid still gets an "unpaid" hold, which blocks release outright.
    """
    require_permission(db, actor, IMPOUND_RELEASE)
    record = _record(db, actor, impound_id, lock_job=True)
    state = _state(record, _events(db, record))
    _not_released(state)
    if state["active_holds"]:
        count = len(state["active_holds"])
        raise ImpoundConflict(
            f"This vehicle has {count} active hold{'s' if count != 1 else ''}; "
            "lift them before releasing it."
        )
    if id_checked is not True:
        raise ImpoundError("Confirm you checked the photo ID of the person collecting it.")
    details = {
        "released_to_name": _text(released_to_name, "Released to", max_len=160, required=True),
        "released_to_role": _choice(released_to_role, ReleasedToRole, "released-to role"),
        "id_checked": True,
        "from_location": state["location"],
    }
    why = _text(note, "Note", max_len=500, required=False)
    if why:
        details["note"] = why
    job = db.scalar(
        select(Job).where(Job.company_id == actor.company_id, Job.id == record.job_id)
    )
    bill = bill_status(db, job) if job is not None else {"status": "not_invoiced"}
    if bill["status"] != "paid" and unpaid_acknowledged is not True:
        # The amount is shown only to people who may see money (payments.view).
        if bill["status"] == "not_invoiced":
            owed = "isn't invoiced yet"
        elif PAYMENTS_VIEW in effective_permissions(db, actor):
            owed = f"still has ${bill['balance_minor'] / 100:,.2f} owed"
        else:
            owed = "isn't paid in full"
        raise ImpoundConflict(
            f"The tow bill for this vehicle {owed}. Confirm you're releasing it anyway, "
            "or record the payment first."
        )
    if bill["status"] != "paid":
        details["bill_at_release"] = {
            "status": bill["status"], "balance_minor": bill.get("balance_minor", 0)
        }
    storage = _storage_now(db, actor, record)
    if storage is not None:
        details["storage_at_release"] = storage
    event = _event(db, actor, record, ImpoundEventKind.RELEASED, details)
    _audit(db, actor, "impound.released", "impound_record", record.id, **details)
    db.flush()
    return event


# ----------------------------------------------------------------- reading


def list_impounds(db: Session, actor: TenantContext, *, state: str = "in_custody") -> list[dict]:
    require_permission(db, actor, IMPOUND_VIEW)
    if state not in LIST_STATES:
        raise ImpoundError(f"state must be one of: {', '.join(LIST_STATES)}.")
    statement = (
        select(ImpoundRecord, Job.number)
        .join(Job, (Job.id == ImpoundRecord.job_id) & (Job.company_id == ImpoundRecord.company_id))
        .where(ImpoundRecord.company_id == actor.company_id)
    )
    # Filter by state in the query, before the row cap, so released records can't push
    # vehicles still on the lot out of the list.
    released = (
        select(ImpoundEvent.id)
        .where(
            ImpoundEvent.company_id == ImpoundRecord.company_id,
            ImpoundEvent.impound_id == ImpoundRecord.id,
            ImpoundEvent.kind == ImpoundEventKind.RELEASED.value,
        )
        .exists()
    )
    if state == "in_custody":
        statement = statement.where(~released)
    elif state == "released":
        statement = statement.where(released)
    rows = db.execute(
        statement.order_by(ImpoundRecord.intake_at.desc(), ImpoundRecord.id).limit(LIST_LIMIT)
    ).all()
    if not rows:
        return []
    all_events = list(
        db.scalars(
            select(ImpoundEvent)
            .where(
                ImpoundEvent.company_id == actor.company_id,
                ImpoundEvent.impound_id.in_([r.id for r, _ in rows]),
            )
            .order_by(ImpoundEvent.created_at, ImpoundEvent.id)
        )
    )
    by_record: dict[UUID, list[ImpoundEvent]] = {}
    for e in all_events:
        by_record.setdefault(e.impound_id, []).append(e)
    out = []
    for record, number in rows:
        s = _state(record, by_record.get(record.id, []))
        released_at = s["released"].created_at if s["released"] else None
        if state == "in_custody" and released_at is not None:
            continue
        if state == "released" and released_at is None:
            continue
        out.append(
            {
                "id": record.id,
                "job_id": record.job_id,
                "job_number": number,
                "vehicle": record.vehicle,
                "location": s["location"],
                "intake_at": record.intake_at,
                "days_held": _days_held(db, record, released_at),
                "active_holds": len(s["active_holds"]),
                "released_at": released_at,
            }
        )
    return out


def impound_for_job(db: Session, actor: TenantContext, *, job_id: Any) -> UUID | None:
    """The impound record id for a job, if any (so the job panel can link to it)."""
    require_permission(db, actor, IMPOUND_VIEW)
    job = _company_job(db, actor, job_id)
    return db.scalar(
        select(ImpoundRecord.id).where(
            ImpoundRecord.company_id == actor.company_id, ImpoundRecord.job_id == job.id
        )
    )


def impound_detail(db: Session, actor: TenantContext, *, impound_id: UUID) -> dict:
    require_permission(db, actor, IMPOUND_VIEW)
    record = _record(db, actor, impound_id)
    events = _events(db, record)
    s = _state(record, events)
    job_number = db.scalar(
        select(Job.number).where(Job.company_id == actor.company_id, Job.id == record.job_id)
    )
    names = _names(db, {record.intake_by_user_id, *(e.actor_user_id for e in events)})
    lifted = {
        e.lifts_hold_id: e for e in events if e.kind == ImpoundEventKind.HOLD_LIFTED.value
    }
    released_at = s["released"].created_at if s["released"] else None
    granted = effective_permissions(db, actor)
    return {
        "id": record.id,
        "job_id": record.job_id,
        "job_number": job_number,
        "vehicle": record.vehicle,
        "intake_location": record.location,
        "location": s["location"],
        "condition_notes": record.condition_notes,
        "keys_present": record.keys_present,
        "intake_by": names.get(record.intake_by_user_id, ""),
        "intake_at": record.intake_at,
        "days_held": _days_held(db, record, released_at),
        "released_at": released_at,
        "released": _shown(s["released"].details, granted) if s["released"] else None,
        "holds": [
            {
                "id": e.id,
                "hold_kind": e.details.get("hold_kind"),
                "reason": e.details.get("reason"),
                "requested_by": e.details.get("requested_by"),
                "reference": e.details.get("reference"),
                "placed_by": names.get(e.actor_user_id, ""),
                "placed_at": e.created_at,
                "active": e in s["active_holds"],
                "lifted_at": lifted[e.id].created_at if e.id in lifted else None,
                "lifted_by": names.get(lifted[e.id].actor_user_id, "") if e.id in lifted else None,
                "lift_reason": lifted[e.id].details.get("reason") if e.id in lifted else None,
            }
            for e in events
            if e.kind == ImpoundEventKind.HOLD_PLACED.value
        ],
        "events": [
            {
                "id": e.id,
                "kind": e.kind,
                "details": _shown(e.details, granted),
                "by": names.get(e.actor_user_id, ""),
                "at": e.created_at,
            }
            for e in events
        ],
        "parties": current_parties(db, actor, job_id=record.job_id),
        "can_manage": IMPOUND_MANAGE in granted,
        "can_release": IMPOUND_RELEASE in granted,
        **_bill(db, actor, record.job_id, granted),
        "storage": _storage(db, actor, record, s["released"], granted),
    }


# Money kept on an event (what was owed and the storage figure at release). Only people with
# payments.view see it; everyone with impound.view still sees the rest of the history.
_MONEY_DETAILS = frozenset({"bill_at_release", "storage_at_release"})


def _shown(details: dict, granted: frozenset[str]) -> dict:
    if PAYMENTS_VIEW in granted:
        return details
    return {k: v for k, v in details.items() if k not in _MONEY_DETAILS}


def _daily_rate(db: Session, actor: TenantContext) -> int | None:
    return db.scalar(
        select(Company.impound_daily_rate_minor).where(Company.id == actor.company_id)
    )


def _storage_now(db: Session, actor: TenantContext, record: ImpoundRecord) -> dict | None:
    """The owner's daily rate times the days stored so far, or None with no rate set.

    Shown only: never added to an invoice, and no legal limit is applied.
    """
    rate = _daily_rate(db, actor)
    if rate is None:
        return None
    days = _days_held(db, record, None)
    return {"daily_rate_minor": rate, "days": days, "total_minor": rate * days}


def _storage(
    db: Session,
    actor: TenantContext,
    record: ImpoundRecord,
    released: ImpoundEvent | None,
    granted: frozenset[str],
) -> dict | None:
    """Storage for the release screen; only for people who can see money (payments.view).

    A released vehicle shows what was worked out at its release, so a later rate change
    doesn't rewrite it; one released before any rate was set shows none.
    """
    if PAYMENTS_VIEW not in granted:
        return None
    if released is not None:
        return released.details.get("storage_at_release")
    return _storage_now(db, actor, record)


def _bill(db: Session, actor: TenantContext, job_id: UUID, granted: frozenset[str]) -> dict:
    """The tow bill's status for the release screen; the amount only with payments.view."""
    job = db.scalar(select(Job).where(Job.company_id == actor.company_id, Job.id == job_id))
    bill = bill_status(db, job) if job is not None else {"status": "not_invoiced"}
    shows_money = PAYMENTS_VIEW in granted
    return {
        "bill_status": bill["status"],
        "bill_balance_minor": bill.get("balance_minor", 0) if shows_money else None,
    }


# ----------------------------------------------------------------- parties (issue #67)


def _party_fields(
    *,
    role: Any,
    name: Any,
    source: Any,
    address_line1: Any = None,
    address_line2: Any = None,
    city: Any = None,
    state: Any = None,
    postal_code: Any = None,
    phone: Any = None,
    email: Any = None,
) -> dict:
    line1 = _text(address_line1, "Address", max_len=160, required=False)
    line2 = _text(address_line2, "Address line 2", max_len=160, required=False)
    town = _text(city, "City", max_len=80, required=False)
    st = _text(state, "State", max_len=40, required=False)
    zip_code = _text(postal_code, "ZIP code", max_len=10, required=False)
    given = [v for v in (line1, town, st, zip_code) if v is not None]
    if given and len(given) != 4:
        raise ImpoundError("A mailing address needs street, city, state and ZIP code.")
    if line2 and not line1:
        raise ImpoundError("Address line 2 needs a street address.")
    if st is not None:
        st = st.upper()
        if len(st) != 2 or not st.isalpha() or not st.isascii():
            raise ImpoundError("State must be a two-letter code like FL.")
    if zip_code is not None:
        digits = zip_code.replace("-", "")
        if not (digits.isdigit() and digits.isascii() and len(digits) in (5, 9)):
            raise ImpoundError("ZIP code must be 5 digits or ZIP+4.")
        zip_code = digits if len(digits) == 5 else f"{digits[:5]}-{digits[5:]}"
    try:
        tel = normalize_phone(phone) if _text(phone, "Phone", max_len=30, required=False) else None
        mail = (
            normalize_email(email) if _text(email, "Email", max_len=254, required=False) else None
        )
    except InvalidValue as exc:
        raise ImpoundError(str(exc)) from exc
    return {
        "role": _choice(role, PartyRole, "party role"),
        "name": _text(name, "Name", max_len=160, required=True),
        "address_line1": line1,
        "address_line2": line2,
        "city": town,
        "state": st,
        "postal_code": zip_code,
        "phone": tel,
        "email": mail,
        "source": _text(source, "Where this came from", max_len=200, required=True),
    }


def _party(db: Session, actor: TenantContext, party_id: UUID) -> JobParty:
    party = db.scalar(
        scope_to_company(select(JobParty).where(JobParty.id == party_id), JobParty, actor)
    )
    if party is None:
        raise ImpoundNotFound("Party not found in this company.")
    return party


def _is_superseded(db: Session, party: JobParty) -> bool:
    return (
        db.scalar(
            select(JobParty.id).where(
                JobParty.company_id == party.company_id, JobParty.supersedes_id == party.id
            )
        )
        is not None
    )


def _add_party_row(db: Session, actor: TenantContext, row: JobParty, action: str) -> JobParty:
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        raise ImpoundConflict("Someone else just changed this party; reload and retry.") from exc
    _audit(
        db, actor, action, "job_party", row.id,
        job_id=str(row.job_id), role=row.role,
        supersedes_id=str(row.supersedes_id) if row.supersedes_id else None,
        withdrawn=row.withdrawn,
    )
    db.flush()
    return row


def add_party(db: Session, actor: TenantContext, *, job_id: Any, **fields: Any) -> JobParty:
    """Record an owner, lienholder, insurer or other party, with where the details came from."""
    require_permission(db, actor, IMPOUND_MANAGE)
    job = _company_job(db, actor, job_id, lock=True)
    values = _party_fields(**fields)
    row = JobParty(
        company_id=actor.company_id, job_id=job.id, recorded_by_user_id=actor.user_id, **values
    )
    return _add_party_row(db, actor, row, "job_party.recorded")


def change_party(
    db: Session, actor: TenantContext, *, party_id: UUID, change_reason: Any, **fields: Any
) -> JobParty:
    """Correct a party: a new row replaces the old one, which stays in the history."""
    require_permission(db, actor, IMPOUND_MANAGE)
    old = _party(db, actor, party_id)
    _company_job(db, actor, old.job_id, lock=True)
    if old.withdrawn or _is_superseded(db, old):
        raise ImpoundConflict("That entry has already been changed or removed; reload.")
    values = _party_fields(**fields)
    row = JobParty(
        company_id=actor.company_id,
        job_id=old.job_id,
        supersedes_id=old.id,
        change_reason=_text(change_reason, "Reason for the change", max_len=500, required=True),
        recorded_by_user_id=actor.user_id,
        **values,
    )
    return _add_party_row(db, actor, row, "job_party.changed")


def withdraw_party(
    db: Session, actor: TenantContext, *, party_id: UUID, reason: Any
) -> JobParty:
    """Remove a party recorded in error (or no longer involved). The history keeps it."""
    require_permission(db, actor, IMPOUND_MANAGE)
    old = _party(db, actor, party_id)
    _company_job(db, actor, old.job_id, lock=True)
    if old.withdrawn or _is_superseded(db, old):
        raise ImpoundConflict("That entry has already been changed or removed; reload.")
    row = JobParty(
        company_id=actor.company_id,
        job_id=old.job_id,
        supersedes_id=old.id,
        withdrawn=True,
        change_reason=_text(reason, "Reason for removing", max_len=500, required=True),
        recorded_by_user_id=actor.user_id,
        role=old.role,
        name=old.name,
        source=old.source,
    )
    return _add_party_row(db, actor, row, "job_party.withdrawn")


def current_parties(db: Session, actor: TenantContext, *, job_id: Any) -> list[dict]:
    """Parties on the call now: entries nobody has replaced, minus removals."""
    require_permission(db, actor, IMPOUND_VIEW)
    job = _company_job(db, actor, job_id)
    rows = list(
        db.scalars(
            select(JobParty)
            .where(JobParty.company_id == actor.company_id, JobParty.job_id == job.id)
            .order_by(JobParty.created_at, JobParty.id)
        )
    )
    replaced = {r.supersedes_id for r in rows if r.supersedes_id is not None}
    names = _names(db, {r.recorded_by_user_id for r in rows})
    return [
        {
            "id": r.id,
            "role": r.role,
            "name": r.name,
            "address_line1": r.address_line1,
            "address_line2": r.address_line2,
            "city": r.city,
            "state": r.state,
            "postal_code": r.postal_code,
            "phone": r.phone,
            "email": r.email,
            "source": r.source,
            "has_mailing_address": r.address_line1 is not None,
            "recorded_by": names.get(r.recorded_by_user_id, ""),
            "recorded_at": r.created_at,
            "changed": r.supersedes_id is not None,
        }
        for r in rows
        if r.id not in replaced and not r.withdrawn
    ]

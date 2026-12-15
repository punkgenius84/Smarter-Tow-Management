"""Dispatch step 2 service: customers, contacts, jobs, job vehicles, job history.

Same rules as ``app.fleet``: every function takes a ``TenantContext``, checks an explicit
permission, pins every query to ``actor.company_id``, and gives one "not found" answer for
missing rows and other companies' rows. Functions flush but never commit.

Job history is the append-only ``job_events`` table (docs/DISPATCH.md §2). Every change to
a job writes exactly one event in the same transaction; corrections record old and new
values and never overwrite history. Status changes go through ``change_job_status``, which
applies the pure state machine in ``app.job_lifecycle`` (step 3). Assignments (step 4) and
pricing (step 5) will supply the facts its dispatch/quote/assignee guards need; until then
those guards fail closed.

Idempotency (DISPATCH.md §5): a job created with an ``idempotency_key`` stores the key, the
actor and a canonical request hash on its ``job_created`` event. Retrying the same request
returns the original job; reusing the key for a different request raises
``IdempotencyConflict`` (HTTP 409).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, effective_permissions, require_permission
from app.dispatch_validation import (
    InvalidValue,
    normalize_email,
    normalize_phone,
    normalize_vin,
    vin_check_digit_ok,
)
from app.errors import NotFound
from app.job_lifecycle import TransitionError, TransitionFacts, check_transition, profile_statuses
from app.job_models import (
    TERMINAL_STATUSES,
    TOWING_SERVICES,
    AssignmentEndReason,
    CompanyJobCounter,
    ContactKind,
    Customer,
    CustomerContact,
    CustomerType,
    Job,
    JobEvent,
    JobEventType,
    JobSource,
    JobStatus,
    JobVehicle,
    ServiceType,
    TowAuthority,
    Urgency,
    VehicleClass,
)
from app.models import AuditEvent
from app.tenant import TenantContext, scope_to_company

CUSTOMERS_VIEW = "customers.view"
CUSTOMERS_MANAGE = "customers.manage"
JOBS_VIEW = "jobs.view"
JOBS_VIEW_ALL = "jobs.view_all"
JOBS_CREATE = "jobs.create"
JOBS_EDIT = "jobs.edit"
JOBS_DISPATCH = "jobs.dispatch"
JOBS_UPDATE_STATUS = "jobs.update_status"

JOB_DETAIL_FIELDS = (
    "source",
    "service_type",
    "tow_authority",
    "urgency",
    "customer_id",
    "billing_customer_id",
    "pickup_address",
    "pickup_lat",
    "pickup_lng",
    "pickup_notes",
    "destination_address",
    "destination_lat",
    "destination_lng",
    "destination_notes",
    "requested_for",
)
# Job and vehicle fields that an accepted quote was priced on (job_pricing.pricing_basis).
PRICING_BASIS_FIELDS = frozenset(
    {"service_type", "tow_authority", "requested_for", "vehicle_class"}
)
QUOTE_CREATE = "pricing.quote.create"
VEHICLE_FIELDS = (
    "vehicle_class",
    "weight_lbs",
    "low_clearance",
    "vin",
    "model_year",
    "make",
    "model",
    "color",
    "plate",
    "plate_state",
    "drivable",
    "keys_present",
    "condition_notes",
)
# Statuses where a correction needs no reason: nobody has been sent yet.
_PRE_DISPATCH = frozenset({JobStatus.NEW.value, JobStatus.QUOTED.value})
_IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")
_COORD = Decimal("0.000001")


class JobError(ValueError):
    """Invalid dispatch request (not found in this company, bad value, closed job)."""


class JobNotFound(JobError, NotFound):
    """The row isn't in this company (or the actor can't see it): one answer for both."""


class JobConflict(JobError):
    """The job changed since the caller read it (stale ``version``): HTTP 409."""


class IdempotencyConflict(JobConflict):
    """An idempotency key was reused for a different request: HTTP 409."""


class StatusChangeRejected(JobError):
    """The state machine refused the change; ``code`` is stable for API clients (HTTP 422)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------ helpers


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


def _enum(value: Any, kind: type, field: str) -> str:
    try:
        return kind(value).value
    except ValueError as exc:
        allowed = ", ".join(v.value for v in kind)
        raise JobError(f"Invalid {field} {value!r}; expected one of: {allowed}.") from exc


def _text(value: Any, field: str, *, max_len: int, required: bool = False) -> str | None:
    if value is None:
        cleaned = ""
    elif isinstance(value, str):
        cleaned = value.strip()
    else:
        raise JobError(f"{field} must be text.")
    if not cleaned:
        if required:
            raise JobError(f"{field} is required.")
        return None
    if len(cleaned) > max_len:
        raise JobError(f"{field} is longer than {max_len} characters.")
    return cleaned


def _coordinate(value: Any, field: str, limit: int) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise JobError(f"{field} must be a number.")
    try:
        number = Decimal(str(value)).quantize(_COORD)
    except (InvalidOperation, ValueError) as exc:
        raise JobError(f"{field} must be a number.") from exc
    if not -limit <= number <= limit:
        raise JobError(f"{field} must be between -{limit} and {limit}.")
    return number


def _uuid(value: Any, field: str) -> UUID | None:
    if value is None:
        return None
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except ValueError as exc:
        raise JobError(f"{field} is not a valid ID.") from exc


def _bool(value: Any, field: str) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    raise JobError(f"{field} must be true, false or empty.")


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal | UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    return value


def _request_hash(operation: str, params: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        {"op": operation, "params": _jsonable(params)},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _checked_key(idempotency_key: Any) -> str:
    if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.match(idempotency_key):
        raise JobError("idempotency_key must be 8–80 letters, digits or . _ : -")
    return idempotency_key


def _replay_event(
    db: Session,
    actor: TenantContext,
    *,
    key: str,
    request_hash: str,
    event_type: JobEventType,
) -> JobEvent | None:
    """The original keyed event for a matching retry, None for a new key, else 409.

    Keys are per company (``uq_job_event_idempotency``), so one company's key can never
    match or reveal another company's event.
    """
    event = db.scalar(
        select(JobEvent).where(
            JobEvent.company_id == actor.company_id, JobEvent.idempotency_key == key
        )
    )
    if event is None:
        return None
    if (
        event.event_type != event_type.value
        or event.actor_user_id != actor.user_id
        or event.request_hash != request_hash
    ):
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return event


def _is_key_race(exc: IntegrityError, constraint: str) -> bool:
    return constraint in str(exc.orig)


def _event(
    db: Session,
    actor: TenantContext,
    job: Job,
    event_type: JobEventType,
    payload: Mapping[str, Any],
    **extra: Any,
) -> JobEvent:
    event = JobEvent(
        company_id=actor.company_id,
        job_id=job.id,
        event_type=event_type.value,
        actor_user_id=actor.user_id,
        payload=_jsonable(dict(payload)),
        **extra,
    )
    db.add(event)
    return event


def _diff(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        field: {"old": _jsonable(old.get(field)), "new": _jsonable(value)}
        for field, value in new.items()
        if old.get(field) != value
    }


# ------------------------------------------------------------------ customers


def _company_customer(db: Session, actor: TenantContext, customer_id: Any) -> Customer:
    cid = _uuid(customer_id, "customer_id")
    customer = db.scalar(
        scope_to_company(select(Customer).where(Customer.id == cid), Customer, actor)
    )
    if customer is None:
        raise JobNotFound("Customer not found in this company.")
    return customer


def _replay_customer(
    db: Session, actor: TenantContext, *, key: str, request_hash: str
) -> Customer | None:
    """The customer created under ``key`` for a matching retry, None for a new key, else 409."""
    customer = db.scalar(
        select(Customer).where(
            Customer.company_id == actor.company_id, Customer.idempotency_key == key
        )
    )
    if customer is None:
        return None
    if customer.request_hash != request_hash:
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return customer


def create_customer(
    db: Session,
    actor: TenantContext,
    *,
    customer_type: str,
    display_name: str,
    contacts: Iterable[Mapping[str, Any]] = (),
    idempotency_key: str | None = None,
) -> Customer:
    """Create a customer with its contacts.

    With an ``idempotency_key`` a retry of the same request (same user, same payload)
    returns the original customer instead of creating a duplicate, and reusing the key
    for a different request raises ``IdempotencyConflict``. Customer matching by name and
    phone stays a separate, client-side step; the key only makes one request safe to retry.
    """
    require_permission(db, actor, CUSTOMERS_MANAGE)
    type_value = _enum(customer_type, CustomerType, "customer type")
    name_value = _text(display_name, "display_name", max_len=200, required=True)
    contact_rows = [dict(contact) for contact in contacts]
    request_hash = None
    if idempotency_key is not None:
        key = _checked_key(idempotency_key)
        # The actor is part of the hash: another user reusing the key gets a 409.
        request_hash = _request_hash(
            "create_customer",
            {
                "actor_user_id": actor.user_id,
                "customer_type": type_value,
                "display_name": name_value,
                "contacts": contact_rows,
            },
        )
        existing = _replay_customer(db, actor, key=key, request_hash=request_hash)
        if existing is not None:
            return existing

    try:
        with db.begin_nested():
            customer = Customer(
                company_id=actor.company_id,
                customer_type=type_value,
                display_name=name_value,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            db.add(customer)
            db.flush()
            for contact in contact_rows:
                _add_contact(db, actor, customer, **contact)
            # Audit keeps IDs and counts, not personal contact details.
            _audit(
                db,
                actor,
                "customer.created",
                "customer",
                customer.id,
                customer_type=customer.customer_type,
                contact_count=len(contact_rows),
            )
            db.flush()
    except IntegrityError as exc:
        # A concurrent request with the same key committed first: replay it or 409.
        if idempotency_key is None or not _is_key_race(exc, "uq_customer_idempotency"):
            raise
        existing = _replay_customer(db, actor, key=idempotency_key, request_hash=request_hash)
        if existing is None:  # pragma: no cover - the conflicting row must exist
            raise
        return existing
    return customer


def _add_contact(
    db: Session,
    actor: TenantContext,
    customer: Customer,
    *,
    kind: str,
    value: str,
    label: str | None = None,
    sms_consent: bool = False,
) -> CustomerContact:
    kind_value = _enum(kind, ContactKind, "contact kind")
    if not isinstance(value, str):
        raise JobError("Contact value must be text.")
    try:
        normalized = (
            normalize_phone(value) if kind_value == ContactKind.PHONE else normalize_email(value)
        )
    except InvalidValue as exc:
        raise JobError(str(exc)) from exc
    if sms_consent and kind_value != ContactKind.PHONE:
        raise JobError("SMS consent only applies to phone numbers.")
    exists = db.scalar(
        select(CustomerContact.id).where(
            CustomerContact.company_id == actor.company_id,
            CustomerContact.customer_id == customer.id,
            CustomerContact.kind == kind_value,
            CustomerContact.value == normalized,
        )
    )
    if exists is not None:
        raise JobError("That contact is already on this customer.")
    contact = CustomerContact(
        company_id=actor.company_id,
        customer_id=customer.id,
        kind=kind_value,
        value=normalized,
        label=_text(label, "label", max_len=40),
        sms_consent=bool(sms_consent),
    )
    db.add(contact)
    db.flush()
    return contact


def add_customer_contact(
    db: Session,
    actor: TenantContext,
    *,
    customer_id: UUID,
    kind: str,
    value: str,
    label: str | None = None,
    sms_consent: bool = False,
) -> CustomerContact:
    require_permission(db, actor, CUSTOMERS_MANAGE)
    customer = _company_customer(db, actor, customer_id)
    contact = _add_contact(
        db, actor, customer, kind=kind, value=value, label=label, sms_consent=sms_consent
    )
    _audit(db, actor, "customer.contact_added", "customer", customer.id, kind=contact.kind)
    db.flush()
    return contact


def list_customers(
    db: Session, actor: TenantContext, *, search: str | None = None, limit: int = 50
) -> list[Customer]:
    require_permission(db, actor, CUSTOMERS_VIEW)
    statement = select(Customer)
    if search and search.strip():
        escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        statement = statement.where(Customer.display_name.ilike(f"%{escaped}%", escape="\\"))
    statement = statement.order_by(Customer.display_name, Customer.id).limit(
        max(1, min(limit, 200))
    )
    return list(db.scalars(scope_to_company(statement, Customer, actor)))


def list_customer_contacts(
    db: Session, actor: TenantContext, *, customer_id: UUID
) -> list[CustomerContact]:
    require_permission(db, actor, CUSTOMERS_VIEW)
    customer = _company_customer(db, actor, customer_id)
    statement = (
        select(CustomerContact)
        .where(CustomerContact.customer_id == customer.id)
        .order_by(CustomerContact.kind, CustomerContact.value)
    )
    return list(db.scalars(scope_to_company(statement, CustomerContact, actor)))


# ------------------------------------------------------------------ job values


def _job_values(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize the job detail fields present in ``raw``."""
    unknown = set(raw) - set(JOB_DETAIL_FIELDS)
    if unknown:
        raise JobError(f"Unknown job field(s): {', '.join(sorted(unknown))}.")
    out: dict[str, Any] = {}
    for field, value in raw.items():
        if field == "source":
            out[field] = _enum(value, JobSource, "source")
        elif field == "service_type":
            out[field] = _enum(value, ServiceType, "service type")
        elif field == "tow_authority":
            out[field] = None if value is None else _enum(value, TowAuthority, "tow authority")
        elif field == "urgency":
            out[field] = _enum(value, Urgency, "urgency")
        elif field in ("customer_id", "billing_customer_id"):
            out[field] = _uuid(value, field)
        elif field == "pickup_address":
            out[field] = _text(value, field, max_len=500, required=True)
        elif field == "destination_address":
            out[field] = _text(value, field, max_len=500)
        elif field.endswith("_notes"):
            out[field] = _text(value, field, max_len=2000)
        elif field.endswith("_lat"):
            out[field] = _coordinate(value, field, 90)
        elif field.endswith("_lng"):
            out[field] = _coordinate(value, field, 180)
        elif field == "requested_for":
            if value is not None and (not isinstance(value, datetime) or value.tzinfo is None):
                raise JobError("requested_for must be a timezone-aware date and time.")
            out[field] = value
    return out


def _check_job(values: Mapping[str, Any]) -> None:
    """Rules across fields, checked on the complete resulting job."""
    if values.get("service_type") in TOWING_SERVICES and values.get("tow_authority") is None:
        raise JobError(
            "Towing jobs need a tow authority (consent, private property, law enforcement "
            "or rotation)."
        )
    for prefix in ("pickup", "destination"):
        if (values.get(f"{prefix}_lat") is None) != (values.get(f"{prefix}_lng") is None):
            raise JobError(f"{prefix} latitude and longitude must be given together.")


def _validate_customers(db: Session, actor: TenantContext, values: Mapping[str, Any]) -> None:
    for field in ("customer_id", "billing_customer_id"):
        if values.get(field) is not None:
            _company_customer(db, actor, values[field])


def _vehicle_values(raw: Mapping[str, Any]) -> dict[str, Any]:
    allowed = set(VEHICLE_FIELDS) | {"allow_unverified_vin"}
    unknown = set(raw) - allowed
    if unknown:
        raise JobError(f"Unknown vehicle field(s): {', '.join(sorted(unknown))}.")
    out: dict[str, Any] = {}
    for field in VEHICLE_FIELDS:
        if field not in raw:
            continue
        value = raw[field]
        if field == "vin":
            if value is None or (isinstance(value, str) and not value.strip()):
                out["vin"], out["vin_check_digit_overridden"] = None, False
                continue
            if not isinstance(value, str):
                raise JobError("vin must be text.")
            try:
                vin = normalize_vin(value)
            except InvalidValue as exc:
                raise JobError(str(exc)) from exc
            verified = vin_check_digit_ok(vin)
            if not verified and not raw.get("allow_unverified_vin"):
                raise JobError(
                    "The VIN's check digit doesn't match. Re-check the VIN, or confirm it "
                    "as recorded (some non-North American VINs have no check digit)."
                )
            out["vin"], out["vin_check_digit_overridden"] = vin, not verified
        elif field == "model_year":
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or not 1900 <= value <= 2100
            ):
                raise JobError("model_year must be a year between 1900 and 2100.")
            out[field] = value
        elif field == "plate":
            plate = _text(value, field, max_len=12)
            out[field] = plate.replace(" ", "").upper() if plate else None
        elif field == "plate_state":
            state = _text(value, field, max_len=2)
            if state is not None and not re.fullmatch(r"[A-Za-z]{2}", state):
                raise JobError("plate_state must be a 2-letter state code.")
            out[field] = state.upper() if state else None
        elif field == "vehicle_class":
            out[field] = None if value is None else _enum(value, VehicleClass, "vehicle class")
        elif field == "weight_lbs":
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 200000
            ):
                raise JobError("weight_lbs must be a whole number of pounds (1–200000).")
            out[field] = value
        elif field in ("drivable", "keys_present", "low_clearance"):
            out[field] = _bool(value, field)
        elif field == "condition_notes":
            out[field] = _text(value, field, max_len=2000)
        else:
            out[field] = _text(value, field, max_len={"make": 40, "model": 60, "color": 30}[field])
    return out


def _vehicle_snapshot(vehicle: JobVehicle | None) -> dict[str, Any]:
    if vehicle is None:
        return {}
    fields = (*VEHICLE_FIELDS, "vin_check_digit_overridden")
    return {f: getattr(vehicle, f) for f in fields}


# ------------------------------------------------------------------ jobs: read


def _company_job(db: Session, actor: TenantContext, job_id: Any, *, lock: bool = False) -> Job:
    jid = _uuid(job_id, "job_id")
    statement = scope_to_company(select(Job).where(Job.id == jid), Job, actor)
    if lock:
        statement = statement.with_for_update()
    job = db.scalar(statement)
    if job is None:
        raise JobNotFound("Job not found in this company.")
    return job


def _field_job(db: Session, actor: TenantContext, job_id: Any, granted: frozenset | set) -> Job:
    """Lock a job for a field update (status, odometer, on-scene report).

    Dispatch staff reach any company job. Anyone else reaches only a job assigned to them
    (active or queued); any other job is "not found", exactly as the read paths say, so a
    driver can't learn another job's status or version from a rejected update.
    """
    from app.assignments import is_assignee

    job = _company_job(db, actor, job_id, lock=True)
    if JOBS_DISPATCH not in granted and not is_assignee(db, actor, job, active_only=False):
        raise JobNotFound("Job not found in this company.")
    return job


def _readable_job(db: Session, actor: TenantContext, job_id: Any) -> Job:
    """Dispatch staff (``jobs.view_all``) see any company job; drivers (``jobs.view``) see
    only jobs assigned to them (active or queued). Anything else is "not found"."""
    from app.assignments import can_view_job

    granted = effective_permissions(db, actor)
    if JOBS_VIEW_ALL not in granted and JOBS_VIEW not in granted:
        raise PermissionDenied(f"Missing permission {JOBS_VIEW}.")
    job = _company_job(db, actor, job_id)
    if not can_view_job(db, actor, job):
        raise JobNotFound("Job not found in this company.")
    return job


def get_job(db: Session, actor: TenantContext, *, job_id: UUID) -> Job:
    return _readable_job(db, actor, job_id)


def list_jobs(
    db: Session,
    actor: TenantContext,
    *,
    statuses: Iterable[str] | None = None,
    limit: int = 100,
) -> list[Job]:
    require_permission(db, actor, JOBS_VIEW_ALL)
    statement = select(Job)
    if statuses is not None:
        wanted = [_enum(s, JobStatus, "status") for s in statuses]
        statement = statement.where(Job.status.in_(wanted))
    # Newest call first by when it was received, so back-entered paper calls sit in order.
    statement = statement.order_by(Job.received_at.desc(), Job.number.desc()).limit(
        max(1, min(limit, 500))
    )
    return list(db.scalars(scope_to_company(statement, Job, actor)))


def get_job_vehicle(db: Session, actor: TenantContext, *, job_id: UUID) -> JobVehicle | None:
    job = _readable_job(db, actor, job_id)
    return db.scalar(
        scope_to_company(select(JobVehicle).where(JobVehicle.job_id == job.id), JobVehicle, actor)
    )


def job_history(db: Session, actor: TenantContext, *, job_id: UUID) -> list[JobEvent]:
    job = _readable_job(db, actor, job_id)
    statement = select(JobEvent).where(JobEvent.job_id == job.id).order_by(JobEvent.seq)
    return list(db.scalars(scope_to_company(statement, JobEvent, actor)))


# ------------------------------------------------------------------ jobs: create


def _replay(
    db: Session,
    actor: TenantContext,
    *,
    key: str,
    request_hash: str,
    event_type: JobEventType,
) -> Job | None:
    """Return the original job for a matching retry, None for a new key, else 409."""
    event = db.scalar(
        select(JobEvent).where(
            JobEvent.company_id == actor.company_id, JobEvent.idempotency_key == key
        )
    )
    if event is None:
        return None
    if (
        event.event_type != event_type.value
        or event.actor_user_id != actor.user_id
        or event.request_hash != request_hash
    ):
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return _company_job(db, actor, event.job_id)


def _next_job_number(db: Session, company_id: UUID) -> int:
    # The upsert takes the counter row's lock, so concurrent creates get distinct numbers.
    allocated = db.execute(
        pg_insert(CompanyJobCounter)
        .values(company_id=company_id, next_number=2)
        .on_conflict_do_update(
            index_elements=[CompanyJobCounter.company_id],
            set_={"next_number": CompanyJobCounter.next_number + 1},
        )
        .returning(CompanyJobCounter.next_number)
    ).scalar_one()
    return allocated - 1


# Paper back-entry bounds (issue #55; RELIABILITY.md §3). A paper call can be entered up
# to a week after it was received (covers a multi-day outage); a received time may be at
# most a couple of minutes ahead of the server clock (device clock skew).
BACK_ENTRY_MAX_AGE = timedelta(days=7)
BACK_ENTRY_MAX_SKEW = timedelta(minutes=2)
_PAPER_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 #._/:-]{0,39}$")


def _back_entry(
    db: Session, received_at: datetime | None, paper_ref: str | None
) -> tuple[datetime, str] | None:
    """Validate a paper call's received time and run-sheet reference (both or neither)."""
    if received_at is None and paper_ref is None:
        return None
    if received_at is None or paper_ref is None:
        raise JobError(
            "A paper call needs both received_at (when the call came in) and paper_ref "
            "(its run-sheet reference)."
        )
    if not isinstance(received_at, datetime) or received_at.tzinfo is None:
        raise JobError("received_at must be a timezone-aware date and time.")
    ref = " ".join(str(paper_ref).split())
    if not _PAPER_REF.match(ref):
        raise JobError(
            "paper_ref must be 1–40 letters, digits, spaces or # . _ / : - "
            "(e.g. '2026-12-01 A-07')."
        )
    now = db.scalar(select(func.now()))
    if received_at > now + BACK_ENTRY_MAX_SKEW:
        raise JobError("received_at can't be in the future.")
    if received_at < now - BACK_ENTRY_MAX_AGE:
        raise JobError("received_at is more than 7 days ago; paper calls must be entered sooner.")
    # Stored and hashed in UTC, so a retry that spells the same instant with another
    # offset is still the same request.
    return received_at.astimezone(UTC), ref


def _paper_conflict(db: Session, actor: TenantContext, ref: str) -> JobConflict:
    number = db.scalar(
        select(Job.number).where(Job.company_id == actor.company_id, Job.paper_ref == ref)
    )
    where = f" as job #{number}" if number is not None else ""
    return JobConflict(f"Paper call {ref} was already entered{where}. It can't be entered twice.")


def create_job(
    db: Session,
    actor: TenantContext,
    *,
    source: str,
    service_type: str,
    pickup_address: str,
    vehicle: Mapping[str, Any] | None = None,
    idempotency_key: str | None = None,
    reported_at: datetime | None = None,
    received_at: datetime | None = None,
    paper_ref: str | None = None,
    **details: Any,
) -> Job:
    """Create a ``new`` job (and optionally its vehicle) with a ``job_created`` event.

    ``details`` takes the other ``JOB_DETAIL_FIELDS`` (tow_authority, urgency, customer IDs,
    coordinates, notes, destination, requested_for).

    **Paper back-entry:** a call taken on the paper run sheet during an outage is entered
    with ``received_at`` (when the call came in) and ``paper_ref`` (its run-sheet
    reference, unique per company). ``created_at`` and the event's ``occurred_at`` stay the
    server's entry time; the ``job_created`` event's ``reported_at`` records the received
    time. Neither field can be edited afterwards.
    """
    require_permission(db, actor, JOBS_CREATE)
    values = _job_values(
        {
            "source": source,
            "service_type": service_type,
            "pickup_address": pickup_address,
            "urgency": details.pop("urgency", Urgency.STANDARD.value),
            **details,
        }
    )
    _check_job(values)
    vehicle_values = _vehicle_values(vehicle) if vehicle else None
    if reported_at is not None and reported_at.tzinfo is None:
        raise JobError("reported_at must be timezone-aware.")
    back_entry = _back_entry(db, received_at, paper_ref)
    if back_entry is not None:
        if reported_at is not None and reported_at != back_entry[0]:
            raise JobError("For a paper call, give received_at only (it is the reported time).")
        reported_at = back_entry[0]

    request_hash = None
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.match(idempotency_key):
            raise JobError("idempotency_key must be 8–80 letters, digits or . _ : -")
        hashed: dict[str, Any] = {"job": values, "vehicle": vehicle_values or {}}
        if back_entry is not None:
            hashed["back_entry"] = {"received_at": back_entry[0], "paper_ref": back_entry[1]}
        elif reported_at is not None:
            # A retry carrying a different reported time is a different request (409), not
            # a silent replay. Hashed in UTC so the same instant in another offset matches.
            hashed["reported_at"] = reported_at.astimezone(UTC)
        request_hash = _request_hash("create_job", hashed)
        existing = _replay(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.JOB_CREATED,
        )
        if existing is not None:
            return existing
    _validate_customers(db, actor, values)
    if back_entry is not None and db.scalar(
        select(Job.id).where(Job.company_id == actor.company_id, Job.paper_ref == back_entry[1])
    ):
        # The entry may be this very request, committed by a concurrent retry after our
        # first replay check: replay it rather than reporting a duplicate.
        if idempotency_key is not None:
            existing = _replay(
                db,
                actor,
                key=idempotency_key,
                request_hash=request_hash,
                event_type=JobEventType.JOB_CREATED,
            )
            if existing is not None:
                return existing
        raise _paper_conflict(db, actor, back_entry[1])

    created_payload: dict[str, Any] = {"number": None, "job": values}
    try:
        with db.begin_nested():
            job = Job(
                company_id=actor.company_id,
                number=_next_job_number(db, actor.company_id),
                status=JobStatus.NEW.value,
                created_by_user_id=actor.user_id,
                **values,
            )
            if back_entry is not None:
                job.received_at, job.paper_ref = back_entry
                created_payload["back_entry"] = {
                    "received_at": back_entry[0],
                    "paper_ref": back_entry[1],
                }
            db.add(job)
            db.flush()
            created_payload["number"] = job.number
            _event(
                db,
                actor,
                job,
                JobEventType.JOB_CREATED,
                created_payload,
                to_status=JobStatus.NEW.value,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                reported_at=reported_at,
            )
            if vehicle_values:
                db.add(JobVehicle(company_id=actor.company_id, job_id=job.id, **vehicle_values))
                _event(db, actor, job, JobEventType.VEHICLE_ADDED, {"vehicle": vehicle_values})
            db.flush()
    except IntegrityError as exc:
        if back_entry is not None and "uq_job_paper_ref" in str(exc.orig):
            # A concurrent request entered the same paper call. A retry of *this* request
            # (same key) replays; anything else is told which job already has it.
            if idempotency_key is not None:
                existing = _replay(
                    db,
                    actor,
                    key=idempotency_key,
                    request_hash=request_hash,
                    event_type=JobEventType.JOB_CREATED,
                )
                if existing is not None:
                    return existing
            raise _paper_conflict(db, actor, back_entry[1]) from exc
        # A concurrent request with the same key committed first: replay or 409.
        if idempotency_key is None or "uq_job_event_idempotency" not in str(exc.orig):
            raise
        existing = _replay(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.JOB_CREATED,
        )
        if existing is None:  # pragma: no cover - the conflicting row must exist
            raise
        return existing
    return job


# ------------------------------------------------------------------ jobs: corrections


def _editable_job(
    db: Session, actor: TenantContext, job_id: Any, expected_version: int, reason: str | None
) -> tuple[Job, str | None]:
    job = _company_job(db, actor, job_id, lock=True)
    if job.status in TERMINAL_STATUSES:
        raise JobError("This job is closed; corrections after closing need a supervisor event.")
    if job.version != expected_version:
        raise JobConflict(
            f"The job changed since you loaded it (version {job.version}, "
            f"you had {expected_version}). Reload and try again."
        )
    cleaned_reason = _text(reason, "reason", max_len=500)
    if job.status not in _PRE_DISPATCH and cleaned_reason is None:
        raise JobError("A reason is required to correct a job after it has been dispatched.")
    return job, cleaned_reason


def _bump(job: Job) -> None:
    job.version += 1
    job.updated_at = func.now()


def _repricing(
    db: Session, actor: TenantContext, job: Job, changed: Iterable[str], reprice: bool
) -> dict[str, Any] | None:
    """Server rule for price-affecting corrections after dispatch (ChatGPT review on #107).

    Before dispatch a change just makes the old quote stale, and the job can't be dispatched
    until it's re-quoted. After dispatch, a change to what a still-valid accepted quote was
    priced on is refused unless the caller deliberately re-prices (``reprice=True``, which
    also needs ``pricing.quote.create``). The correction event then names the quote it
    replaces; that quote stops counting, and the job can be re-quoted while it's still open
    (``job_pricing.repricing_open``) and can't be invoiced until it is. A job with no
    accepted quote (or one that already doesn't match) has nothing to re-price, so service
    corrections on it work as before.
    """
    touched = sorted(PRICING_BASIS_FIELDS.intersection(changed))
    if job.status in _PRE_DISPATCH or not touched:
        return None
    from app.job_pricing import basis_still_matches, current_quote

    quote = current_quote(db, job)
    if quote is None or not basis_still_matches(db, job, quote):
        return None
    if not reprice:
        raise JobError(
            "This changes what the accepted quote was priced on ("
            + ", ".join(f.replace("_", " ") for f in touched)
            + "). To change it after dispatch, confirm re-pricing: the accepted quote stops "
            "counting and the call needs a new accepted quote before it can be invoiced."
        )
    require_permission(db, actor, QUOTE_CREATE)
    return {"superseded_quote_id": quote.id, "fields": touched}


def update_job_details(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    expected_version: int,
    changes: Mapping[str, Any],
    reason: str | None = None,
    reprice: bool = False,
) -> Job:
    """Correct job details. Records old/new values; bumps ``version``; no-op writes nothing.

    After dispatch, changes to what an accepted quote was priced on need ``reprice=True``
    (see ``_repricing``).
    """
    require_permission(db, actor, JOBS_EDIT)
    new_values = _job_values(changes)
    job, cleaned_reason = _editable_job(db, actor, job_id, expected_version, reason)
    current = {f: getattr(job, f) for f in JOB_DETAIL_FIELDS}
    _check_job({**current, **new_values})
    diff = _diff(current, new_values)
    if not diff:
        return job
    if "service_type" in diff:
        where = job.held_from_status if job.status == JobStatus.ON_HOLD else job.status
        if where not in profile_statuses(new_values["service_type"]):
            raise JobError(
                f"A job that is {where} can't become a {new_values['service_type']} job; "
                "cancel it and create a new job instead."
            )
    _validate_customers(db, actor, {f: new_values[f] for f in diff if f in new_values})
    repricing = _repricing(db, actor, job, diff, reprice)
    for field in diff:
        setattr(job, field, new_values[field])
    _bump(job)
    payload: dict[str, Any] = {"changes": diff, "reason": cleaned_reason}
    if repricing:
        payload["repricing"] = repricing
    _event(db, actor, job, JobEventType.DETAILS_CORRECTED, payload)
    db.flush()
    db.refresh(job)
    return job


def set_job_vehicle(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    expected_version: int,
    vehicle: Mapping[str, Any],
    reason: str | None = None,
    reprice: bool = False,
) -> JobVehicle:
    """Add the job's vehicle, or correct it (old/new values recorded).

    After dispatch, a vehicle class change under an accepted quote needs ``reprice=True``.
    """
    require_permission(db, actor, JOBS_EDIT)
    new_values = _vehicle_values(vehicle)
    job, cleaned_reason = _editable_job(db, actor, job_id, expected_version, reason)
    existing = db.scalar(
        scope_to_company(
            select(JobVehicle).where(JobVehicle.job_id == job.id), JobVehicle, actor
        ).with_for_update()
    )
    if existing is None:
        added = [field for field, value in new_values.items() if value is not None]
        repricing = _repricing(db, actor, job, added, reprice)
        record = JobVehicle(company_id=actor.company_id, job_id=job.id, **new_values)
        db.add(record)
        _bump(job)
        payload: dict[str, Any] = {"vehicle": new_values, "reason": cleaned_reason}
        if repricing:
            payload["repricing"] = repricing
        _event(db, actor, job, JobEventType.VEHICLE_ADDED, payload)
        db.flush()
        return record
    diff = _diff(_vehicle_snapshot(existing), new_values)
    if not diff:
        return existing
    repricing = _repricing(db, actor, job, diff, reprice)
    for field in diff:
        setattr(existing, field, new_values[field])
    _bump(job)
    payload = {"changes": diff, "reason": cleaned_reason}
    if repricing:
        payload["repricing"] = repricing
    _event(db, actor, job, JobEventType.VEHICLE_CORRECTED, payload)
    db.flush()
    return existing


def add_job_note(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    note: str,
    idempotency_key: str | None = None,
) -> JobEvent:
    """Append a note to the job's history (doesn't change the job or its version).

    With an ``idempotency_key`` a retry of the same note returns the original
    ``note_added`` event instead of appending the note twice; reusing the key for a
    different note or job raises ``IdempotencyConflict``. History stays append-only.
    """
    require_permission(db, actor, JOBS_EDIT)
    text_value = _text(note, "note", max_len=2000, required=True)
    request_hash = None
    if idempotency_key is not None:
        key = _checked_key(idempotency_key)
        request_hash = _request_hash(
            "add_job_note", {"job_id": _uuid(job_id, "job_id"), "note": text_value}
        )
        existing = _replay_event(
            db, actor, key=key, request_hash=request_hash, event_type=JobEventType.NOTE_ADDED
        )
        if existing is not None:
            return existing
    job = _company_job(db, actor, job_id)
    try:
        with db.begin_nested():
            event = _event(
                db,
                actor,
                job,
                JobEventType.NOTE_ADDED,
                {"note": text_value},
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            db.flush()
    except IntegrityError as exc:
        if idempotency_key is None or not _is_key_race(exc, "uq_job_event_idempotency"):
            raise
        existing = _replay_event(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.NOTE_ADDED,
        )
        if existing is None:  # pragma: no cover - the conflicting row must exist
            raise
        return existing
    return event


# ------------------------------------------------------------------ status changes


def _transition_facts(db: Session, actor: TenantContext, job: Job) -> TransitionFacts:
    """Facts for the state machine's guards.

    Assignment facts (``assignment_ready``, ``actor_is_assignee``) come from step 4;
    ``has_priced_estimate`` from step 5a (a current accepted quote matching the job's
    pricing basis). Per-customer-account dispatch-without-quote settings (owner decision
    DD2) don't exist yet, so that stays False and its guard fails closed.
    """
    from dataclasses import replace

    from app.assignments import transition_facts
    from app.job_pricing import has_priced_estimate

    return replace(
        transition_facts(db, actor, job), has_priced_estimate=has_priced_estimate(db, job)
    )


_ENDS_ASSIGNMENT = {
    "complete": AssignmentEndReason.COMPLETED,
    "cancel": AssignmentEndReason.CANCELLED,
    "unable_to_service": AssignmentEndReason.UNABLE_TO_SERVICE,
    "return_to_queue": AssignmentEndReason.RETURNED,
    "decline": AssignmentEndReason.DECLINED,
}


def change_job_status(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    expected_version: int,
    to_status: str,
    reason: str | None = None,
    idempotency_key: str | None = None,
    reported_at: datetime | None = None,
) -> Job:
    """Apply one status change: state machine check, version bump, one ``status_changed`` event.

    Resume a held job by passing the status it was held from. Retrying with the same
    ``idempotency_key`` returns the job without applying anything twice; reusing the key for
    a different change raises ``IdempotencyConflict``.
    """
    granted = effective_permissions(db, actor)
    can_dispatch, can_update = JOBS_DISPATCH in granted, JOBS_UPDATE_STATUS in granted
    if not (can_dispatch or can_update):
        raise PermissionDenied(f"Missing permission {JOBS_UPDATE_STATUS}.")
    target = _enum(to_status, JobStatus, "status")
    cleaned_reason = _text(reason, "reason", max_len=500)
    if reported_at is not None and (
        not isinstance(reported_at, datetime) or reported_at.tzinfo is None
    ):
        raise JobError("reported_at must be timezone-aware.")
    jid = _uuid(job_id, "job_id")

    request_hash = None
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.match(idempotency_key):
            raise JobError("idempotency_key must be 8–80 letters, digits or . _ : -")
        request_hash = _request_hash(
            "change_job_status",
            {
                "job_id": jid,
                "expected_version": expected_version,
                "to_status": target,
                "reason": cleaned_reason,
                "reported_at": reported_at,
            },
        )
        existing = _replay(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.STATUS_CHANGED,
        )
        if existing is not None:
            return existing

    job = _field_job(db, actor, jid, granted)
    if idempotency_key is not None:
        # A concurrent retry may have committed while we waited for the row lock: replay it
        # rather than reporting a version conflict for our own change.
        existing = _replay(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.STATUS_CHANGED,
        )
        if existing is not None:
            return existing
    if job.version != expected_version:
        raise JobConflict(
            f"The job changed since you loaded it (version {job.version}, "
            f"you had {expected_version}). Reload and try again."
        )
    try:
        transition = check_transition(
            service_type=job.service_type,
            status=job.status,
            held_from_status=job.held_from_status,
            to_status=target,
            reason=cleaned_reason,
            can_dispatch=can_dispatch,
            can_update_status=can_update,
            facts=_transition_facts(db, actor, job),
        )
    except TransitionError as exc:
        raise StatusChangeRejected(exc.code, str(exc)) from exc

    try:
        with db.begin_nested():
            job.status = transition.to_status
            job.held_from_status = transition.held_from_status
            _bump(job)
            _event(
                db,
                actor,
                job,
                JobEventType.STATUS_CHANGED,
                {
                    "transition": transition.name,
                    "kind": transition.kind.value,
                    "reason": cleaned_reason,
                    "on_behalf_of_driver": transition.on_behalf_of_driver,
                },
                from_status=transition.from_status,
                to_status=transition.to_status,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                reported_at=reported_at,
            )
            db.flush()
            if transition.name in _ENDS_ASSIGNMENT:
                # Same transaction: end the assignment, then promote the driver's next job.
                from app.assignments import end_job_assignment

                end_job_assignment(db, actor, job, _ENDS_ASSIGNMENT[transition.name])
                db.flush()
    except IntegrityError as exc:
        # A concurrent retry with the same key committed first: replay or 409.
        if idempotency_key is None or "uq_job_event_idempotency" not in str(exc.orig):
            raise
        existing = _replay(
            db,
            actor,
            key=idempotency_key,
            request_hash=request_hash,
            event_type=JobEventType.STATUS_CHANGED,
        )
        if existing is None:  # pragma: no cover - the conflicting row must exist
            raise
        return existing
    db.refresh(job)
    return job

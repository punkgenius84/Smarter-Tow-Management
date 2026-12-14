"""Dispatch step 5b: final measurements and the issued invoice (DISPATCH.md §6).

- **Measurements.** Loaded miles for the final bill come from one of two sources, which
  are stored separately and never substituted for each other:
  - **odometer**: the truck's odometer at ``LOADED`` and at ``AT_DEST``
    (``record_odometer_reading``), by the job's active driver, or by dispatch staff with a
    reason (on behalf, or a late entry after completion);
  - **routing estimate**: loaded miles from a named routing source
    (``record_routing_estimate``), recorded by dispatch or billing staff.

  Rows are append-only, with one original per job and kind. Values are exact decimals
  (at most 3 places, never rounded).
- **Corrections** (owner decision, 2026-11-29). ``correct_odometer_reading`` never
  overwrites: it adds a row that supersedes the current reading, with a reason. It needs
  ``jobs.measurements.correct`` (supervisor or owner) and writes a job event plus an audit
  event. The invoice uses the latest reading and records the full history.
- **Invoice.** ``issue_invoice`` re-prices the job's current accepted quote using the
  quote's own stored context, rules and schedule versions (never the schedule published
  today). Only the loaded-miles measurement is replaced, by the source the issuer names
  explicitly. It stores one append-only ``invoice_issued`` snapshot per job with the
  measurement provenance and quote-vs-final deltas per line and in total. The snapshot,
  invoice link, ``invoice_issued`` event and job version bump are one transaction.

Fails closed (``PricingUnavailable`` / ``JobError``): the job isn't completed; there's no
current accepted quote, or its pricing basis no longer matches the job; the quote doesn't
replay exactly; the named source's measurements are missing or inconsistent; the result
is $0. Tax stays empty (D7) and ceilings stay ``not_evaluated`` (D4). There are no
adjustments, wait time, after-hours re-pricing, storage or payments.
"""

from __future__ import annotations

import copy
import dataclasses
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.assignments import is_assignee
from app.authz import PermissionDenied, effective_permissions, require_permission
from app.fleet_models import Driver
from app.job_models import (
    TOWING_SERVICES,
    AssignmentEndReason,
    AssignmentState,
    Job,
    JobAssignment,
    JobEvent,
    JobEventType,
    JobStatus,
    ServiceType,
)
from app.job_pricing import (
    _EXTRA_KEYS,
    CEILING_NOT_EVALUATED,
    PricingUnavailable,
    basis_still_matches,
    current_quote,
    verify_snapshot,
)
from app.jobs import (
    _IDEMPOTENCY_KEY,
    JOBS_DISPATCH,
    JOBS_UPDATE_STATUS,
    IdempotencyConflict,
    JobConflict,
    JobError,
    _audit,
    _bump,
    _company_job,
    _event,
    _field_job,
    _jsonable,
    _request_hash,
    _text,
    _uuid,
)
from app.models import CompanyMembership
from app.pricing.engine import ENGINE_VERSION, price
from app.pricing.model import Adjustment, Measurement, PricingError
from app.pricing.money import format_usd, minor_to_decimal, to_minor
from app.pricing.snapshot import (
    SCHEMA_VERSION,
    SnapshotMismatch,
    build_snapshot,
    canonical_json,
    decode_inputs,
    encode_adjustment,
    payload_sha256,
)
from app.pricing_models import (
    DRIVER_REPORTED_KINDS,
    DocumentType,
    JobMeasurement,
    JobPriceLink,
    MeasurementKind,
    PriceLinkRole,
    PricingSnapshot,
    ReportMethod,
)
from app.tenant import TenantContext

INVOICE_ISSUE = "pricing.invoice.issue"
PRICE_ADJUST = "pricing.quote.adjust"
MAX_DISCOUNT_PERCENT = Decimal("100")
MEASUREMENTS_CORRECT = "jobs.measurements.correct"
MILES_SOURCES = frozenset({"odometer", "routing_estimate"})
MAX_LOADED_MILES = Decimal("2000")
MAX_ODOMETER = Decimal("9999999.999")
_THOUSANDTH = Decimal("0.001")
_STAGES = {
    "loaded": MeasurementKind.ODOMETER_LOADED,
    "at_dest": MeasurementKind.ODOMETER_AT_DEST,
}
# Statuses in which each odometer reading can be recorded (plus ``completed``, staff only).
_STAGE_STATUSES = {
    MeasurementKind.ODOMETER_LOADED: frozenset(
        {JobStatus.LOADED, JobStatus.EN_ROUTE_TO_DEST, JobStatus.AT_DEST}
    ),
    MeasurementKind.ODOMETER_AT_DEST: frozenset({JobStatus.AT_DEST}),
}
_CLOSED_WITHOUT_SERVICE = frozenset({JobStatus.CANCELLED, JobStatus.UNABLE_TO_SERVICE})


# ------------------------------------------------------------------ helpers


def _exact(value: Any, field: str, *, maximum: Decimal) -> Decimal:
    """An exact, non-negative decimal with at most 3 places. Never rounds, never a float."""
    if isinstance(value, bool | float) or value is None:
        raise JobError(f"{field} must be a decimal string or Decimal (no floats).")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise JobError(f"{field} must be a number.") from exc
    if not number.is_finite() or number < 0 or number > maximum:
        raise JobError(f"{field} must be between 0 and {maximum}.")
    if number != number.quantize(_THOUSANDTH):
        raise JobError(f"{field} can have at most 3 decimal places (it is never rounded).")
    if number.as_tuple().exponent < -3:  # e.g. "7.3000": drop zeros, the value is unchanged
        number = number.quantize(_THOUSANDTH)
    return number


def _towing_job(job: Job) -> None:
    if ServiceType(job.service_type) not in TOWING_SERVICES:
        raise JobError(
            f"Loaded miles are recorded only for towing services (this job is {job.service_type})."
        )


def _all_measurements(db: Session, job: Job) -> list[JobMeasurement]:
    return list(
        db.scalars(
            select(JobMeasurement).where(
                JobMeasurement.company_id == job.company_id, JobMeasurement.job_id == job.id
            )
        )
    )


def _current(rows: list[JobMeasurement]) -> dict[str, JobMeasurement]:
    """The current row per kind: the one no correction supersedes."""
    superseded = {row.supersedes_id for row in rows if row.supersedes_id is not None}
    return {row.kind: row for row in rows if row.id not in superseded}


def _measurements(db: Session, job: Job) -> dict[str, JobMeasurement]:
    return _current(_all_measurements(db, job))


def _history(rows: list[JobMeasurement], current: JobMeasurement) -> list[JobMeasurement]:
    """The correction chain ending at ``current``, oldest (the original) first."""
    by_id = {row.id: row for row in rows}
    chain = [current]
    while chain[-1].supersedes_id is not None:
        chain.append(by_id[chain[-1].supersedes_id])
    return list(reversed(chain))


def current_invoice(db: Session, job: Job) -> PricingSnapshot | None:
    return db.scalar(
        select(PricingSnapshot).where(
            PricingSnapshot.company_id == job.company_id,
            PricingSnapshot.job_id == job.id,
            PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value,
        )
    )


def _not_invoiced(db: Session, job: Job) -> None:
    if current_invoice(db, job) is not None:
        raise JobConflict("This job is already invoiced; its measurements can't change.")


def _store_measurement(
    db: Session,
    actor: TenantContext,
    job: Job,
    *,
    kind: MeasurementKind,
    value: Decimal,
    provider: str | None = None,
    on_behalf_reason: str | None = None,
    reported_at: datetime | None = None,
    source: str | None = None,
    reported_by_user_id: UUID | None = None,
    report_method: str | None = None,
) -> JobMeasurement:
    existing = _measurements(db, job).get(kind.value)
    if existing is not None:
        if (
            existing.value == value
            and existing.provider == provider
            and existing.source == source
            and existing.reported_by_user_id == reported_by_user_id
            and existing.report_method == report_method
            and existing.recorded_by_user_id == actor.user_id
        ):
            return existing  # a retry of the same entry: nothing is recorded twice
        fix = (
            f"A supervisor or owner can correct it ({MEASUREMENTS_CORRECT})"
            if kind in (MeasurementKind.ODOMETER_LOADED, MeasurementKind.ODOMETER_AT_DEST)
            else "Corrections of this measurement aren't supported yet"
        )
        raise JobConflict(
            f"This job already has a {kind.value.replace('_', ' ')} recorded "
            f"({existing.value}). {fix}; it's never overwritten."
        )
    row = JobMeasurement(
        company_id=actor.company_id,
        job_id=job.id,
        kind=kind.value,
        value=value,
        provider=provider,
        on_behalf_reason=on_behalf_reason,
        recorded_by_user_id=actor.user_id,
        reported_at=reported_at,
        source=source,
        reported_by_user_id=reported_by_user_id,
        report_method=report_method,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        if "uq_measurement_original_per_kind" in str(exc.orig):
            raise JobConflict(f"Someone just recorded the {kind.value}; reload.") from exc
        raise
    _event(
        db,
        actor,
        job,
        JobEventType.MEASUREMENT_RECORDED,
        {
            "measurement_id": row.id,
            "kind": kind.value,
            "value": value,
            "provider": provider,
            "on_behalf_reason": on_behalf_reason,
            "source": source,
            "reported_by_user_id": reported_by_user_id,
            "report_method": report_method,
        },
    )
    db.flush()
    return row


# ------------------------------------------------------------------ recording


def list_job_measurements(db: Session, actor: TenantContext, *, job_id: UUID) -> list:
    """Every recorded measurement on a job, corrections included, oldest first.

    Visible to whoever can see the job (``jobs.get_job``: staff, or the job's driver).
    """
    from app.jobs import get_job

    job = get_job(db, actor, job_id=job_id)
    return list(
        db.scalars(
            select(JobMeasurement)
            .where(JobMeasurement.company_id == job.company_id, JobMeasurement.job_id == job.id)
            .order_by(JobMeasurement.recorded_at, JobMeasurement.id)
        )
    )


def record_odometer_reading(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    stage: str,
    reading: Any,
    reason: str | None = None,
    reported_at: datetime | None = None,
) -> JobMeasurement:
    """Record the truck's odometer at ``loaded`` or ``at_dest``.

    The job's active driver records it while the job is at (or past) that stage. Dispatch
    staff can record it on the driver's behalf, or after completion (a late entry), with a
    reason. Each stage has exactly one reading per job.
    """
    kind = _STAGES.get(stage)
    if kind is None:
        raise JobError("stage must be 'loaded' or 'at_dest'.")
    value = _exact(reading, "reading", maximum=MAX_ODOMETER)
    cleaned_reason = _text(reason, "reason", max_len=500)
    if reported_at is not None and (
        not isinstance(reported_at, datetime) or reported_at.tzinfo is None
    ):
        raise JobError("reported_at must be timezone-aware.")
    granted = effective_permissions(db, actor)
    if JOBS_DISPATCH not in granted and JOBS_UPDATE_STATUS not in granted:
        raise PermissionDenied(f"Missing permission {JOBS_UPDATE_STATUS}.")
    job = _field_job(db, actor, job_id, granted)
    _towing_job(job)
    _not_invoiced(db, job)
    status = JobStatus(job.status)
    completed = status is JobStatus.COMPLETED
    if not completed and status not in _STAGE_STATUSES[kind]:
        raise JobError(f"The {stage} odometer reading can't be recorded while the job is {status}.")
    driver = (
        not completed
        and JOBS_UPDATE_STATUS in granted
        and is_assignee(db, actor, job, active_only=True)
    )
    if not driver:
        if JOBS_DISPATCH not in granted:
            raise PermissionDenied(
                "Only the job's active driver, or dispatch staff with a reason, can record it."
            )
        if not cleaned_reason:
            raise JobError(
                "A reason is required to record a reading on the driver's behalf or after "
                "the job is completed."
            )
    readings = _measurements(db, job)
    loaded = value if kind is MeasurementKind.ODOMETER_LOADED else None
    at_dest = value if kind is MeasurementKind.ODOMETER_AT_DEST else None
    other = readings.get(
        (
            MeasurementKind.ODOMETER_AT_DEST
            if kind is MeasurementKind.ODOMETER_LOADED
            else MeasurementKind.ODOMETER_LOADED
        ).value
    )
    if other is not None:
        loaded = other.value if loaded is None else loaded
        at_dest = other.value if at_dest is None else at_dest
        _odometer_miles(loaded, at_dest)
    return _store_measurement(
        db,
        actor,
        job,
        kind=kind,
        value=value,
        on_behalf_reason=None if driver else cleaned_reason,
        reported_at=reported_at,
    )


def correct_odometer_reading(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    stage: str,
    corrects_id: UUID,
    reading: Any,
    reason: str,
) -> JobMeasurement:
    """Correct the current odometer reading for a stage (supervisor or owner).

    Never overwrites: adds a row that supersedes ``corrects_id``, which must be the stage's
    current reading (otherwise someone corrected it first: ``JobConflict``). Records the
    new value, the reason, who and when, as a ``measurement_corrected`` job event and an
    audit event. Not allowed once the job is invoiced, and not for routing estimates.
    """
    require_permission(db, actor, MEASUREMENTS_CORRECT)
    kind = _STAGES.get(stage)
    if kind is None:
        raise JobError("stage must be 'loaded' or 'at_dest'.")
    target = _uuid(corrects_id, "corrects_id")
    value = _exact(reading, "reading", maximum=MAX_ODOMETER)
    cleaned_reason = _text(reason, "reason", max_len=500, required=True)
    job = _company_job(db, actor, job_id, lock=True)
    _towing_job(job)
    _not_invoiced(db, job)
    if JobStatus(job.status) in _CLOSED_WITHOUT_SERVICE:
        raise JobError(f"The job is {job.status}; there's nothing to bill.")
    current = _measurements(db, job)
    existing = current.get(kind.value)
    if existing is None:
        raise JobError(f"There's no {stage} odometer reading to correct; record one instead.")
    if existing.id != target:
        raise JobConflict(
            "That reading has already been corrected (or isn't this stage's reading). "
            "Reload and correct the current one."
        )
    if existing.value == value:
        raise JobError("The corrected reading is the same as the current one.")
    other = current.get(
        (
            MeasurementKind.ODOMETER_AT_DEST
            if kind is MeasurementKind.ODOMETER_LOADED
            else MeasurementKind.ODOMETER_LOADED
        ).value
    )
    if other is not None:
        if kind is MeasurementKind.ODOMETER_LOADED:
            _odometer_miles(value, other.value)
        else:
            _odometer_miles(other.value, value)
    row = JobMeasurement(
        company_id=actor.company_id,
        job_id=job.id,
        kind=kind.value,
        value=value,
        supersedes_id=existing.id,
        correction_reason=cleaned_reason,
        recorded_by_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        if "uq_measurement_superseded_once" in str(exc.orig):
            raise JobConflict("Someone just corrected this reading; reload.") from exc
        raise
    details = {
        "measurement_id": row.id,
        "kind": kind.value,
        "corrects_id": existing.id,
        "old_value": existing.value,
        "new_value": value,
        "reason": cleaned_reason,
    }
    _event(db, actor, job, JobEventType.MEASUREMENT_CORRECTED, details)
    _audit(
        db,
        actor,
        "jobs.measurement_corrected",
        "job_measurement",
        row.id,
        **_jsonable({**details, "job_id": job.id}),
    )
    db.flush()
    return row


def record_routing_estimate(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    loaded_miles: Any,
    provider: str,
) -> JobMeasurement:
    """Record loaded miles from a named routing source (dispatch or billing staff).

    A routing estimate is a different fact from odometer readings, kept separately. An
    invoice uses it only when the issuer names ``routing_estimate`` as the source.
    """
    granted = effective_permissions(db, actor)
    if JOBS_DISPATCH not in granted and INVOICE_ISSUE not in granted:
        raise PermissionDenied(f"Missing permission {JOBS_DISPATCH} or {INVOICE_ISSUE}.")
    value = _exact(loaded_miles, "loaded_miles", maximum=MAX_LOADED_MILES)
    source = _text(provider, "provider", max_len=80, required=True)
    job = _company_job(db, actor, job_id, lock=True)
    _towing_job(job)
    _not_invoiced(db, job)
    if JobStatus(job.status) in _CLOSED_WITHOUT_SERVICE:
        raise JobError(f"The job is {job.status}; there's nothing to bill.")
    return _store_measurement(
        db, actor, job, kind=MeasurementKind.ROUTING_ESTIMATE, value=value, provider=source
    )


# ------------------------------------------------------------------ on-scene measurements


DEADHEAD_SOURCES = frozenset({"dispatcher_entered", "routing_estimate"})
RELAY_METHODS = frozenset({ReportMethod.PHONE, ReportMethod.RADIO, ReportMethod.IN_PERSON})
_DRIVER_STATUSES = frozenset(
    {JobStatus.ON_SCENE, JobStatus.LOADED, JobStatus.EN_ROUTE_TO_DEST, JobStatus.AT_DEST}
)
_DISPATCH_STATUSES = _DRIVER_STATUSES | {JobStatus.COMPLETED}


def _job_driver_user_id(db: Session, job: Job) -> UUID | None:
    """The user of the job's driver: the active assignment, else the one that completed it."""
    return db.scalar(
        select(CompanyMembership.user_id)
        .join(Driver, Driver.membership_id == CompanyMembership.id)
        .join(JobAssignment, JobAssignment.driver_id == Driver.id)
        .where(
            JobAssignment.company_id == job.company_id,
            JobAssignment.job_id == job.id,
            (JobAssignment.state == AssignmentState.ACTIVE.value)
            | (JobAssignment.end_reason == AssignmentEndReason.COMPLETED.value),
        )
        .order_by(JobAssignment.activated_at.desc().nulls_last())
        .limit(1)
    )


def record_deadhead_miles(
    db: Session, actor: TenantContext, *, job_id: UUID, miles: Any, source: str
) -> JobMeasurement:
    """Dispatch records the actual deadhead: drop-off back toward the yard (owner decision).

    Kept apart from loaded miles and roadside distance. ``source`` is ``dispatcher_entered``
    or ``routing_estimate``. Recorded once the vehicle is at its destination.
    """
    require_permission(db, actor, JOBS_DISPATCH)
    if source not in DEADHEAD_SOURCES:
        raise JobError(f"source must be one of: {', '.join(sorted(DEADHEAD_SOURCES))}.")
    value = _exact(miles, "miles", maximum=MAX_LOADED_MILES)
    job = _company_job(db, actor, job_id, lock=True)
    _towing_job(job)
    _not_invoiced(db, job)
    if JobStatus(job.status) not in (JobStatus.AT_DEST, JobStatus.COMPLETED):
        raise JobError(
            f"Deadhead is recorded after drop-off (at destination or completed); "
            f"the job is {job.status}."
        )
    return _store_measurement(
        db, actor, job, kind=MeasurementKind.DEADHEAD_MILES, value=value, source=source
    )


def record_driver_report(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    kind: str,
    value: Any,
    report_method: str,
    reported_by_user_id: UUID | None = None,
    reported_at: datetime | None = None,
) -> JobMeasurement:
    """Record what the job's driver reports from the scene: winch feet, or skates/dollies.

    - The job's **active driver** enters it in the driver app: ``report_method="driver_app"``.
    - **Dispatch** (``jobs.dispatch``) enters what the driver told them when the app isn't
      used: ``report_method`` is ``phone`` / ``radio`` / ``in_person``, and
      ``reported_by_user_id`` must be the job's driver (left out, it defaults to that driver).
      The dispatcher stays the recorder,
      so the entry is never attributed to the driver.

    ``skates_dollies`` is 0 (not used) or 1 (used). ``winch_feet`` 0 means no winching. Both
    are required on an invoice whose rates use them.
    """
    try:
        measurement = MeasurementKind(kind)
    except ValueError:
        measurement = None
    if measurement not in DRIVER_REPORTED_KINDS:
        raise JobError("kind must be 'winch_feet' or 'skates_dollies'.")
    try:
        method = ReportMethod(report_method)
    except ValueError as exc:
        raise JobError(
            f"report_method must be one of: {', '.join(m.value for m in ReportMethod)}."
        ) from exc
    maximum = Decimal("1") if measurement is MeasurementKind.SKATES_DOLLIES else Decimal("5000")
    number = _exact(value, kind, maximum=maximum)
    if measurement is MeasurementKind.SKATES_DOLLIES and number not in (0, 1):
        raise JobError("skates_dollies must be 0 (not used) or 1 (used).")
    if reported_at is not None and (
        not isinstance(reported_at, datetime) or reported_at.tzinfo is None
    ):
        raise JobError("reported_at must be timezone-aware.")
    granted = effective_permissions(db, actor)
    job = _field_job(db, actor, job_id, granted)
    _towing_job(job)
    _not_invoiced(db, job)
    status = JobStatus(job.status)
    driver_user = _job_driver_user_id(db, job)
    if method is ReportMethod.DRIVER_APP:
        if not (JOBS_UPDATE_STATUS in granted and is_assignee(db, actor, job, active_only=True)):
            raise PermissionDenied("Only the job's active driver reports through the driver app.")
        if reported_by_user_id not in (None, actor.user_id):
            raise JobError("In the driver app the driver reports for themselves.")
        if status not in _DRIVER_STATUSES:
            raise JobError(f"The driver reports this on scene; the job is {status}.")
        reporter = actor.user_id
    else:
        if JOBS_DISPATCH not in granted:
            raise PermissionDenied(f"Missing permission {JOBS_DISPATCH}.")
        reporter = _uuid(reported_by_user_id, "reported_by_user_id")
        if driver_user is None:
            raise JobError("This job has no driver to report for.")
        if reporter is None:
            # The web app leaves it out: the only valid reporter is the job's driver anyway.
            reporter = driver_user
        if reporter != driver_user:
            raise JobError("reported_by_user_id must be this job's driver.")
        if status not in _DISPATCH_STATUSES:
            raise JobError(f"This is recorded from the scene onward; the job is {status}.")
    return _store_measurement(
        db,
        actor,
        job,
        kind=measurement,
        value=number,
        reported_by_user_id=reporter,
        report_method=method.value,
        reported_at=reported_at,
    )


# ------------------------------------------------------------------ final miles


def _odometer_miles(loaded: Decimal, at_dest: Decimal) -> Decimal:
    miles = at_dest - loaded
    if miles < 0:
        raise JobError(
            f"The at-destination odometer ({at_dest}) is lower than the loaded reading "
            f"({loaded}); loaded miles can't be negative."
        )
    if miles > MAX_LOADED_MILES:
        raise JobError(f"Odometer readings give {miles} loaded miles, over {MAX_LOADED_MILES}.")
    return miles


def _row(row: JobMeasurement) -> dict[str, Any]:
    return {
        "measurement_id": str(row.id),
        "value": str(row.value),
        "recorded_by_user_id": str(row.recorded_by_user_id) if row.recorded_by_user_id else None,
        "recorded_at": row.recorded_at.isoformat(),
        "reported_at": row.reported_at.isoformat() if row.reported_at else None,
        "on_behalf_reason": row.on_behalf_reason,
        "supersedes_id": str(row.supersedes_id) if row.supersedes_id else None,
        "correction_reason": row.correction_reason,
    }


def _reading(rows: list[JobMeasurement], current: JobMeasurement) -> dict[str, Any]:
    """The current reading, plus every earlier value it corrected (oldest first)."""
    return {**_row(current), "history": [_row(r) for r in _history(rows, current)[:-1]]}


def _final_loaded_miles(
    db: Session, job: Job, miles_source: str
) -> tuple[Measurement, dict[str, Any]]:
    """Loaded miles from exactly the named source, plus its provenance for the snapshot."""
    every = _all_measurements(db, job)
    rows = _current(every)
    if miles_source == "odometer":
        loaded = rows.get(MeasurementKind.ODOMETER_LOADED.value)
        at_dest = rows.get(MeasurementKind.ODOMETER_AT_DEST.value)
        missing = [name for name, row in (("loaded", loaded), ("at_dest", at_dest)) if row is None]
        if missing:
            raise PricingUnavailable(
                f"Odometer reading missing ({', '.join(missing)}). Record it, or invoice from "
                "a routing estimate explicitly; one source is never substituted for the other."
            )
        miles = _odometer_miles(loaded.value, at_dest.value)
        provenance = {
            "value": str(miles),
            "source": "odometer",
            "odometer": {
                "loaded": _reading(every, loaded),
                "at_dest": _reading(every, at_dest),
            },
        }
        return Measurement(miles, "odometer"), provenance
    estimate = rows.get(MeasurementKind.ROUTING_ESTIMATE.value)
    if estimate is None:
        raise PricingUnavailable(
            "No routing estimate is recorded. Record one, or invoice from the odometer "
            "readings explicitly; one source is never substituted for the other."
        )
    provenance = {
        "value": str(estimate.value),
        "source": "routing_estimate",
        "routing_estimate": {**_reading(every, estimate), "provider": estimate.provider},
    }
    return Measurement(estimate.value, "routing_estimate"), provenance


# ------------------------------------------------------------------ deltas


def _measurement_map(context: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {name: m for name, m in context["measurements"]}


def _same_line(q: dict[str, Any], f: dict[str, Any]) -> bool:
    """Same amount, quantities and rate, compared as numbers ("7.30" equals "7.3")."""
    if q["amount_minor"] != f["amount_minor"]:
        return False
    for name in ("raw_qty", "billable_qty", "rate"):
        a, b = q[name], f[name]
        if (a is None) != (b is None) or (a is not None and Decimal(a) != Decimal(b)):
            return False
    return True


def quote_deltas(quote_payload: dict[str, Any], final_payload: dict[str, Any]) -> dict[str, Any]:
    """Quote-vs-final differences per measurement, per line and in total (minor units)."""
    quoted_m = _measurement_map(quote_payload["context"])
    final_m = _measurement_map(final_payload["context"])
    measurements = {}
    for name in sorted(set(quoted_m) | set(final_m)):
        q, f = quoted_m.get(name), final_m.get(name)
        delta = (
            str(Decimal(f["value"]) - Decimal(q["value"]))
            if q is not None and f is not None
            else None
        )
        measurements[name] = {"quoted": q, "final": f, "delta": delta}

    def key(line: dict[str, Any]) -> tuple[str, str]:
        return line["code"], line["rule_id"]

    quoted_lines = {key(line): line for line in quote_payload["lines"]}
    final_lines = {key(line): line for line in final_payload["lines"]}
    order = [key(line) for line in quote_payload["lines"]] + [
        key(line) for line in final_payload["lines"] if key(line) not in quoted_lines
    ]
    lines = []
    for code, rule_id in order:
        q, f = quoted_lines.get((code, rule_id)), final_lines.get((code, rule_id))
        quoted_amount = q["amount_minor"] if q else 0
        final_amount = f["amount_minor"] if f else 0
        if q is None:
            status = "added"
        elif f is None:
            status = "removed"
        elif _same_line(q, f):
            status = "unchanged"
        else:
            status = "changed"
        lines.append(
            {
                "code": code,
                "rule_id": rule_id,
                "status": status,
                "quoted_amount_minor": quoted_amount,
                "final_amount_minor": final_amount,
                "delta_minor": final_amount - quoted_amount,
                "quoted_raw_qty": q["raw_qty"] if q else None,
                "final_raw_qty": f["raw_qty"] if f else None,
                "quoted_billable_qty": q["billable_qty"] if q else None,
                "final_billable_qty": f["billable_qty"] if f else None,
            }
        )
    quoted_total = quote_payload["totals"]["total_minor"]
    final_total = final_payload["totals"]["total_minor"]
    return {
        "measurements": measurements,
        "lines": lines,
        "totals": {
            "quoted_total_minor": quoted_total,
            "final_total_minor": final_total,
            "delta_minor": final_total - quoted_total,
        },
    }


# ------------------------------------------------------------------ issuing


def _core(payload: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k not in _EXTRA_KEYS}


def discount_adjustment(subtotal_minor: int, percent: Decimal, reason: str) -> Adjustment:
    """A percentage discount on the subtotal, rounded once to cents, half-up."""
    amount = to_minor(minor_to_decimal(subtotal_minor) * percent / Decimal(100))
    return Adjustment(
        code="discount", amount_minor=-amount, reason_code="percentage_discount", note=reason
    )


ADDON_KINDS = (
    MeasurementKind.DEADHEAD_MILES,
    MeasurementKind.WINCH_FEET,
    MeasurementKind.SKATES_DOLLIES,
)


def addon_requirements(quote_payload: dict[str, Any], service_type: str) -> list[str]:
    """The add-on measurements the quote's own rules use for this service (sorted).

    A rule uses a measurement as its quantity or as an add-on gate. Each such measurement
    must be recorded (explicit 0 included) before the invoice can be issued.
    """
    needed = set()
    for schedule in quote_payload["schedules"]:
        for rule in schedule["rules"]:
            services = rule["applies_when"].get("service_types") or []
            if services and service_type not in services:
                continue
            needed.add(rule.get("quantity_key"))
            needed.update(rule["applies_when"].get("measurements") or [])
    return sorted(kind.value for kind in ADDON_KINDS if kind.value in needed)


def _addon_source(row: JobMeasurement) -> str:
    return row.source if row.kind == MeasurementKind.DEADHEAD_MILES.value else "driver_reported"


def _final_addons(
    db: Session, job: Job, quote: PricingSnapshot
) -> tuple[dict[str, Measurement], dict[str, Any]]:
    """Recorded add-on measurements the quote's rules need; fails closed when one is missing."""
    required = addon_requirements(quote.payload, job.service_type)
    every = _all_measurements(db, job)
    rows = _current(every)
    missing = [name for name in required if name not in rows]
    if missing:
        raise PricingUnavailable(
            f"Record the actual {', '.join(missing)} before invoicing (enter 0 when not used). "
            "Quoted estimates are never billed as actual usage."
        )
    values, provenance = {}, {}
    for name in required:
        row = rows[name]
        values[name] = Measurement(row.value, _addon_source(row))
        provenance[name] = {
            **_reading(every, row),
            "source": _addon_source(row),
            "reported_by_user_id": (
                str(row.reported_by_user_id) if row.reported_by_user_id else None
            ),
            "report_method": row.report_method,
        }
    return values, provenance


def _final_payload(
    quote: PricingSnapshot,
    replacements: dict[str, Measurement],
    final_measurements: dict[str, Any],
    discount: tuple[Decimal, str, TenantContext, TenantContext] | None = None,
) -> tuple[dict[str, Any], int]:
    core = copy.deepcopy(_core(quote.payload))
    context, schedules, adjustments = decode_inputs(core)
    if replacements:
        measurements = dict(context.measurements)
        measurements.update(replacements)
        context = dataclasses.replace(context, measurements=tuple(measurements.items()))
    try:
        result = price(context, schedules, adjustments)
        discount_record = None
        if discount is not None:
            percent, reason, actor, approver = discount
            adjustment = discount_adjustment(result.subtotal_minor, percent, reason)
            adjustments = [*adjustments, adjustment]
            result = price(context, schedules, adjustments)
            discount_record = {
                "percent": str(percent),
                "subtotal_minor": result.subtotal_minor,
                "amount_minor": -adjustment.amount_minor,
                "total_minor": result.total_minor,
                "reason": reason,
                "requested_by_user_id": str(actor.user_id),
                "approved_by_user_id": str(approver.user_id),
            }
    except PricingError as exc:
        raise PricingUnavailable(f"The final bill can't be priced: {exc}") from exc
    if not result.lines or result.total_minor <= 0:
        raise PricingUnavailable(
            f"The final calculation has no charge (total {format_usd(result.total_minor)}). "
            "A $0 invoice is never issued."
        )
    built = build_snapshot(context, schedules, adjustments, result)["payload"]
    carried = sorted(name for name, _ in context.measurements if name not in replacements)
    payload = {
        **built,
        "ceiling_evaluation": CEILING_NOT_EVALUATED,
        "taxes": [],
        "pricing_basis": quote.payload["pricing_basis"],
        "final_measurements": final_measurements,
        # Billed at their quoted values: only measurements no rule needs a final value for
        # (e.g. a roadside call's distance from the shop).
        "measurements_from_quote": carried,
        "discount": discount_record,
        "quote_deltas": quote_deltas(quote.payload, built),
        "source_quote": {"snapshot_id": str(quote.id), "payload_sha256": quote.payload_sha256},
    }
    return payload, result.total_minor


def _discount_terms(
    db: Session, actor: TenantContext, percent: Any, reason: str | None
) -> tuple[Decimal | None, str | None]:
    if percent is None:
        if reason is not None:
            raise JobError("A discount reason was given without a discount_percent.")
        return None, None
    require_permission(db, actor, PRICE_ADJUST)
    if isinstance(percent, bool | float):
        raise JobError("discount_percent must be a decimal string or Decimal (no floats).")
    try:
        value = Decimal(str(percent))
    except (InvalidOperation, ValueError) as exc:
        raise JobError("discount_percent must be a number.") from exc
    if not value.is_finite() or value <= 0 or value >= MAX_DISCOUNT_PERCENT:
        raise JobError("discount_percent must be more than 0 and less than 100.")
    if value != value.quantize(Decimal("0.01")):
        raise JobError("discount_percent can have at most 2 decimal places.")
    cleaned = _text(reason, "discount_reason", max_len=500, required=True)
    return value, cleaned


def _replay_issue(
    db: Session, actor: TenantContext, *, key: str, request_hash: str
) -> PricingSnapshot | None:
    event = db.scalar(
        select(JobEvent).where(
            JobEvent.company_id == actor.company_id, JobEvent.idempotency_key == key
        )
    )
    if event is None:
        return None
    if (
        event.event_type != JobEventType.INVOICE_ISSUED.value
        or event.actor_user_id != actor.user_id
        or event.request_hash != request_hash
    ):
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return db.scalar(
        select(PricingSnapshot).where(
            PricingSnapshot.company_id == actor.company_id,
            PricingSnapshot.id == UUID(event.payload["snapshot_id"]),
        )
    )


def issue_invoice(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    expected_version: int,
    miles_source: str | None = None,
    idempotency_key: str | None = None,
    discount_percent: Any = None,
    discount_reason: str | None = None,
    discount_approval: Any = None,
) -> PricingSnapshot:
    """Issue the final invoice for a completed job from its accepted quote.

    For a tow, ``miles_source`` must be named explicitly: ``odometer`` (the ``LOADED`` and
    ``AT_DEST`` readings) or ``routing_estimate``. A roadside job has no loaded miles, so
    no source is given and it's billed on its quoted measurements (distance from the shop).

    An optional percentage discount (``discount_percent`` with a ``discount_reason``) needs
    ``pricing.quote.adjust`` **and** a manager/owner PIN approval (``discount_approval``,
    verified in this call for this invoice only). It is recorded as a separate adjustment
    line (subtotal, percentage, amount, final total, requester, approver and reason) and
    audited. There's no amount threshold (D6 is open).

    Retrying with the same ``idempotency_key`` returns the original invoice; one job never
    gets two invoices.
    """
    require_permission(db, actor, INVOICE_ISSUE)
    if miles_source is not None and miles_source not in MILES_SOURCES:
        raise JobError(f"miles_source must be one of: {', '.join(sorted(MILES_SOURCES))}.")
    percent, reason = _discount_terms(db, actor, discount_percent, discount_reason)
    jid = _uuid(job_id, "job_id")
    request_hash = None
    if idempotency_key is not None:
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY_KEY.match(idempotency_key):
            raise JobError("idempotency_key must be 8–80 letters, digits or . _ : -")
        request_hash = _request_hash(
            "issue_invoice",
            {
                "job_id": jid,
                "expected_version": expected_version,
                "miles_source": miles_source,
                "discount_percent": str(percent) if percent is not None else None,
                "discount_reason": reason,
                "discount_approver": (
                    str(getattr(discount_approval, "approver_user_id", ""))
                    if percent is not None
                    else None
                ),
            },
        )
        existing = _replay_issue(db, actor, key=idempotency_key, request_hash=request_hash)
        if existing is not None:
            return existing

    job = _company_job(db, actor, jid, lock=True)
    if idempotency_key is not None:
        # A concurrent retry may have committed while we waited for the lock: replay it.
        existing = _replay_issue(db, actor, key=idempotency_key, request_hash=request_hash)
        if existing is not None:
            return existing
    if job.version != expected_version:
        raise JobConflict(
            f"The job changed since you loaded it (version {job.version}, "
            f"you had {expected_version}). Reload and try again."
        )
    if job.status != JobStatus.COMPLETED.value:
        raise JobError(f"Only completed jobs can be invoiced (this one is {job.status}).")
    already = current_invoice(db, job)
    if already is not None:
        raise JobConflict(f"This job is already invoiced (invoice {already.id}).")
    quote = current_quote(db, job)
    if quote is None:
        raise PricingUnavailable("This job has no accepted quote to invoice from.")
    if not basis_still_matches(db, job, quote):
        raise PricingUnavailable(
            "The accepted quote no longer matches the job (service, tow authority, vehicle "
            "class, requested time or company timezone changed). It can't be invoiced as is."
        )
    try:
        verify_snapshot(quote)
    except SnapshotMismatch as exc:
        raise PricingUnavailable(f"The accepted quote doesn't replay exactly: {exc}") from exc
    towing = ServiceType(job.service_type) in TOWING_SERVICES
    if towing and miles_source is None:
        raise JobError(
            f"miles_source must be one of: {', '.join(sorted(MILES_SOURCES))} for a tow."
        )
    if not towing and miles_source is not None:
        raise JobError(
            "A roadside job has no loaded miles; invoice it without a miles source "
            "(it's billed on its quoted distance from the shop)."
        )
    replacements, final_measurements = {}, {}
    if towing:
        miles, provenance = _final_loaded_miles(db, job, miles_source)
        replacements["loaded_miles"], final_measurements["loaded_miles"] = miles, provenance
        addons, addon_provenance = _final_addons(db, job, quote)
        replacements.update(addons)
        final_measurements.update(addon_provenance)
    approver = None
    if percent is not None:
        from app.price_approval import verify_approval

        approver = verify_approval(db, actor, discount_approval)
    payload, total_minor = _final_payload(
        quote,
        replacements,
        final_measurements,
        (percent, reason, actor, approver) if percent is not None else None,
    )

    invoice = PricingSnapshot(
        company_id=actor.company_id,
        job_id=job.id,
        schedule_version_id=quote.schedule_version_id,
        source_snapshot_id=quote.id,
        document_type=DocumentType.INVOICE_ISSUED.value,
        schema_version=SCHEMA_VERSION,
        engine_version=ENGINE_VERSION,
        payload=payload,
        payload_sha256=payload_sha256(payload),
        total_minor=total_minor,
        currency=quote.currency,
        created_by_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(invoice)
            db.flush()
    except IntegrityError as exc:
        if "uq_snapshot_one_invoice_per_job" in str(exc.orig):
            raise JobConflict("This job was just invoiced by someone else; reload.") from exc
        raise
    db.add(
        JobPriceLink(
            company_id=actor.company_id,
            job_id=job.id,
            snapshot_id=invoice.id,
            role=PriceLinkRole.INVOICE.value,
        )
    )
    deltas = payload["quote_deltas"]["totals"]
    _event(
        db,
        actor,
        job,
        JobEventType.INVOICE_ISSUED,
        {
            "snapshot_id": invoice.id,
            "quote_id": quote.id,
            "miles_source": miles_source,
            "loaded_miles": (
                replacements["loaded_miles"].value if "loaded_miles" in replacements else None
            ),
            "quoted_total_minor": deltas["quoted_total_minor"],
            "discount_minor": (payload["discount"] or {}).get("amount_minor", 0),
            "total_minor": total_minor,
            "delta_minor": deltas["delta_minor"],
        },
        idempotency_key=idempotency_key,
        request_hash=request_hash,
    )
    if payload["discount"] is not None:
        _audit(
            db,
            actor,
            "pricing.invoice_discount_applied",
            "pricing_snapshot",
            invoice.id,
            **_jsonable({**payload["discount"], "job_id": job.id}),
        )
    _bump(job)
    db.flush()
    return invoice


# ------------------------------------------------------------------ verification


def verify_invoice(db: Session, invoice: PricingSnapshot) -> None:
    """Check an issued invoice end to end; raises ``SnapshotMismatch`` on any difference.

    Its hash and exact replay; its source quote's hash and replay; same rules, schedules,
    adjustments and context as the quote except the loaded-miles measurement; that the
    measurement matches the recorded rows for its source; and that the stored deltas
    recompute exactly.
    """
    if invoice.document_type != DocumentType.INVOICE_ISSUED.value:
        raise SnapshotMismatch("Not an issued invoice.")
    verify_snapshot(invoice)
    quote = db.scalar(
        select(PricingSnapshot).where(
            PricingSnapshot.company_id == invoice.company_id,
            PricingSnapshot.job_id == invoice.job_id,
            PricingSnapshot.id == invoice.source_snapshot_id,
        )
    )
    if quote is None or quote.document_type != DocumentType.QUOTE_ACCEPTED.value:
        raise SnapshotMismatch("The invoice's source quote is missing.")
    verify_snapshot(quote)
    final, quoted = invoice.payload, quote.payload

    def same(a: Any, b: Any) -> bool:
        return canonical_json({"v": a}) == canonical_json({"v": b})

    for name in ("schedules", "currency", "pricing_basis"):
        if not same(final[name], quoted[name]):
            raise SnapshotMismatch(f"The invoice's {name} differ from its quote's.")
    expected_adjustments = list(quoted["adjustments"])
    discount = final.get("discount")
    if discount is not None:
        recomputed = discount_adjustment(
            final["totals"]["subtotal_minor"], Decimal(discount["percent"]), discount["reason"]
        )
        if (
            discount["subtotal_minor"] != final["totals"]["subtotal_minor"]
            or discount["amount_minor"] != -recomputed.amount_minor
            or discount["total_minor"] != final["totals"]["total_minor"]
        ):
            raise SnapshotMismatch("The invoice's discount doesn't recompute.")
        expected_adjustments.append(encode_adjustment(recomputed))
    if not same(final["adjustments"], expected_adjustments):
        raise SnapshotMismatch("The invoice's adjustments differ from its quote's and discount.")
    strip = lambda c: {k: v for k, v in c.items() if k != "measurements"}  # noqa: E731
    if not same(strip(final["context"]), strip(quoted["context"])):
        raise SnapshotMismatch("The invoice's pricing context differs from its quote's.")
    final_m, quoted_m = _measurement_map(final["context"]), _measurement_map(quoted["context"])
    finals = final["final_measurements"]
    if {k: v for k, v in final_m.items() if k not in finals} != {
        k: v for k, v in quoted_m.items() if k not in finals
    }:
        raise SnapshotMismatch("The invoice changed a quoted measurement it has no record for.")
    if not same(
        final["source_quote"],
        {"snapshot_id": str(quote.id), "payload_sha256": quote.payload_sha256},
    ):
        raise SnapshotMismatch("The invoice's source-quote reference is wrong.")
    if not same(final["quote_deltas"], quote_deltas(quoted, _core(final))):
        raise SnapshotMismatch("The invoice's quote-vs-final deltas don't recompute.")

    for name, entry in finals.items():
        if final_m.get(name) != {"value": entry["value"], "source": entry["source"]}:
            raise SnapshotMismatch(f"The invoice's {name} doesn't match its provenance.")
    if "loaded_miles" not in finals:  # roadside: billed as quoted
        if finals:
            raise SnapshotMismatch("A roadside invoice has no recorded measurements.")
        return
    provenance = finals["loaded_miles"]
    rows = {
        str(r.id): r
        for r in db.scalars(
            select(JobMeasurement).where(
                JobMeasurement.company_id == invoice.company_id,
                JobMeasurement.job_id == invoice.job_id,
            )
        )
    }

    def row_value(entry: dict[str, Any], kind: MeasurementKind) -> Decimal:
        row = rows.get(entry["measurement_id"])
        if row is None or row.kind != kind.value or str(row.value) != entry["value"]:
            raise SnapshotMismatch(f"The invoice's {kind.value} doesn't match the recorded row.")
        recorded = [_row(r) for r in _history(list(rows.values()), row)[:-1]]
        if not same(entry.get("history"), recorded):
            raise SnapshotMismatch(f"The invoice's {kind.value} correction history doesn't match.")
        return row.value

    if provenance["source"] == "odometer":
        loaded = row_value(provenance["odometer"]["loaded"], MeasurementKind.ODOMETER_LOADED)
        at_dest = row_value(provenance["odometer"]["at_dest"], MeasurementKind.ODOMETER_AT_DEST)
        if at_dest - loaded != Decimal(provenance["value"]):
            raise SnapshotMismatch("The invoice's odometer miles don't add up.")
    elif provenance["source"] == "routing_estimate":
        value = row_value(provenance["routing_estimate"], MeasurementKind.ROUTING_ESTIMATE)
        if value != Decimal(provenance["value"]):
            raise SnapshotMismatch("The invoice's routing-estimate miles don't match.")
    else:
        raise SnapshotMismatch("The invoice's miles source is unknown.")
    if sorted(n for n in finals if n != "loaded_miles") != addon_requirements(
        quoted, quoted["context"]["service_type"]
    ):
        raise SnapshotMismatch("The invoice's recorded add-ons don't match what its rates need.")
    for name in (n for n in finals if n != "loaded_miles"):
        entry = finals[name]
        row = rows.get(entry["measurement_id"])
        if row is None:
            raise SnapshotMismatch(f"The invoice's {name} doesn't match the recorded row.")
        recorded = {
            **_reading(list(rows.values()), row),
            "source": _addon_source(row),
            "reported_by_user_id": (
                str(row.reported_by_user_id) if row.reported_by_user_id else None
            ),
            "report_method": row.report_method,
        }
        if row.kind != name or not same(entry, recorded):
            raise SnapshotMismatch(f"The invoice's {name} doesn't match the recorded row.")


__all__ = [
    "INVOICE_ISSUE",
    "PRICE_ADJUST",
    "discount_adjustment",
    "MEASUREMENTS_CORRECT",
    "MILES_SOURCES",
    "addon_requirements",
    "correct_odometer_reading",
    "record_deadhead_miles",
    "record_driver_report",
    "current_invoice",
    "issue_invoice",
    "list_job_measurements",
    "quote_deltas",
    "record_odometer_reading",
    "record_routing_estimate",
    "verify_invoice",
]

"""Dispatch step 5a: rate schedules, job estimates and accepted quotes (DISPATCH.md §6).

- **Schedules.** A company drafts a rate schedule version (rules in the pricing engine's
  format) for an explicit list of service types, then publishes it. Published versions
  are immutable (database trigger); new prices mean a new version. The schedule applied to
  a job is the latest published version, by effective date, that **names the job's
  service type**. There is no fallback: a lockout is never priced with a tow schedule.
- **Estimates.** ``price_job`` is a free preview (nothing stored). ``send_estimate`` stores
  an append-only, hashed ``estimate_sent`` snapshot of exactly what the customer saw.
- **Accepted quote.** ``accept_quote`` copies the accepted estimate into a
  ``quote_accepted`` snapshot, makes it the job's current quote (superseding any earlier
  one, which stays in history) and, for a ``new`` job, moves it to ``quoted`` through
  ``change_job_status`` in the same transaction.

Fails closed (owner direction, 2026-11-29): no applicable published schedule, a missing
measurement, a malformed schedule, or a result with no charge or a $0 total is a
``PricingUnavailable`` error, never a $0 quote. ``has_priced_estimate`` is true only for a
current accepted quote whose pricing basis (``pricing_basis``: service type, tow authority,
vehicle class, requested time, company timezone) still matches the job. Ceilings aren't
evaluated yet (D4) and no tax applies (D7); every snapshot records that explicitly.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.job_models import Job, JobEventType, JobStatus, JobVehicle, ServiceType
from app.jobs import (
    JobConflict,
    JobError,
    JobNotFound,
    _audit,
    _checked_key,
    _company_job,
    _event,
    _is_key_race,
    _replay_event,
    _request_hash,
    _text,
    _uuid,
    change_job_status,
)
from app.models import Company
from app.pricing.engine import ENGINE_VERSION, price
from app.pricing.model import Measurement, PriceResult, PricingContext, PricingError
from app.pricing.money import format_usd
from app.pricing.snapshot import (
    SCHEMA_VERSION,
    SnapshotMismatch,
    build_snapshot,
    canonical_json,
    decode_schedule_definition,
    payload_sha256,
    replay,
)
from app.pricing_models import (
    DocumentType,
    JobPriceLink,
    PriceLinkRole,
    PricingSnapshot,
    RateScheduleVersion,
    ScheduleStatus,
)
from app.tenant import TenantContext, scope_to_company

SCHEDULE_EDIT = "pricing.schedule.edit_draft"
SCHEDULE_PUBLISH = "pricing.schedule.publish"
SCHEDULE_VIEW = "pricing.schedule.view"
QUOTE_CREATE = "pricing.quote.create"
CURRENCY = "USD"
MILE_SOURCES = frozenset({"dispatcher_entered", "routing_estimate"})
# Step 5c: the measurements a quote can carry, kept distinct, with their allowed sources and
# upper bounds. Distances are exact decimal miles; winch footage exact feet; skates/dollies
# 0 or 1 (used or not). A schedule rule decides whether each one is required.
QUOTE_MEASUREMENTS: dict[str, tuple[frozenset[str], Decimal]] = {
    "loaded_miles": (MILE_SOURCES, Decimal("2000")),
    "deadhead_miles": (MILE_SOURCES, Decimal("2000")),
    "service_distance_miles": (MILE_SOURCES, Decimal("2000")),
    "winch_feet": (frozenset({"dispatcher_entered"}), Decimal("5000")),
    "skates_dollies": (frozenset({"dispatcher_entered"}), Decimal("1")),
}
# Recorded on every 5a snapshot so nobody mistakes "not checked" for "checked and fine".
CEILING_NOT_EVALUATED = {
    "status": "not_evaluated",
    "reason": "Regulatory rate ceilings are not configured yet (owner decision D4).",
}
_REQUOTABLE = frozenset({JobStatus.NEW.value, JobStatus.QUOTED.value})


def _now() -> datetime:
    """The service clock (a function so tests can move it)."""
    return datetime.now(UTC)


class PricingUnavailable(JobError):
    """The job can't be priced (no applicable schedule, missing data, or a $0 result)."""


# ------------------------------------------------------------------ schedules


def _engine_schedule(row: RateScheduleVersion):
    try:
        return decode_schedule_definition(
            row.definition,
            schedule_id=row.schedule_key,
            version_id=str(row.id),
            version=row.version,
            currency=row.currency,
        )
    except (PricingError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise PricingUnavailable(
            f"Rate schedule {row.schedule_key} v{row.version} is invalid: {exc}"
        )


def _definition_from_rules(
    rules: Iterable[Mapping[str, Any]], time_windows: Iterable[Mapping[str, Any]]
) -> dict[str, Any]:
    definition = {
        "rules": [dict(r) for r in rules],
        "time_windows": [dict(w) for w in time_windows],
    }
    if not definition["rules"]:
        raise JobError("A rate schedule needs at least one rule.")
    return definition


def create_schedule_draft(
    db: Session,
    actor: TenantContext,
    *,
    schedule_key: str,
    service_types: Iterable[str],
    effective_from: datetime,
    rules: Iterable[Mapping[str, Any]],
    time_windows: Iterable[Mapping[str, Any]] = (),
) -> RateScheduleVersion:
    """Draft the next version of a schedule. Rules use the pricing engine's encoding."""
    require_permission(db, actor, SCHEDULE_EDIT)
    key = _text(schedule_key, "schedule_key", max_len=80, required=True)
    try:
        services = sorted({ServiceType(s).value for s in service_types or ()})
    except ValueError as exc:
        raise JobError(f"Unknown service type in schedule: {exc}") from exc
    if not services:
        raise JobError("A rate schedule must name the service types it covers.")
    if not isinstance(effective_from, datetime) or effective_from.tzinfo is None:
        raise JobError("effective_from must be a timezone-aware date and time.")
    definition = _definition_from_rules(rules, time_windows)
    probe = RateScheduleVersion(
        schedule_key=key, version=1, currency=CURRENCY, definition=definition
    )
    _engine_schedule(probe)  # validates every rule now, not at pricing time
    version = (
        db.scalar(
            select(func.max(RateScheduleVersion.version)).where(
                RateScheduleVersion.company_id == actor.company_id,
                RateScheduleVersion.schedule_key == key,
            )
        )
        or 0
    ) + 1
    row = RateScheduleVersion(
        company_id=actor.company_id,
        schedule_key=key,
        version=version,
        currency=CURRENCY,
        service_types=services,
        effective_from=effective_from,
        status=ScheduleStatus.DRAFT.value,
        definition=definition,
        content_sha256=payload_sha256(
            {"services": services, "effective_from": effective_from.isoformat(), **definition}
        ),
        created_by_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        if "uq_schedule_version_number" in str(exc.orig):
            raise JobConflict("Someone else just drafted this schedule version; retry.") from exc
        raise
    _audit(
        db,
        actor,
        "pricing.schedule_drafted",
        "rate_schedule_version",
        row.id,
        schedule=key,
        version=version,
        content_sha256=row.content_sha256,
    )
    return row


def _item_changes(previous: RateScheduleVersion | None, row: RateScheduleVersion) -> list:
    """Per charge item: what changed from the previously published version (for the audit)."""
    old = {r["id"]: r for r in (previous.definition["rules"] if previous else [])}
    new = {r["id"]: r for r in row.definition["rules"]}
    fields = ("amount", "rate", "included_qty")
    changes = []
    for rule_id in sorted(set(old) | set(new)):
        before, after = old.get(rule_id), new.get(rule_id)
        if before == after:
            continue
        changes.append(
            {
                "rule_id": rule_id,
                "before": {f: before.get(f) for f in fields} if before else None,
                "after": {f: after.get(f) for f in fields} if after else None,
            }
        )
    return changes


def publish_schedule(
    db: Session, actor: TenantContext, *, version_id: UUID, approval: Any = None
) -> RateScheduleVersion:
    """Publish a draft so its prices go live: needs a manager/owner PIN approval.

    The approval (``PinApproval``) is verified in this same call and covers only this
    version. The audit event records the requester, the approver and each changed item's
    before/after values against the previously published version.
    """
    from app.price_approval import verify_approval

    require_permission(db, actor, SCHEDULE_PUBLISH)
    vid = _uuid(version_id, "version_id")
    row = db.scalar(
        scope_to_company(
            select(RateScheduleVersion).where(RateScheduleVersion.id == vid),
            RateScheduleVersion,
            actor,
        ).with_for_update()
    )
    if row is None:
        raise JobNotFound("Rate schedule version not found in this company.")
    if row.status == ScheduleStatus.PUBLISHED.value:
        raise JobConflict(f"{row.schedule_key} v{row.version} is already published.")
    _engine_schedule(row)
    approver = verify_approval(db, actor, approval)
    previous = db.scalar(
        select(RateScheduleVersion)
        .where(
            RateScheduleVersion.company_id == actor.company_id,
            RateScheduleVersion.schedule_key == row.schedule_key,
            RateScheduleVersion.status == ScheduleStatus.PUBLISHED.value,
        )
        .order_by(RateScheduleVersion.version.desc())
        .limit(1)
    )
    row.status = ScheduleStatus.PUBLISHED.value
    row.published_at = func.now()
    row.published_by_user_id = actor.user_id
    db.flush()
    db.refresh(row)
    _audit(
        db,
        actor,
        "pricing.schedule_published",
        "rate_schedule_version",
        row.id,
        schedule=row.schedule_key,
        version=row.version,
        content_sha256=row.content_sha256,
        requested_by_user_id=str(actor.user_id),
        approved_by_user_id=str(approver.user_id),
        previous_version=previous.version if previous else None,
        changes=_item_changes(previous, row),
    )
    db.flush()
    return row


_EDITABLE_ITEM_FIELDS = ("amount", "rate", "included_qty")


def revise_schedule_item(
    db: Session,
    actor: TenantContext,
    *,
    schedule_key: str,
    rule_id: str,
    effective_from: datetime,
    reason: str,
    amount: Any = None,
    rate: Any = None,
    included_qty: Any = None,
) -> RateScheduleVersion:
    """Draft the next version of a schedule with one charge item's numbers changed.

    Copies the latest **published** version and changes only the named rule's ``amount``
    (flat charges), ``rate`` (per-unit charges) and/or ``included_qty``. The change is
    validated, audited with its reason and the old and new values, and takes effect only
    when the draft is published (``publish_schedule``); published versions never change.
    """
    require_permission(db, actor, SCHEDULE_EDIT)
    key = _text(schedule_key, "schedule_key", max_len=80, required=True)
    cleaned_reason = _text(reason, "reason", max_len=500, required=True)
    changes = {
        name: value
        for name, value in (("amount", amount), ("rate", rate), ("included_qty", included_qty))
        if value is not None
    }
    if not changes:
        raise JobError(f"Give at least one of: {', '.join(_EDITABLE_ITEM_FIELDS)}.")
    for name, value in changes.items():
        if isinstance(value, bool | float):
            raise JobError(f"{name} must be a decimal string or Decimal (no floats).")
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise JobError(f"{name} must be a number.") from exc
        if not number.is_finite() or number < 0:
            raise JobError(f"{name} must be zero or more.")
        changes[name] = str(number)
    current = db.scalar(
        select(RateScheduleVersion)
        .where(
            RateScheduleVersion.company_id == actor.company_id,
            RateScheduleVersion.schedule_key == key,
            RateScheduleVersion.status == ScheduleStatus.PUBLISHED.value,
        )
        .order_by(RateScheduleVersion.version.desc())
        .limit(1)
    )
    if current is None:
        raise JobError(f"No published {key} schedule in this company to revise.")
    definition = copy.deepcopy(current.definition)
    matches = [r for r in definition["rules"] if r.get("id") == rule_id]
    if len(matches) != 1:
        raise JobError(f"{key} v{current.version} has no charge item {rule_id!r}.")
    rule = matches[0]
    if "amount" in changes and rule.get("computation") != "flat":
        raise JobError(f"{rule_id} isn't a flat charge; change its rate instead.")
    if ("rate" in changes or "included_qty" in changes) and rule.get("computation") not in (
        "per_unit",
        "per_unit_with_included",
    ):
        raise JobError(f"{rule_id} isn't a per-unit charge; change its amount instead.")
    before = {name: rule.get(name) for name in changes}
    unchanged = [
        n for n, v in changes.items() if before[n] is not None and Decimal(before[n]) == Decimal(v)
    ]
    if len(unchanged) == len(changes):
        raise JobError("Those are already the current values.")
    rule.update(changes)
    draft = create_schedule_draft(
        db,
        actor,
        schedule_key=key,
        service_types=current.service_types,
        effective_from=effective_from,
        rules=definition["rules"],
        time_windows=definition.get("time_windows", ()),
    )
    _audit(
        db,
        actor,
        "pricing.schedule_item_revised",
        "rate_schedule_version",
        draft.id,
        schedule=key,
        from_version=current.version,
        to_version=draft.version,
        rule_id=rule_id,
        before=before,
        after=changes,
        reason=cleaned_reason,
    )
    db.flush()
    return draft


def applicable_schedule(
    db: Session, company_id: UUID, service_type: str, at: datetime
) -> RateScheduleVersion | None:
    """Latest published version in effect at ``at`` that names this service type."""
    return db.scalar(
        select(RateScheduleVersion)
        .where(
            RateScheduleVersion.company_id == company_id,
            RateScheduleVersion.status == ScheduleStatus.PUBLISHED.value,
            RateScheduleVersion.effective_from <= at,
            RateScheduleVersion.service_types.contains([service_type]),
        )
        .order_by(
            RateScheduleVersion.effective_from.desc(),
            RateScheduleVersion.version.desc(),
            RateScheduleVersion.published_at.desc(),
        )
        .limit(1)
    )


# ------------------------------------------------------------------ pricing a job


def _quote_measurement(name: str, value: Any, source: str | None) -> Measurement:
    if name not in QUOTE_MEASUREMENTS:
        known = ", ".join(sorted(QUOTE_MEASUREMENTS))
        raise JobError(f"Unknown measurement {name!r}; expected one of: {known}.")
    sources, maximum = QUOTE_MEASUREMENTS[name]
    if isinstance(value, bool | float) or value is None:
        raise JobError(f"{name} must be a decimal string or Decimal (no floats).")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise JobError(f"{name} must be a number.") from exc
    if not number.is_finite() or number < 0 or number > maximum:
        raise JobError(f"{name} must be between 0 and {maximum}.")
    if name == "skates_dollies" and number not in (0, 1):
        raise JobError("skates_dollies must be 0 (not used) or 1 (used).")
    label = "loaded_miles_source" if name == "loaded_miles" else f"{name} source"
    if source not in sources:
        raise JobError(f"{label} must be one of: {', '.join(sorted(sources))}.")
    return Measurement(number, source)


def _loaded_miles(value: Any, source: str | None) -> Measurement | None:
    return None if value is None else _quote_measurement("loaded_miles", value, source)


def _measurements_for_quote(
    loaded_miles: Any, loaded_miles_source: str | None, measurements: Mapping[str, Any] | None
) -> tuple[tuple[str, Measurement], ...]:
    """Loaded miles (the 5a arguments) plus any other named measurements, all distinct."""
    out: dict[str, Measurement] = {}
    miles = _loaded_miles(loaded_miles, loaded_miles_source)
    if miles is not None:
        out["loaded_miles"] = miles
    for name, entry in (measurements or {}).items():
        if name in out:
            raise JobError(f"{name} was given twice.")
        if not isinstance(entry, Mapping) or set(entry) - {"value", "source"}:
            raise JobError(f"{name} must be given as {{'value': ..., 'source': ...}}.")
        out[name] = _quote_measurement(name, entry.get("value"), entry.get("source"))
    return tuple(out.items())


_NEVER_REPRICED = frozenset({JobStatus.CANCELLED.value, JobStatus.UNABLE_TO_SERVICE.value})


def repricing_open(db: Session, job: Job) -> bool:
    """A dispatched job whose accepted quote stopped matching it, so it can be re-quoted.

    That happens through a deliberate re-pricing correction (``jobs._repricing``, the only
    way to change a quoted job's pricing basis after dispatch) or a company timezone change.
    Cancelled and unable-to-service jobs are closed and never re-priced. A completed job can
    still get its new quote, because it can't be invoiced without one.
    """
    if job.status in _REQUOTABLE or job.status in _NEVER_REPRICED:
        return False
    quote = current_quote(db, job)
    return quote is not None and not basis_still_matches(db, job, quote)


def _pricing_inputs(
    db: Session,
    job: Job,
    *,
    loaded_miles: Any,
    loaded_miles_source: str | None,
    priced_at: datetime | None,
    measurements: Mapping[str, Any] | None = None,
) -> tuple[PricingContext, RateScheduleVersion]:
    if job.status not in _REQUOTABLE and not repricing_open(db, job):
        raise JobError(
            f"Only new or quoted jobs can be priced (this one is {job.status}), unless it was "
            "re-priced after dispatch."
        )
    if priced_at is not None and (not isinstance(priced_at, datetime) or priced_at.tzinfo is None):
        raise JobError("priced_at must be timezone-aware.")
    at = priced_at or effective_service_time(job)
    row = applicable_schedule(db, job.company_id, job.service_type, at)
    if row is None:
        raise PricingUnavailable(
            f"No published rate schedule covers {job.service_type} jobs. Publish one before "
            "quoting; nothing is priced from another service's rates."
        )
    vehicle = db.scalar(
        select(JobVehicle).where(
            JobVehicle.company_id == job.company_id, JobVehicle.job_id == job.id
        )
    )
    timezone = db.scalar(select(Company.timezone).where(Company.id == job.company_id))
    recorded = _measurements_for_quote(loaded_miles, loaded_miles_source, measurements)
    context = PricingContext(
        service_type=job.service_type,
        service_time=at,
        company_timezone=timezone,
        currency=CURRENCY,
        tow_authority=job.tow_authority,
        vehicle_class=vehicle.vehicle_class if vehicle else None,
        measurements=recorded,
    )
    return context, row


def _run(context: PricingContext, row: RateScheduleVersion) -> tuple[PriceResult, Any]:
    schedule = _engine_schedule(row)
    try:
        result = price(context, [schedule])
    except PricingError as exc:
        raise PricingUnavailable(f"This job can't be priced yet: {exc}") from exc
    if not result.lines or result.total_minor <= 0:
        raise PricingUnavailable(
            f"{row.schedule_key} v{row.version} has no charge for this job "
            f"(total {format_usd(result.total_minor)}). A $0 quote is never issued."
        )
    return result, schedule


def price_job(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    loaded_miles: Any = None,
    loaded_miles_source: str | None = None,
    priced_at: datetime | None = None,
    measurements: Mapping[str, Any] | None = None,
) -> PriceResult:
    """Preview a price. Nothing is stored; estimates are free to recompute."""
    require_permission(db, actor, QUOTE_CREATE)
    job = _company_job(db, actor, job_id)
    context, row = _pricing_inputs(
        db,
        job,
        loaded_miles=loaded_miles,
        loaded_miles_source=loaded_miles_source,
        priced_at=priced_at,
        measurements=measurements,
    )
    return _run(context, row)[0]


# Payload keys outside the engine's replayable core (still covered by the stored hash).
# The rest appear only on invoices (5b; 5c adds measurements_from_quote and discount).
_EXTRA_KEYS = (
    "ceiling_evaluation",
    "taxes",
    "pricing_basis",
    "final_measurements",
    "quote_deltas",
    "source_quote",
    "measurements_from_quote",
    "discount",
)


def _snapshot_payload(context, schedule, result, basis) -> tuple[dict[str, Any], str]:
    built = build_snapshot(context, [schedule], [], result)
    payload = {
        **built["payload"],
        "ceiling_evaluation": CEILING_NOT_EVALUATED,
        "taxes": [],
        "pricing_basis": basis,
    }
    return payload, payload_sha256(payload)


def _replay_estimate(
    db: Session, actor: TenantContext, *, key: str, request_hash: str
) -> PricingSnapshot | None:
    """The estimate sent under ``key`` for a matching retry, None for a new key, else 409."""
    event = _replay_event(
        db, actor, key=key, request_hash=request_hash, event_type=JobEventType.ESTIMATE_SENT
    )
    if event is None:
        return None
    return db.scalar(
        select(PricingSnapshot).where(
            PricingSnapshot.company_id == actor.company_id,
            PricingSnapshot.id == UUID(str(event.payload["snapshot_id"])),
        )
    )


def send_estimate(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    loaded_miles: Any = None,
    loaded_miles_source: str | None = None,
    priced_at: datetime | None = None,
    measurements: Mapping[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> PricingSnapshot:
    """Store exactly what the customer was sent (append-only) and record it on the job.

    The estimate is priced at the job's effective service time (``requested_for``, or the
    moment it's sent for an ASAP job). ``priced_at`` is for previews only: a stored
    estimate's recorded basis must always be the time it was actually priced at.

    With an ``idempotency_key`` a retry of the same request returns the original estimate
    (not a re-priced one), so a lost response can't leave two sent estimates on the job;
    reusing the key for a different request raises ``IdempotencyConflict``.
    """
    require_permission(db, actor, QUOTE_CREATE)
    if priced_at is not None:
        raise JobError(
            "priced_at is for previews only. To quote a different time, set the job's "
            "requested time and send a new estimate."
        )
    request_hash = None
    if idempotency_key is not None:
        key = _checked_key(idempotency_key)
        request_hash = _request_hash(
            "send_estimate",
            {
                "job_id": _uuid(job_id, "job_id"),
                "loaded_miles": None if loaded_miles is None else str(loaded_miles),
                "loaded_miles_source": loaded_miles_source,
                "measurements": {k: str(v) for k, v in (measurements or {}).items()},
            },
        )
        existing = _replay_estimate(db, actor, key=key, request_hash=request_hash)
        if existing is not None:
            return existing
    job = _company_job(db, actor, job_id, lock=True)
    if idempotency_key is not None:
        # A concurrent retry may have committed while we waited for the job lock.
        existing = _replay_estimate(db, actor, key=idempotency_key, request_hash=request_hash)
        if existing is not None:
            return existing
    context, row = _pricing_inputs(
        db,
        job,
        loaded_miles=loaded_miles,
        loaded_miles_source=loaded_miles_source,
        priced_at=priced_at,
        measurements=measurements,
    )
    result, schedule = _run(context, row)
    payload, digest = _snapshot_payload(context, schedule, result, pricing_basis(db, job))
    try:
        with db.begin_nested():
            snapshot = PricingSnapshot(
                company_id=actor.company_id,
                job_id=job.id,
                schedule_version_id=row.id,
                document_type=DocumentType.ESTIMATE_SENT.value,
                schema_version=SCHEMA_VERSION,
                engine_version=ENGINE_VERSION,
                payload=payload,
                payload_sha256=digest,
                total_minor=result.total_minor,
                currency=CURRENCY,
                created_by_user_id=actor.user_id,
            )
            db.add(snapshot)
            db.flush()
            db.add(
                JobPriceLink(
                    company_id=actor.company_id,
                    job_id=job.id,
                    snapshot_id=snapshot.id,
                    role=PriceLinkRole.ESTIMATE.value,
                )
            )
            _event(
                db,
                actor,
                job,
                JobEventType.ESTIMATE_SENT,
                {
                    "snapshot_id": snapshot.id,
                    "total_minor": result.total_minor,
                    "schedule": f"{row.schedule_key} v{row.version}",
                },
                idempotency_key=idempotency_key,
                request_hash=request_hash,
            )
            db.flush()
    except IntegrityError as exc:
        # The same key was just used on another job by a concurrent request: replay or 409.
        if idempotency_key is None or not _is_key_race(exc, "uq_job_event_idempotency"):
            raise
        existing = _replay_estimate(db, actor, key=idempotency_key, request_hash=request_hash)
        if existing is None:  # pragma: no cover - the conflicting row must exist
            raise
        return existing
    return snapshot


def pricing_basis(db: Session, job: Job) -> dict[str, Any]:
    """Every job input that feeds the pricing context, in one canonical form.

    Stored on each snapshot and compared on quote acceptance and at dispatch, so a quote
    stops counting as soon as anything it was priced on changes: service type, tow
    authority, vehicle class, requested service time (rate windows), company timezone.
    Measurements (loaded miles) aren't job state; they're recorded inside the snapshot.
    """
    vehicle_class = db.scalar(
        select(JobVehicle.vehicle_class).where(
            JobVehicle.company_id == job.company_id, JobVehicle.job_id == job.id
        )
    )
    timezone = db.scalar(select(Company.timezone).where(Company.id == job.company_id))
    return {
        "service_type": job.service_type,
        "tow_authority": job.tow_authority,
        "vehicle_class": vehicle_class,
        "requested_for": job.requested_for.isoformat() if job.requested_for else None,
        # How the priced time was chosen; the exact time is the snapshot's context.service_time.
        "service_time_basis": "requested_for" if job.requested_for else "time_of_estimate",
        "company_timezone": timezone,
    }


def effective_service_time(job: Job) -> datetime:
    """The time a job is priced for: its requested time, else now (an ASAP call)."""
    return job.requested_for or _now()


def _same_basis(snapshot: PricingSnapshot, basis: dict[str, Any]) -> bool:
    recorded = snapshot.payload.get("pricing_basis")
    return recorded is not None and canonical_json(recorded) == canonical_json(basis)


def _prices_the_same_at(snapshot: PricingSnapshot, at: datetime) -> bool:
    """Re-price the snapshot's own rules at ``at``; True only if every line and total match."""
    core = copy.deepcopy({k: v for k, v in snapshot.payload.items() if k not in _EXTRA_KEYS})
    core["context"]["service_time"] = at.isoformat()
    try:
        replay({"payload": core, "payload_sha256": payload_sha256(core)})
    except SnapshotMismatch:
        return False
    return True


def quote_is_current(db: Session, job: Job, snapshot: PricingSnapshot) -> bool:
    """Does this estimate/quote still price the job as it is now?

    Time basis (documented in DISPATCH.md §6): with a ``requested_for``, the snapshot is
    tied to that exact time (it's in ``pricing_basis``; changing it makes the quote stale).
    Without one (an ASAP call), the snapshot was priced at the moment it was sent; it stays
    current only while re-pricing its *own stored rules* at the current time gives exactly
    the same lines and totals. Crossing into a different rate window makes it stale, so a
    new estimate is needed. Fails closed: a snapshot without a recorded basis never counts.
    """
    if not basis_still_matches(db, job, snapshot):
        return False
    if job.requested_for is not None:
        return True
    return _prices_the_same_at(snapshot, _now())


def basis_still_matches(db: Session, job: Job, snapshot: PricingSnapshot) -> bool:
    """The snapshot's recorded pricing basis still describes the job (no clock check).

    Positive total, identical ``pricing_basis``, and with a ``requested_for`` the snapshot
    was priced at exactly that time. ``quote_is_current`` adds the ASAP rate-window check
    for quoting and dispatch; a final invoice uses this alone, because it re-prices the
    accepted quote's own context and doesn't depend on when it's issued.
    """
    if snapshot.total_minor <= 0 or not _same_basis(snapshot, pricing_basis(db, job)):
        return False
    if job.requested_for is not None:
        recorded = datetime.fromisoformat(snapshot.payload["context"]["service_time"])
        return recorded == job.requested_for
    return True


def verify_snapshot(snapshot: PricingSnapshot) -> PriceResult:
    """Re-price from the stored snapshot alone; raises ``SnapshotMismatch`` if it differs."""
    core = {k: v for k, v in snapshot.payload.items() if k not in _EXTRA_KEYS}
    if payload_sha256(snapshot.payload) != snapshot.payload_sha256:
        from app.pricing.snapshot import SnapshotMismatch

        raise SnapshotMismatch("Stored snapshot hash doesn't match its payload.")
    return replay({"payload": core, "payload_sha256": payload_sha256(core)})


def accept_quote(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    estimate_id: UUID,
    expected_version: int,
) -> PricingSnapshot:
    """Record that the customer accepted a sent estimate; ``new`` jobs move to ``quoted``.

    The estimate must belong to the job and still match its pricing basis (service type,
    tow authority, vehicle class). Re-quoting is allowed before dispatch, and after dispatch
    only while ``repricing_open``; the earlier accepted quote is superseded, not deleted.
    """
    require_permission(db, actor, QUOTE_CREATE)
    job = _company_job(db, actor, job_id, lock=True)
    if job.version != expected_version:
        raise JobConflict(
            f"The job changed since you loaded it (version {job.version}, "
            f"you had {expected_version}). Reload and try again."
        )
    if job.status not in _REQUOTABLE and not repricing_open(db, job):
        raise JobError(
            f"A quote can only be accepted before dispatch (job is {job.status}), or after a "
            "deliberate re-pricing correction."
        )
    eid = _uuid(estimate_id, "estimate_id")
    estimate = db.scalar(
        scope_to_company(
            select(PricingSnapshot).where(
                PricingSnapshot.id == eid, PricingSnapshot.job_id == job.id
            ),
            PricingSnapshot,
            actor,
        )
    )
    if estimate is None or estimate.document_type != DocumentType.ESTIMATE_SENT.value:
        raise JobNotFound("Estimate not found on this job.")
    if not quote_is_current(db, job, estimate):
        raise PricingUnavailable(
            "This estimate no longer prices the job: something it was priced on (service, "
            "tow authority, vehicle class, requested time, company timezone) changed, or for "
            "an ASAP job the current time falls in a different rate window. Send a new one."
        )
    verify_snapshot(estimate)

    quote = PricingSnapshot(
        company_id=actor.company_id,
        job_id=job.id,
        schedule_version_id=estimate.schedule_version_id,
        source_snapshot_id=estimate.id,
        document_type=DocumentType.QUOTE_ACCEPTED.value,
        schema_version=estimate.schema_version,
        engine_version=estimate.engine_version,
        payload=estimate.payload,
        payload_sha256=estimate.payload_sha256,
        total_minor=estimate.total_minor,
        currency=estimate.currency,
        created_by_user_id=actor.user_id,
    )
    db.add(quote)
    db.flush()
    current = db.scalar(
        select(JobPriceLink)
        .where(
            JobPriceLink.company_id == actor.company_id,
            JobPriceLink.job_id == job.id,
            JobPriceLink.role == PriceLinkRole.ACCEPTED_QUOTE.value,
            JobPriceLink.superseded_at.is_(None),
        )
        .with_for_update()
    )
    superseded = None
    if current is not None:
        current.superseded_at = func.now()
        superseded = current.snapshot_id
        db.flush()
    db.add(
        JobPriceLink(
            company_id=actor.company_id,
            job_id=job.id,
            snapshot_id=quote.id,
            role=PriceLinkRole.ACCEPTED_QUOTE.value,
        )
    )
    db.flush()
    _event(
        db,
        actor,
        job,
        JobEventType.QUOTE_ACCEPTED,
        {
            "snapshot_id": quote.id,
            "estimate_id": estimate.id,
            "total_minor": quote.total_minor,
            "superseded_quote_id": superseded,
        },
    )
    db.flush()
    if job.status == JobStatus.NEW.value:
        change_job_status(
            db,
            actor,
            job_id=job.id,
            expected_version=job.version,
            to_status=JobStatus.QUOTED.value,
        )
    return quote


def current_quote(db: Session, job: Job) -> PricingSnapshot | None:
    return db.scalar(
        select(PricingSnapshot)
        .join(
            JobPriceLink,
            (JobPriceLink.snapshot_id == PricingSnapshot.id)
            & (JobPriceLink.company_id == PricingSnapshot.company_id),
        )
        .where(
            JobPriceLink.company_id == job.company_id,
            JobPriceLink.job_id == job.id,
            JobPriceLink.role == PriceLinkRole.ACCEPTED_QUOTE.value,
            JobPriceLink.superseded_at.is_(None),
        )
    )


def has_priced_estimate(db: Session, job: Job) -> bool:
    """True only for a current accepted quote that still matches the job's pricing basis."""
    quote = current_quote(db, job)
    return quote is not None and quote_is_current(db, job, quote)


def list_schedules(
    db: Session, actor: TenantContext, *, schedule_key: str | None = None
) -> list[RateScheduleVersion]:
    """The company's rate schedule versions (drafts and published), newest first."""
    require_permission(db, actor, SCHEDULE_VIEW)
    statement = select(RateScheduleVersion).where(
        RateScheduleVersion.company_id == actor.company_id
    )
    if schedule_key is not None:
        statement = statement.where(RateScheduleVersion.schedule_key == schedule_key)
    statement = statement.order_by(
        RateScheduleVersion.schedule_key, RateScheduleVersion.version.desc()
    )
    return list(db.scalars(statement))


def job_pricing_history(
    db: Session, actor: TenantContext, *, job_id: UUID
) -> list[PricingSnapshot]:
    require_permission(db, actor, SCHEDULE_VIEW)
    job = _company_job(db, actor, job_id)
    statement = (
        select(PricingSnapshot)
        .where(PricingSnapshot.job_id == job.id)
        .order_by(PricingSnapshot.seq)
    )
    return list(db.scalars(scope_to_company(statement, PricingSnapshot, actor)))


__all__ = [
    "PricingUnavailable",
    "accept_quote",
    "applicable_schedule",
    "basis_still_matches",
    "repricing_open",
    "canonical_json",
    "create_schedule_draft",
    "current_quote",
    "has_priced_estimate",
    "job_pricing_history",
    "list_schedules",
    "effective_service_time",
    "QUOTE_MEASUREMENTS",
    "price_job",
    "pricing_basis",
    "quote_is_current",
    "publish_schedule",
    "revise_schedule_item",
    "send_estimate",
    "verify_snapshot",
]

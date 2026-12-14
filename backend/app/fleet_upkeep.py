"""Truck upkeep (Milestone 4): inspections, defects, maintenance, documents and reminders.

Same tenant rules as ``app.fleet``: every query is pinned to ``actor.company_id``; another
company's truck or defect is "not found". All records are append-only; a defect is open until
it has a resolution row.

Who may do what:

- **Inspect a truck or report a defect:** a member with a driver profile in this company, or
  anyone with ``fleet.manage``. Drivers inspect before they're assigned, so this isn't tied
  to a job.
- **See upkeep and reminders:** ``fleet.view``.
- **Resolve a defect, log maintenance, record insurance/registration:** ``fleet.manage``.

Safety rule (fail closed): an out-of-service defect takes an in-service truck out of service
at once, audited, and the truck can't be returned to service while any out-of-service defect
is unresolved (``fleet.set_truck_status`` enforces that).

The checklist is an operational starting point for the company's own walk-around. It is not
a statement of any legal inspection requirement (for example a federal or state DVIR form);
a company subject to one must follow that rule's own form and retention.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.assignments import _actor_driver
from app.authz import PermissionDenied, effective_permissions, require_permission
from app.fleet import FLEET_MANAGE, FLEET_VIEW, FleetError, FleetNotFound, _audit, _enum
from app.fleet_models import (
    DefectSeverity,
    Driver,
    InspectionKind,
    Truck,
    TruckDefect,
    TruckDefectResolution,
    TruckDocument,
    TruckDocumentKind,
    TruckMaintenance,
    TruckStatus,
)
from app.fleet_models import TruckInspection as Inspection
from app.models import Company, CompanyMembership, MembershipStatus, User
from app.tenant import TenantContext, scope_to_company

# key -> label. Keys are stored; labels are for screens.
INSPECTION_ITEMS: tuple[tuple[str, str], ...] = (
    ("lights", "Lights and signals"),
    ("brakes", "Brakes"),
    ("tires_wheels", "Tires and wheels"),
    ("mirrors_glass", "Mirrors and glass"),
    ("fluid_leaks", "Fluid leaks"),
    ("hydraulics", "Bed, boom and hydraulics"),
    ("winch_cable", "Winch and cable"),
    ("chains_straps", "Chains, straps and hooks"),
    ("safety_gear", "Safety gear on board"),
)
ITEM_KEYS = tuple(key for key, _ in INSPECTION_ITEMS)
MAX_ODOMETER = 9_999_999
MAX_COST_MINOR = 100_000_000
DEFAULT_WINDOW_DAYS = 30
MAX_WINDOW_DAYS = 365


def _text(value: Any, field: str, *, max_len: int, required: bool) -> str | None:
    if value is None:
        if required:
            raise FleetError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise FleetError(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise FleetError(f"{field} is required.")
        return None
    if len(cleaned) > max_len:
        raise FleetError(f"{field} can be at most {max_len} characters.")
    return cleaned


def _whole(value: Any, field: str, *, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise FleetError(f"{field} must be a whole number.")
    if not 0 <= value <= high:
        raise FleetError(f"{field} must be between 0 and {high}.")
    return value


def _may_inspect(db: Session, actor: TenantContext) -> Driver | None:
    """A driver of this company, or a fleet manager. Returns the driver profile if any."""
    driver = _actor_driver(db, actor)
    if driver is None and FLEET_MANAGE not in effective_permissions(db, actor):
        raise PermissionDenied("Only drivers and fleet managers can inspect trucks.")
    return driver


def _truck(db: Session, actor: TenantContext, truck_id: UUID, *, lock: bool = False) -> Truck:
    stmt = scope_to_company(select(Truck).where(Truck.id == truck_id), Truck, actor)
    if lock:
        stmt = stmt.with_for_update()
    truck = db.scalar(stmt)
    if truck is None:
        raise FleetNotFound("Truck not found in this company.")
    return truck


def _open_defects(company_id: UUID):
    resolved = exists().where(
        TruckDefectResolution.defect_id == TruckDefect.id,
        TruckDefectResolution.company_id == TruckDefect.company_id,
    )
    return select(TruckDefect).where(TruckDefect.company_id == company_id, ~resolved)


def open_out_of_service_defects(db: Session, company_id: UUID, truck_id: UUID) -> int:
    stmt = _open_defects(company_id).where(
        TruckDefect.truck_id == truck_id,
        TruckDefect.severity == DefectSeverity.OUT_OF_SERVICE.value,
    )
    return db.scalar(select(func.count()).select_from(stmt.subquery())) or 0


def _take_out_of_service(db: Session, actor: TenantContext, truck: Truck, why: str) -> bool:
    if truck.status == TruckStatus.OUT_OF_SERVICE.value:
        return False
    old, truck.status = truck.status, TruckStatus.OUT_OF_SERVICE.value
    _audit(db, actor, "fleet.truck_status_changed", "truck", truck.id,
           old=old, new=truck.status, reason=why, automatic=True)
    return True


def _new_defect(
    db: Session, actor: TenantContext, truck: Truck, *, description: Any, severity: Any,
    item: str | None, inspection_id: UUID | None,
) -> TruckDefect:
    defect = TruckDefect(
        company_id=actor.company_id,
        truck_id=truck.id,
        inspection_id=inspection_id,
        item=item,
        description=_text(description, "A defect description", max_len=1000, required=True),
        severity=_enum(severity if isinstance(severity, str) else "", DefectSeverity,
                       "defect severity"),
        reported_by_user_id=actor.user_id,
    )
    db.add(defect)
    return defect


# ------------------------------------------------------------------ inspections


@dataclass(frozen=True)
class InspectableTruck:
    id: UUID
    unit_number: str
    truck_class: str
    body_type: str
    status: str
    open_defects: int
    out_of_service_defects: int


def inspectable_trucks(db: Session, actor: TenantContext) -> list[InspectableTruck]:
    """The company's trucks with their open defect counts, for a driver's inspection screen."""
    _may_inspect(db, actor)
    trucks = list(db.scalars(scope_to_company(select(Truck).order_by(Truck.unit_number),
                                              Truck, actor)))
    counts: dict[UUID, tuple[int, int]] = {}
    open_rows = _open_defects(actor.company_id).subquery()
    for truck_id, severity, n in db.execute(
        select(open_rows.c.truck_id, open_rows.c.severity, func.count())
        .group_by(open_rows.c.truck_id, open_rows.c.severity)
    ):
        total, oos = counts.get(truck_id, (0, 0))
        counts[truck_id] = (total + n, oos + (n if severity == "out_of_service" else 0))
    return [
        InspectableTruck(t.id, t.unit_number, t.truck_class, t.body_type, t.status,
                         *counts.get(t.id, (0, 0)))
        for t in trucks
    ]


def submit_inspection(
    db: Session,
    actor: TenantContext,
    *,
    truck_id: UUID,
    kind: Any,
    items: Any,
    odometer: Any = None,
    notes: Any = None,
) -> tuple[Inspection, list[TruckDefect]]:
    """Record a walk-around. Every checklist item must be answered once; each failed item
    needs a description and a severity and becomes a defect."""
    _may_inspect(db, actor)
    kind_value = _enum(kind if isinstance(kind, str) else "", InspectionKind, "inspection kind")
    if not isinstance(items, list):
        raise FleetError("items must be a list with one answer per checklist item.")
    answers: dict[str, dict] = {}
    for raw in items:
        if not isinstance(raw, dict):
            raise FleetError("Each checklist answer must be an object.")
        key = raw.get("item")
        if key not in ITEM_KEYS:
            raise FleetError(f"Unknown checklist item {key!r}.")
        if key in answers:
            raise FleetError(f"Checklist item {key!r} is answered twice.")
        ok = raw.get("ok")
        if not isinstance(ok, bool):
            raise FleetError(f"Say whether {key!r} passed (true or false).")
        note = _text(raw.get("note"), f"The note for {key}", max_len=1000, required=not ok)
        severity = None
        if not ok:
            severity = _enum(raw.get("severity") if isinstance(raw.get("severity"), str) else "",
                             DefectSeverity, f"severity for {key}")
        answers[key] = {"item": key, "ok": ok, "note": note, "severity": severity}
    missing = [key for key in ITEM_KEYS if key not in answers]
    if missing:
        raise FleetError(f"Answer every checklist item; missing: {', '.join(missing)}.")
    reading = _whole(odometer, "odometer", high=MAX_ODOMETER)
    note_text = _text(notes, "notes", max_len=1000, required=False)

    truck = _truck(db, actor, truck_id, lock=True)
    inspection = Inspection(
        company_id=actor.company_id, truck_id=truck.id, kind=kind_value, odometer=reading,
        items=[answers[key] for key in ITEM_KEYS], notes=note_text,
        inspected_by_user_id=actor.user_id,
    )
    db.add(inspection)
    db.flush()
    defects = [
        _new_defect(db, actor, truck, description=a["note"], severity=a["severity"],
                    item=a["item"], inspection_id=inspection.id)
        for a in inspection.items if not a["ok"]
    ]
    db.flush()
    _audit(db, actor, "fleet.inspection_recorded", "truck", truck.id,
           inspection_id=str(inspection.id), kind=kind_value, defects=len(defects))
    if any(d.severity == DefectSeverity.OUT_OF_SERVICE.value for d in defects):
        _take_out_of_service(db, actor, truck, "Out-of-service defect found on inspection.")
    db.flush()
    return inspection, defects


def report_defect(
    db: Session, actor: TenantContext, *, truck_id: UUID, description: Any, severity: Any
) -> TruckDefect:
    """A defect found outside an inspection (for example mid-shift)."""
    _may_inspect(db, actor)
    truck = _truck(db, actor, truck_id, lock=True)
    defect = _new_defect(db, actor, truck, description=description, severity=severity,
                         item=None, inspection_id=None)
    db.flush()
    _audit(db, actor, "fleet.defect_reported", "truck", truck.id,
           defect_id=str(defect.id), severity=defect.severity)
    if defect.severity == DefectSeverity.OUT_OF_SERVICE.value:
        _take_out_of_service(db, actor, truck, "Out-of-service defect reported.")
    db.flush()
    return defect


def resolve_defect(
    db: Session, actor: TenantContext, *, defect_id: UUID, note: Any
) -> TruckDefectResolution:
    """Mark a defect fixed. Doesn't return the truck to service; that stays a separate,
    reasoned status change once no out-of-service defect is open."""
    require_permission(db, actor, FLEET_MANAGE)
    text = _text(note, "A note on what was done", max_len=1000, required=True)
    defect = db.scalar(scope_to_company(select(TruckDefect).where(TruckDefect.id == defect_id),
                                        TruckDefect, actor))
    if defect is None:
        raise FleetNotFound("Defect not found in this company.")
    # Lock the truck so a resolution and a return-to-service check serialize.
    _truck(db, actor, defect.truck_id, lock=True)
    resolution = TruckDefectResolution(
        company_id=actor.company_id, defect_id=defect.id, note=text,
        resolved_by_user_id=actor.user_id,
    )
    try:
        with db.begin_nested():
            db.add(resolution)
            db.flush()
    except IntegrityError as exc:
        raise FleetError("This defect is already resolved.") from exc
    _audit(db, actor, "fleet.defect_resolved", "truck", defect.truck_id,
           defect_id=str(defect.id), note=text)
    db.flush()
    return resolution


# ------------------------------------------------------------------ maintenance and documents


def _date(value: Any, field: str, *, required: bool) -> date | None:
    if value is None:
        if required:
            raise FleetError(f"{field} is required.")
        return None
    if isinstance(value, datetime) or not isinstance(value, date):
        raise FleetError(f"{field} must be a date.")
    if not date(2000, 1, 1) <= value <= date(2100, 12, 31):
        raise FleetError(f"{field} must be between 2000 and 2100.")
    return value


def record_maintenance(
    db: Session,
    actor: TenantContext,
    *,
    truck_id: UUID,
    performed_on: Any,
    work: Any,
    odometer: Any = None,
    vendor: Any = None,
    cost_minor: Any = None,
    notes: Any = None,
    next_due_on: Any = None,
    next_due_odometer: Any = None,
) -> TruckMaintenance:
    require_permission(db, actor, FLEET_MANAGE)
    performed = _date(performed_on, "The service date", required=True)
    due_on = _date(next_due_on, "The next due date", required=False)
    if due_on is not None and due_on <= performed:
        raise FleetError("The next due date must be after the service date.")
    reading = _whole(odometer, "odometer", high=MAX_ODOMETER)
    due_reading = _whole(next_due_odometer, "next due odometer", high=MAX_ODOMETER)
    if reading is not None and due_reading is not None and due_reading <= reading:
        raise FleetError("The next due odometer must be higher than the service odometer.")
    truck = _truck(db, actor, truck_id)
    row = TruckMaintenance(
        company_id=actor.company_id, truck_id=truck.id, performed_on=performed,
        work=_text(work, "What was done", max_len=500, required=True), odometer=reading,
        vendor=_text(vendor, "vendor", max_len=160, required=False),
        cost_minor=_whole(cost_minor, "cost", high=MAX_COST_MINOR),
        notes=_text(notes, "notes", max_len=1000, required=False),
        next_due_on=due_on, next_due_odometer=due_reading, recorded_by_user_id=actor.user_id,
    )
    db.add(row)
    db.flush()
    _audit(db, actor, "fleet.maintenance_recorded", "truck", truck.id,
           maintenance_id=str(row.id), cost_minor=row.cost_minor)
    return row


def record_document(
    db: Session,
    actor: TenantContext,
    *,
    truck_id: UUID,
    kind: Any,
    reference: Any,
    expires_on: Any,
    label: Any = None,
) -> TruckDocument:
    """Record a policy or registration. A newer row of the same kind replaces it as current."""
    require_permission(db, actor, FLEET_MANAGE)
    kind_value = _enum(kind if isinstance(kind, str) else "", TruckDocumentKind, "document kind")
    label_text = _text(label, "label", max_len=160, required=kind_value == "other")
    truck = _truck(db, actor, truck_id)
    row = TruckDocument(
        company_id=actor.company_id, truck_id=truck.id, kind=kind_value,
        reference=_text(reference, "The policy or registration number", max_len=160,
                        required=True),
        label=label_text, expires_on=_date(expires_on, "The expiry date", required=True),
        recorded_by_user_id=actor.user_id,
    )
    db.add(row)
    db.flush()
    _audit(db, actor, "fleet.document_recorded", "truck", truck.id,
           document_id=str(row.id), kind=kind_value, expires_on=row.expires_on.isoformat())
    return row


# ------------------------------------------------------------------ reading


def _names(db: Session, user_ids: set[UUID]) -> dict[UUID, str]:
    if not user_ids:
        return {}
    return dict(db.execute(select(User.id, User.display_name).where(User.id.in_(user_ids))).all())


def _current_documents(db: Session, company_id: UUID, truck_id: UUID | None = None):
    # Newest document per (truck, kind, label). A window function keeps this on the
    # SQLAlchemy 2.0 API (DISTINCT ON via .ext() needs 2.1); NULL labels group together,
    # as they did with DISTINCT ON.
    rank = func.row_number().over(
        partition_by=(TruckDocument.truck_id, TruckDocument.kind, TruckDocument.label),
        order_by=(TruckDocument.created_at.desc(), TruckDocument.id.desc()),
    ).label("rank")
    ranked = select(TruckDocument.id, rank).where(TruckDocument.company_id == company_id)
    if truck_id is not None:
        ranked = ranked.where(TruckDocument.truck_id == truck_id)
    ranked = ranked.subquery()
    newest = select(ranked.c.id).where(ranked.c.rank == 1)
    return select(TruckDocument).where(TruckDocument.id.in_(newest.scalar_subquery()))


def truck_upkeep(db: Session, actor: TenantContext, *, truck_id: UUID) -> dict:
    """Everything recorded for one truck, newest first, with who recorded it."""
    require_permission(db, actor, FLEET_VIEW)
    truck = _truck(db, actor, truck_id)
    inspections = list(db.scalars(
        select(Inspection).where(Inspection.company_id == actor.company_id,
                                 Inspection.truck_id == truck.id)
        .order_by(Inspection.created_at.desc()).limit(50)
    ))
    defects = list(db.scalars(
        select(TruckDefect).where(TruckDefect.company_id == actor.company_id,
                                  TruckDefect.truck_id == truck.id)
        .order_by(TruckDefect.created_at.desc()).limit(200)
    ))
    resolutions = {
        r.defect_id: r for r in db.scalars(
            select(TruckDefectResolution).where(
                TruckDefectResolution.company_id == actor.company_id,
                TruckDefectResolution.defect_id.in_([d.id for d in defects]),
            )
        )
    } if defects else {}
    maintenance = list(db.scalars(
        select(TruckMaintenance).where(TruckMaintenance.company_id == actor.company_id,
                                       TruckMaintenance.truck_id == truck.id)
        .order_by(TruckMaintenance.performed_on.desc(), TruckMaintenance.created_at.desc())
        .limit(200)
    ))
    documents = list(db.scalars(
        select(TruckDocument).where(TruckDocument.company_id == actor.company_id,
                                    TruckDocument.truck_id == truck.id)
        .order_by(TruckDocument.created_at.desc()).limit(100)
    ))
    current = {d.id for d in db.scalars(_current_documents(db, actor.company_id, truck.id))}
    names = _names(db, {
        *(i.inspected_by_user_id for i in inspections),
        *(d.reported_by_user_id for d in defects),
        *(r.resolved_by_user_id for r in resolutions.values()),
        *(m.recorded_by_user_id for m in maintenance),
        *(d.recorded_by_user_id for d in documents),
    })
    return {
        "truck": truck,
        "inspections": [
            {"id": i.id, "kind": i.kind, "odometer": i.odometer, "items": i.items,
             "notes": i.notes, "inspected_by": names.get(i.inspected_by_user_id, ""),
             "created_at": i.created_at}
            for i in inspections
        ],
        "defects": [
            {"id": d.id, "inspection_id": d.inspection_id, "item": d.item,
             "description": d.description, "severity": d.severity,
             "reported_by": names.get(d.reported_by_user_id, ""), "created_at": d.created_at,
             "resolved_at": resolutions[d.id].created_at if d.id in resolutions else None,
             "resolved_by": (names.get(resolutions[d.id].resolved_by_user_id, "")
                             if d.id in resolutions else None),
             "resolution_note": resolutions[d.id].note if d.id in resolutions else None}
            for d in defects
        ],
        "maintenance": [
            {"id": m.id, "performed_on": m.performed_on, "work": m.work, "odometer": m.odometer,
             "vendor": m.vendor, "cost_minor": m.cost_minor, "notes": m.notes,
             "next_due_on": m.next_due_on, "next_due_odometer": m.next_due_odometer,
             "recorded_by": names.get(m.recorded_by_user_id, ""), "created_at": m.created_at}
            for m in maintenance
        ],
        "documents": [
            {"id": d.id, "kind": d.kind, "reference": d.reference, "label": d.label,
             "expires_on": d.expires_on, "current": d.id in current,
             "recorded_by": names.get(d.recorded_by_user_id, ""), "created_at": d.created_at}
            for d in documents
        ],
    }


def company_today(db: Session, company_id: UUID, now: datetime | None = None) -> date:
    tz_name = db.scalar(select(Company.timezone).where(Company.id == company_id)) or "UTC"
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    return (now or datetime.now(UTC)).astimezone(tz).date()


@dataclass(frozen=True)
class Reminder:
    kind: str  # insurance | registration | document | maintenance | driver_license | defect
    subject: str  # truck unit number or driver name
    truck_id: UUID | None
    driver_id: UUID | None
    detail: str
    due_on: date | None
    overdue: bool


def reminders(
    db: Session, actor: TenantContext, *, within_days: int = DEFAULT_WINDOW_DAYS,
    now: datetime | None = None,
) -> list[Reminder]:
    """What's expired, due or about to be, in the company's own calendar.

    Current insurance/registration/other documents expiring within the window, the latest
    maintenance entry's next due date per truck, driver licenses, and every open
    out-of-service defect. Overdue items come first, then by date.
    """
    require_permission(db, actor, FLEET_VIEW)
    if isinstance(within_days, bool) or not 0 <= within_days <= MAX_WINDOW_DAYS:
        raise FleetError(f"within_days must be between 0 and {MAX_WINDOW_DAYS}.")
    today = company_today(db, actor.company_id, now)
    horizon = today + timedelta(days=within_days)
    units = dict(db.execute(
        select(Truck.id, Truck.unit_number).where(Truck.company_id == actor.company_id)
    ).all())
    out: list[Reminder] = []

    for doc in db.scalars(_current_documents(db, actor.company_id)):
        if doc.expires_on <= horizon:
            kind = doc.kind if doc.kind != "other" else "document"
            what = {"insurance": "Insurance", "registration": "Registration"}.get(
                doc.kind, doc.label or "Document")
            out.append(Reminder(kind, units.get(doc.truck_id, ""), doc.truck_id, None,
                                f"{what} {doc.reference}", doc.expires_on,
                                doc.expires_on < today))

    # Latest service record per truck (window function, SQLAlchemy 2.0 API).
    service_rank = func.row_number().over(
        partition_by=TruckMaintenance.truck_id,
        order_by=(TruckMaintenance.performed_on.desc(), TruckMaintenance.created_at.desc(),
                  TruckMaintenance.id.desc()),
    ).label("rank")
    ranked_service = (
        select(TruckMaintenance.id, service_rank)
        .where(TruckMaintenance.company_id == actor.company_id)
        .subquery()
    )
    latest_service = select(TruckMaintenance).where(TruckMaintenance.id.in_(
        select(ranked_service.c.id).where(ranked_service.c.rank == 1).scalar_subquery()
    ))
    for row in db.scalars(latest_service):
        if row.next_due_on is not None and row.next_due_on <= horizon:
            out.append(Reminder("maintenance", units.get(row.truck_id, ""), row.truck_id, None,
                                f"Service due after: {row.work}", row.next_due_on,
                                row.next_due_on < today))

    for driver_id, name, expires in db.execute(
        select(Driver.id, User.display_name, Driver.license_expires_on)
        .join(CompanyMembership, (CompanyMembership.id == Driver.membership_id)
              & (CompanyMembership.company_id == Driver.company_id))
        .join(User, User.id == CompanyMembership.user_id)
        .where(Driver.company_id == actor.company_id,
               CompanyMembership.status == MembershipStatus.ACTIVE.value,
               Driver.license_expires_on.is_not(None),
               Driver.license_expires_on <= horizon)
    ):
        out.append(Reminder("driver_license", name, None, driver_id, "Driver license",
                            expires, expires < today))

    for defect in db.scalars(_open_defects(actor.company_id).where(
        TruckDefect.severity == DefectSeverity.OUT_OF_SERVICE.value
    )):
        out.append(Reminder("defect", units.get(defect.truck_id, ""), defect.truck_id, None,
                            defect.description, None, True))

    return sorted(out, key=lambda r: (not r.overdue, r.due_on or date.min, r.subject))

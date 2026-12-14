"""Truck upkeep (Milestone 4): inspections, defects, maintenance, documents and reminders."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, status

from app import fleet_upkeep as upkeep
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out, TruckOut

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["fleet: upkeep"])
CREATED = status.HTTP_201_CREATED


class ChecklistItemOut(Out):
    item: str
    label: str


class InspectableTruckOut(Out):
    id: UUID
    unit_number: str
    truck_class: str
    body_type: str
    status: str
    open_defects: int
    out_of_service_defects: int


class InspectionSetupOut(Out):
    checklist: list[ChecklistItemOut]
    trucks: list[InspectableTruckOut]


class InspectionIn(In):
    kind: str
    items: list[dict[str, Any]]
    odometer: int | None = None
    notes: str | None = None


class InspectionResultOut(Out):
    inspection_id: UUID
    defects: int
    truck_status: str


class DefectIn(In):
    description: str
    severity: str


class DefectOut(Out):
    id: UUID
    truck_id: UUID
    description: str
    severity: str
    truck_status: str


class ResolveIn(In):
    note: str


class ResolvedOut(Out):
    defect_id: UUID
    resolved_at: datetime


class MaintenanceIn(In):
    performed_on: date
    work: str
    odometer: int | None = None
    vendor: str | None = None
    cost_minor: int | None = None
    notes: str | None = None
    next_due_on: date | None = None
    next_due_odometer: int | None = None


class DocumentIn(In):
    kind: str
    reference: str
    expires_on: date
    label: str | None = None


class CreatedOut(Out):
    id: UUID


class InspectionRowOut(Out):
    id: UUID
    kind: str
    odometer: int | None
    items: list[dict[str, Any]]
    notes: str | None
    inspected_by: str
    created_at: datetime


class DefectRowOut(Out):
    id: UUID
    inspection_id: UUID | None
    item: str | None
    description: str
    severity: str
    reported_by: str
    created_at: datetime
    resolved_at: datetime | None
    resolved_by: str | None
    resolution_note: str | None


class MaintenanceRowOut(Out):
    id: UUID
    performed_on: date
    work: str
    odometer: int | None
    vendor: str | None
    cost_minor: int | None
    notes: str | None
    next_due_on: date | None
    next_due_odometer: int | None
    recorded_by: str
    created_at: datetime


class DocumentRowOut(Out):
    id: UUID
    kind: str
    reference: str
    label: str | None
    expires_on: date
    current: bool
    recorded_by: str
    created_at: datetime


class UpkeepOut(Out):
    truck: TruckOut
    inspections: list[InspectionRowOut]
    defects: list[DefectRowOut]
    maintenance: list[MaintenanceRowOut]
    documents: list[DocumentRowOut]


class ReminderOut(Out):
    kind: str
    subject: str
    truck_id: UUID | None
    driver_id: UUID | None
    detail: str
    due_on: date | None
    overdue: bool


@router.get("/trucks/for-inspection", response_model=InspectionSetupOut)
def inspection_setup(actor: Reader, db: DB):
    """For drivers and fleet managers: the checklist and the trucks with open defect counts."""
    trucks = upkeep.inspectable_trucks(db, actor)
    return {
        "checklist": [{"item": k, "label": label} for k, label in upkeep.INSPECTION_ITEMS],
        "trucks": trucks,
    }


@router.post("/trucks/{truck_id}/inspections", response_model=InspectionResultOut,
             status_code=CREATED)
def submit_inspection(truck_id: UUID, body: InspectionIn, actor: Writer, db: DB):
    inspection, defects = upkeep.submit_inspection(db, actor, truck_id=truck_id,
                                                   **body.model_dump())
    truck_status = upkeep._truck(db, actor, truck_id).status
    db.commit()
    return {"inspection_id": inspection.id, "defects": len(defects), "truck_status": truck_status}


@router.post("/trucks/{truck_id}/defects", response_model=DefectOut, status_code=CREATED)
def report_defect(truck_id: UUID, body: DefectIn, actor: Writer, db: DB):
    defect = upkeep.report_defect(db, actor, truck_id=truck_id, **body.model_dump())
    truck_status = upkeep._truck(db, actor, truck_id).status
    db.commit()
    return {"id": defect.id, "truck_id": defect.truck_id, "description": defect.description,
            "severity": defect.severity, "truck_status": truck_status}


@router.post("/defects/{defect_id}/resolve", response_model=ResolvedOut)
def resolve_defect(defect_id: UUID, body: ResolveIn, actor: Writer, db: DB):
    resolution = upkeep.resolve_defect(db, actor, defect_id=defect_id, note=body.note)
    db.commit()
    return {"defect_id": resolution.defect_id, "resolved_at": resolution.created_at}


@router.post("/trucks/{truck_id}/maintenance", response_model=CreatedOut, status_code=CREATED)
def record_maintenance(truck_id: UUID, body: MaintenanceIn, actor: Writer, db: DB):
    row = upkeep.record_maintenance(db, actor, truck_id=truck_id, **body.model_dump())
    db.commit()
    return {"id": row.id}


@router.post("/trucks/{truck_id}/documents", response_model=CreatedOut, status_code=CREATED)
def record_document(truck_id: UUID, body: DocumentIn, actor: Writer, db: DB):
    row = upkeep.record_document(db, actor, truck_id=truck_id, **body.model_dump())
    db.commit()
    return {"id": row.id}


@router.get("/trucks/{truck_id}/upkeep", response_model=UpkeepOut)
def truck_upkeep(truck_id: UUID, actor: Reader, db: DB):
    return upkeep.truck_upkeep(db, actor, truck_id=truck_id)


@router.get("/fleet/reminders", response_model=list[ReminderOut])
def fleet_reminders(actor: Reader, db: DB,
                    within_days: int = Query(upkeep.DEFAULT_WINDOW_DAYS, ge=0,
                                             le=upkeep.MAX_WINDOW_DAYS)):
    return upkeep.reminders(db, actor, within_days=within_days)

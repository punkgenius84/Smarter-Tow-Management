"""Trucks, driver profiles, assignments and driver queues."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, status

from app import assignments as assign
from app import fleet, locations
from app.api.deps import DB, Reader, Writer
from app.api.schemas import (
    ActivateIn,
    AssignIn,
    AssignmentOut,
    DriverIn,
    DriverOut,
    DriverUpdateIn,
    DutyIn,
    In,
    JobOut,
    Out,
    QueueOrderIn,
    ReasonIn,
    TruckChangeIn,
    TruckIn,
    TruckOut,
    TruckStatusIn,
)

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["dispatch: fleet"])
CREATED = status.HTTP_201_CREATED


# ------------------------------------------------------------------ trucks and drivers


@router.get("/trucks", response_model=list[TruckOut])
def list_trucks(actor: Reader, db: DB, in_service_only: bool = False):
    return fleet.list_trucks(db, actor, in_service_only=in_service_only)


@router.post("/trucks", response_model=TruckOut, status_code=CREATED)
def create_truck(body: TruckIn, actor: Writer, db: DB):
    truck = fleet.create_truck(db, actor, **body.model_dump())
    db.commit()
    return truck


@router.post("/trucks/{truck_id}/status", response_model=TruckOut)
def set_truck_status(truck_id: UUID, body: TruckStatusIn, actor: Writer, db: DB):
    truck = fleet.set_truck_status(db, actor, truck_id=truck_id, **body.model_dump())
    db.commit()
    return truck


@router.get("/drivers", response_model=list[DriverOut])
def list_drivers(actor: Reader, db: DB, on_duty_only: bool = False):
    drivers = fleet.list_drivers(db, actor, on_duty_only=on_duty_only)
    return fleet.driver_response_rows(db, actor, drivers)


@router.post("/drivers", response_model=DriverOut, status_code=CREATED)
def create_driver(body: DriverIn, actor: Writer, db: DB):
    driver = fleet.create_driver_profile(db, actor, **body.model_dump())
    response = fleet.driver_response_rows(db, actor, [driver])[0]
    db.commit()
    return response


@router.patch("/drivers/{driver_id}", response_model=DriverOut)
def update_driver(driver_id: UUID, body: DriverUpdateIn, actor: Writer, db: DB):
    driver = fleet.update_driver_profile(
        db,
        actor,
        driver_id=driver_id,
        changes=body.model_dump(exclude_unset=True, exclude={"reason"}),
        reason=body.reason,
    )
    response = fleet.driver_response_rows(db, actor, [driver])[0]
    db.commit()
    return response


@router.post("/drivers/{driver_id}/duty", response_model=DriverOut)
def set_duty(driver_id: UUID, body: DutyIn, actor: Writer, db: DB):
    driver = fleet.set_duty_status(db, actor, driver_id=driver_id, status=body.status)
    response = fleet.driver_response_rows(db, actor, [driver])[0]
    db.commit()
    return response


@router.get("/drivers/{driver_id}/queue", response_model=list[AssignmentOut])
def driver_queue(driver_id: UUID, actor: Reader, db: DB):
    return assign.driver_queue(db, actor, driver_id=driver_id)


@router.put("/drivers/{driver_id}/queue", response_model=list[AssignmentOut])
def reorder_queue(driver_id: UUID, body: QueueOrderIn, actor: Writer, db: DB):
    queue = assign.reorder_queue(db, actor, driver_id=driver_id, assignment_ids=body.assignment_ids)
    db.commit()
    return queue


@router.get("/me/jobs", response_model=list[JobOut])
def my_jobs(actor: Reader, db: DB):
    """The signed-in driver's assigned jobs (active and queued)."""
    return assign.my_jobs(db, actor)


# ------------------------------------------------------------------ assignments


@router.get("/jobs/{job_id}/trucks/{truck_id}/suitability")
def truck_suitability(job_id: UUID, truck_id: UUID, actor: Reader, db: DB) -> dict:
    """Is this truck suitable for this job (``suitable`` / ``unsuitable`` / ``unknown``)?"""
    return assign.check_truck_for_job(db, actor, job_id=job_id, truck_id=truck_id).as_dict()


@router.get("/jobs/{job_id}/assignment", response_model=AssignmentOut | None)
def job_assignment(job_id: UUID, actor: Reader, db: DB):
    """Who has the call now (active or queued), or null. Office view (jobs.view_all)."""
    return assign.job_assignment(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/assignment", response_model=AssignmentOut, status_code=CREATED)
def assign_job(job_id: UUID, body: AssignIn, actor: Writer, db: DB):
    assignment = assign.assign_job(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return assignment


@router.post("/jobs/{job_id}/assignment/unassign", response_model=AssignmentOut)
def unassign_job(job_id: UUID, body: ReasonIn, actor: Writer, db: DB):
    assignment = assign.unassign_job(db, actor, job_id=job_id, reason=body.reason)
    db.commit()
    return assignment


@router.post("/jobs/{job_id}/assignment/truck", response_model=AssignmentOut)
def change_truck(job_id: UUID, body: TruckChangeIn, actor: Writer, db: DB):
    assignment = assign.change_assignment_truck(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return assignment


@router.post("/assignments/{assignment_id}/activate", response_model=AssignmentOut)
def activate(assignment_id: UUID, body: ActivateIn, actor: Writer, db: DB):
    assignment = assign.activate_assignment(
        db, actor, assignment_id=assignment_id, **body.model_dump()
    )
    db.commit()
    return assignment


# ------------------------------------------------------------------ live locations


class LocationIn(In):
    latitude: float
    longitude: float
    accuracy_m: float | None = None
    recorded_at: datetime


class LocationOut(Out):
    stored: bool


class LiveLocationOut(Out):
    driver_id: UUID
    display_name: str
    job_id: UUID
    job_number: int
    job_status: str
    latitude: float
    longitude: float
    accuracy_m: int | None
    recorded_at: datetime
    received_at: datetime


@router.post("/me/location", response_model=LocationOut)
def report_location(body: LocationIn, actor: Writer, db: DB):
    """A driver's own position while working an active job (sharing turned on in the app)."""
    _, stored = locations.report_location(db, actor, **body.model_dump())
    db.commit()
    return {"stored": stored}


@router.get("/fleet/locations", response_model=list[LiveLocationOut])
def live_locations(actor: Reader, db: DB):
    return locations.latest_locations(db, actor)

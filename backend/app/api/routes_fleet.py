"""Trucks, driver profiles, assignments and driver queues."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, status
from sqlalchemy import select

from app import assignments as assign
from app import fleet
from app.api.deps import DB, Reader, Writer
from app.models import CompanyMembership, User
from app.tenant import scope_to_company
from app.api.schemas import (
    ActivateIn,
    AssignIn,
    AssignmentOut,
    DriverIn,
    DriverOut,
    DutyIn,
    JobOut,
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
    if not drivers:
        return []
    membership_ids = [driver.membership_id for driver in drivers]
    names = dict(db.execute(
        scope_to_company(
            select(CompanyMembership.id, User.display_name)
            .join(User, User.id == CompanyMembership.user_id)
            .where(CompanyMembership.id.in_(membership_ids)),
            CompanyMembership,
            actor,
        )
    ).all())
    return [
        {
            "id": driver.id,
            "membership_id": driver.membership_id,
            "display_name": names[driver.membership_id],
            "license_class": driver.license_class,
            "license_expires_on": driver.license_expires_on,
            "can_operate_light": driver.can_operate_light,
            "can_operate_medium": driver.can_operate_medium,
            "can_operate_heavy": driver.can_operate_heavy,
            "duty_status": driver.duty_status,
        }
        for driver in drivers
    ]


@router.post("/drivers", response_model=DriverOut, status_code=CREATED)
def create_driver(body: DriverIn, actor: Writer, db: DB):
    driver = fleet.create_driver_profile(db, actor, **body.model_dump())
    db.commit()
    return driver


@router.post("/drivers/{driver_id}/duty", response_model=DriverOut)
def set_duty(driver_id: UUID, body: DutyIn, actor: Writer, db: DB):
    driver = fleet.set_duty_status(db, actor, driver_id=driver_id, status=body.status)
    db.commit()
    return driver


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

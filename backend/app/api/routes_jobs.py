"""Customers, jobs, vehicles, notes, lifecycle and history."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import Field

from app import call_import, data_import
from app import jobs as svc
from app.api.deps import DB, Reader, Writer
from app.api.schemas import (
    ContactIn,
    ContactOut,
    CustomerHistoryOut,
    CustomerIn,
    CustomerOut,
    EventOut,
    In,
    JobDetailsIn,
    JobIn,
    JobOut,
    LocateIn,
    LocateOut,
    NoteIn,
    StatusIn,
    VehicleIn,
    VehicleOut,
)
from app.customer_history import customer_history
from app.job_locate import locate_job

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["dispatch: jobs"])
CREATED = status.HTTP_201_CREATED


# ------------------------------------------------------------------ customers


class ImportFileIn(In):
    filename: str = Field(max_length=200)
    content_base64: str = Field(max_length=4_300_000)


class ImportPreviewIn(ImportFileIn):
    mapping: dict[str, int | None]


class ImportRunIn(ImportPreviewIn):
    file_sha256: str = Field(min_length=64, max_length=64)
    plan_sha256: str = Field(min_length=64, max_length=64)


class CallImportPreviewIn(ImportPreviewIn):
    source: str = Field(max_length=100)


class CallImportRunIn(CallImportPreviewIn):
    file_sha256: str = Field(min_length=64, max_length=64)
    plan_sha256: str = Field(min_length=64, max_length=64)


@router.post("/customers/import/read")
def import_read(body: ImportFileIn, actor: Writer, db: DB):
    """The file's columns and first rows, with a suggested mapping. Saves nothing."""
    result = data_import.read_file(db, actor, filename=body.filename,
                                   content_base64=body.content_base64)
    db.commit()  # the rate-limit count only
    return result


@router.post("/customers/import/preview")
def import_preview(body: ImportPreviewIn, actor: Writer, db: DB):
    """What each row would become. Saves nothing."""
    result = data_import.preview_import(db, actor, filename=body.filename,
                                        content_base64=body.content_base64, mapping=body.mapping)
    db.commit()  # the rate-limit count only
    return result


@router.post("/customers/import")
def import_run(body: ImportRunIn, actor: Writer, db: DB):
    result = data_import.run_import(db, actor, filename=body.filename,
                                    content_base64=body.content_base64, mapping=body.mapping,
                                    expected_sha256=body.file_sha256,
                                    expected_plan_sha256=body.plan_sha256)
    db.commit()
    return result


@router.post("/calls/import/read")
def calls_import_read(body: ImportFileIn, actor: Writer, db: DB):
    """Past calls: the file's columns and a suggested mapping. Saves nothing."""
    result = call_import.read_file(db, actor, filename=body.filename,
                                   content_base64=body.content_base64)
    db.commit()  # the rate-limit count only
    return result


@router.post("/calls/import/preview")
def calls_import_preview(body: CallImportPreviewIn, actor: Writer, db: DB):
    """What each past call would become. Saves nothing."""
    result = call_import.preview_import(db, actor, filename=body.filename,
                                        content_base64=body.content_base64, mapping=body.mapping,
                                        source=body.source)
    db.commit()  # the rate-limit count only
    return result


@router.post("/calls/import")
def calls_import_run(body: CallImportRunIn, actor: Writer, db: DB):
    result = call_import.run_import(db, actor, filename=body.filename,
                                    content_base64=body.content_base64, mapping=body.mapping,
                                    source=body.source, expected_sha256=body.file_sha256,
                                    expected_plan_sha256=body.plan_sha256)
    db.commit()
    return result


@router.get("/customers", response_model=list[CustomerOut])
def list_customers(
    actor: Reader, db: DB, search: str | None = None, limit: Annotated[int, Query(le=500)] = 100
):
    return svc.list_customers(db, actor, search=search, limit=limit)


@router.post("/customers", response_model=CustomerOut, status_code=CREATED)
def create_customer(body: CustomerIn, actor: Writer, db: DB):
    customer = svc.create_customer(
        db,
        actor,
        customer_type=body.customer_type,
        display_name=body.display_name,
        contacts=[c.model_dump() for c in body.contacts],
        idempotency_key=body.idempotency_key,
    )
    db.commit()
    return customer


@router.get("/customers/{customer_id}/history", response_model=CustomerHistoryOut)
def get_customer_history(
    customer_id: UUID, actor: Reader, db: DB, limit: Annotated[int, Query(ge=1, le=200)] = 100
):
    return customer_history(db, actor, customer_id=customer_id, limit=limit)


@router.get("/customers/{customer_id}/contacts", response_model=list[ContactOut])
def list_contacts(customer_id: UUID, actor: Reader, db: DB):
    return svc.list_customer_contacts(db, actor, customer_id=customer_id)


@router.post("/customers/{customer_id}/contacts", response_model=ContactOut, status_code=CREATED)
def add_contact(customer_id: UUID, body: ContactIn, actor: Writer, db: DB):
    contact = svc.add_customer_contact(db, actor, customer_id=customer_id, **body.model_dump())
    db.commit()
    return contact


# ------------------------------------------------------------------ jobs


@router.get("/jobs", response_model=list[JobOut])
def list_jobs(
    actor: Reader,
    db: DB,
    status_filter: Annotated[list[str] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(le=500)] = 100,
):
    return svc.list_jobs(db, actor, statuses=status_filter, limit=limit)


@router.post("/jobs", response_model=JobOut, status_code=CREATED)
def create_job(body: JobIn, actor: Writer, db: DB):
    fields = body.model_dump(exclude_none=True)
    job = svc.create_job(
        db,
        actor,
        source=fields.pop("source"),
        service_type=fields.pop("service_type"),
        pickup_address=fields.pop("pickup_address"),
        vehicle=fields.pop("vehicle", None),
        idempotency_key=fields.pop("idempotency_key", None),
        reported_at=fields.pop("reported_at", None),
        received_at=fields.pop("received_at", None),
        paper_ref=fields.pop("paper_ref", None),
        **fields,
    )
    db.commit()
    return job


@router.get("/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: UUID, actor: Reader, db: DB):
    return svc.get_job(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/locate", response_model=LocateOut)
def locate(job_id: UUID, body: LocateIn, actor: Writer, db: DB):
    # A POST with CSRF: it saves map points and spends an address lookup.
    result = locate_job(db, actor, job_id=job_id, expected_version=body.expected_version)
    db.commit()
    return result


@router.patch("/jobs/{job_id}", response_model=JobOut)
def update_job(job_id: UUID, body: JobDetailsIn, actor: Writer, db: DB):
    job = svc.update_job_details(
        db,
        actor,
        job_id=job_id,
        expected_version=body.expected_version,
        changes=body.changes,
        reason=body.reason,
        reprice=body.reprice,
    )
    db.commit()
    return job


@router.get("/jobs/{job_id}/vehicle", response_model=VehicleOut | None)
def get_vehicle(job_id: UUID, actor: Reader, db: DB):
    return svc.get_job_vehicle(db, actor, job_id=job_id)


@router.put("/jobs/{job_id}/vehicle", response_model=VehicleOut)
def set_vehicle(job_id: UUID, body: VehicleIn, actor: Writer, db: DB):
    vehicle = svc.set_job_vehicle(
        db,
        actor,
        job_id=job_id,
        expected_version=body.expected_version,
        vehicle=body.vehicle,
        reason=body.reason,
        reprice=body.reprice,
    )
    db.commit()
    return vehicle


@router.post("/jobs/{job_id}/notes", response_model=EventOut, status_code=CREATED)
def add_note(job_id: UUID, body: NoteIn, actor: Writer, db: DB):
    event = svc.add_job_note(
        db, actor, job_id=job_id, note=body.note, idempotency_key=body.idempotency_key
    )
    db.commit()
    return event


@router.post("/jobs/{job_id}/status", response_model=JobOut)
def change_status(job_id: UUID, body: StatusIn, actor: Writer, db: DB):
    job = svc.change_job_status(
        db,
        actor,
        job_id=job_id,
        expected_version=body.expected_version,
        to_status=body.to_status,
        reason=body.reason,
        idempotency_key=body.idempotency_key,
        reported_at=body.reported_at,
    )
    db.commit()
    return job


@router.get("/jobs/{job_id}/history", response_model=list[EventOut])
def history(job_id: UUID, actor: Reader, db: DB):
    return svc.job_history(db, actor, job_id=job_id)

"""Notice and letter records (Milestone 6 groundwork). Records only: no wording, deadlines
or mailing."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import Field

from app import notices
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["notices"])
CREATED = status.HTTP_201_CREATED


class RecipientOut(Out):
    party_id: UUID
    role: str
    name: str
    address_line1: str
    address_line2: str | None
    city: str
    state: str
    postal_code: str


class NoticeEventOut(Out):
    id: UUID
    kind: str
    happened_on: date | None
    tracking_number: str | None
    note: str | None
    recorded_by: str
    recorded_at: datetime


class NoticeOut(Out):
    id: UUID
    kind: str
    method: str
    subject: str
    reference: str | None
    status: str
    recipient: RecipientOut
    mailed_on: date | None
    tracking_number: str | None
    prepared_by: str
    prepared_at: datetime
    events: list[NoticeEventOut]


class JobNoticesOut(Out):
    job_id: UUID
    notices: list[NoticeOut]
    can_manage: bool


class NoticeIn(In):
    party_id: UUID
    kind: str = Field(max_length=20)
    method: str = Field(max_length=30)
    subject: str = Field(max_length=400)
    reference: str | None = Field(default=None, max_length=200)
    idempotency_key: str = Field(max_length=100)


class NoticeEventIn(In):
    kind: str = Field(max_length=20)
    happened_on: date | None = None
    tracking_number: str | None = Field(default=None, max_length=100)
    note: str | None = Field(default=None, max_length=2000)
    idempotency_key: str = Field(max_length=100)


@router.get("/jobs/{job_id}/notices", response_model=JobNoticesOut)
def job_notices(job_id: UUID, actor: Reader, db: DB):
    return notices.job_notices(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/notices", response_model=JobNoticesOut, status_code=CREATED)
def prepare_notice(job_id: UUID, body: NoticeIn, actor: Writer, db: DB):
    notices.prepare_notice(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return notices.job_notices(db, actor, job_id=job_id)


@router.post("/notices/{notice_id}/events", response_model=JobNoticesOut, status_code=CREATED)
def record_event(notice_id: UUID, body: NoticeEventIn, actor: Writer, db: DB):
    event = notices.record_notice_event(db, actor, notice_id=notice_id, **body.model_dump())
    db.commit()
    notice = notices._notice(db, actor, event.notice_id)
    return notices.job_notices(db, actor, job_id=notice.job_id)

"""Job photos and customer signatures (Milestone 3)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Response, status

from app import attachments as svc
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["driver: evidence"])


class AttachmentIn(In):
    kind: str
    content_type: str
    data_base64: str
    caption: str | None = None
    signer_name: str | None = None


class AttachmentOut(Out):
    id: UUID
    job_id: UUID
    kind: str
    content_type: str
    byte_size: int
    sha256: str
    caption: str | None
    job_status: str
    signer_name: str | None
    uploaded_by_user_id: UUID
    created_at: datetime


@router.post("/jobs/{job_id}/attachments", response_model=AttachmentOut,
             status_code=status.HTTP_201_CREATED)
def add_attachment(job_id: UUID, body: AttachmentIn, actor: Writer, db: DB):
    row = svc.add_attachment(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


@router.get("/jobs/{job_id}/attachments", response_model=list[AttachmentOut])
def list_attachments(job_id: UUID, actor: Reader, db: DB):
    return svc.list_attachments(db, actor, job_id=job_id)


@router.get("/jobs/{job_id}/attachments/{attachment_id}/content")
def attachment_content(job_id: UUID, attachment_id: UUID, actor: Reader, db: DB):
    row = svc.get_attachment(db, actor, job_id=job_id, attachment_id=attachment_id)
    return Response(
        content=row.data,
        media_type=row.content_type,  # one of the three validated image types
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )

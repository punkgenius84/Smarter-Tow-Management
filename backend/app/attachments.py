"""Job photos and customer signatures (Milestone 3).

Who may add evidence: dispatch staff (``jobs.dispatch``) on any company job, and a driver
(``jobs.update_status``) only on a job assigned to them; any other job is "not found",
exactly like the other field updates. Who may read it: anyone who can read the job.

Validation is by content, not by the declared type: the first bytes must be a JPEG, PNG or
WebP signature, and the declared type must match. The web app re-encodes photos to JPEG in
the browser before upload, which also drops embedded metadata such as location (EXIF).
Rows are append-only; corrections are a new photo with a caption, never an edit.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from app.authz import PermissionDenied, effective_permissions
from app.errors import NotFound
from app.field_models import MAX_ATTACHMENT_BYTES, JobAttachment
from app.jobs import JOBS_DISPATCH, JOBS_UPDATE_STATUS, JobError, _field_job, _readable_job
from app.models import AuditEvent
from app.tenant import TenantContext, scope_to_company

_SIGNATURES = {
    "image/jpeg": lambda b: b[:3] == b"\xff\xd8\xff",
    "image/png": lambda b: b[:8] == b"\x89PNG\r\n\x1a\n",
    "image/webp": lambda b: b[:4] == b"RIFF" and b[8:12] == b"WEBP",
}


class AttachmentNotFound(NotFound):
    """No such attachment on a job the actor can read."""


def decode_image(data_base64: str, content_type: str) -> bytes:
    """Base64 → bytes, checked against the size cap and the declared image type."""
    if content_type not in _SIGNATURES:
        raise JobError("Only JPEG, PNG and WebP images are accepted.")
    if not isinstance(data_base64, str) or len(data_base64) > (MAX_ATTACHMENT_BYTES * 4) // 3 + 8:
        raise JobError(f"Images must be at most {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    try:
        data = base64.b64decode(data_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise JobError("The image data isn't valid base64.") from exc
    if not data or len(data) > MAX_ATTACHMENT_BYTES:
        raise JobError(f"Images must be at most {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    if not _SIGNATURES[content_type](data):
        raise JobError("The file isn't the image type it claims to be.")
    return data


def _text(value: str | None, name: str, max_len: int, *, required: bool) -> str | None:
    cleaned = (value or "").strip()
    if not cleaned:
        if required:
            raise JobError(f"{name} is required.")
        return None
    if len(cleaned) > max_len:
        raise JobError(f"{name} is at most {max_len} characters.")
    return cleaned


def add_attachment(
    db: Session,
    actor: TenantContext,
    *,
    job_id: UUID,
    kind: str,
    content_type: str,
    data_base64: str,
    caption: str | None = None,
    signer_name: str | None = None,
) -> JobAttachment:
    granted = effective_permissions(db, actor)
    if JOBS_DISPATCH not in granted and JOBS_UPDATE_STATUS not in granted:
        raise PermissionDenied(f"Missing permission {JOBS_UPDATE_STATUS}.")
    if kind not in ("photo", "signature"):
        raise JobError("Attachment kind must be photo or signature.")
    job = _field_job(db, actor, job_id, granted)
    data = decode_image(data_base64, content_type)
    row = JobAttachment(
        company_id=actor.company_id,
        job_id=job.id,
        kind=kind,
        content_type=content_type,
        byte_size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        data=data,
        caption=_text(caption, "Caption", 500, required=False),
        job_status=job.status,
        signer_name=_text(signer_name, "Signer name", 160, required=kind == "signature")
        if kind == "signature" else None,
        uploaded_by_user_id=actor.user_id,
    )
    db.add(row)
    db.flush()
    db.add(AuditEvent(
        company_id=actor.company_id, actor_user_id=actor.user_id,
        action=f"job.{kind}_added", target_type="job", target_id=str(job.id),
        details={"attachment_id": str(row.id), "sha256": row.sha256, "bytes": row.byte_size,
                 "job_status": job.status},
    ))
    db.flush()
    return row


def list_attachments(db: Session, actor: TenantContext, *, job_id: UUID) -> list[JobAttachment]:
    job = _readable_job(db, actor, job_id)
    return list(db.scalars(scope_to_company(
        select(JobAttachment).where(JobAttachment.job_id == job.id)
        .order_by(JobAttachment.created_at, JobAttachment.id),
        JobAttachment, actor,
    )))


def get_attachment(
    db: Session, actor: TenantContext, *, job_id: UUID, attachment_id: UUID
) -> JobAttachment:
    job = _readable_job(db, actor, job_id)
    row = db.scalar(scope_to_company(
        select(JobAttachment).options(undefer(JobAttachment.data))
        .where(JobAttachment.id == attachment_id, JobAttachment.job_id == job.id),
        JobAttachment, actor,
    ))
    if row is None:
        raise AttachmentNotFound("Attachment not found on this job.")
    return row

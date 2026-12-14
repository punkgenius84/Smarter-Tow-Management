"""Job photos and customer signatures (Milestone 3).

Who may add evidence: dispatch staff (``jobs.dispatch``) on any company job, and a driver
(``jobs.update_status``) only on a job assigned to them; any other job is "not found",
exactly like the other field updates. Who may read it: anyone who can read the job.

Validation is by content, not by the declared type: the first bytes must be a JPEG, PNG or
WebP signature matching the declared type, and the server then **decodes the image with
Pillow, bounds its dimensions and re-encodes it without metadata** (``sanitize_image``), so
EXIF/GPS never reaches storage even from a client that skips the web app. Only the
re-encoded bytes are stored and hashed. The browser's own resize is just a size saving.
Rows are append-only; corrections are a new photo with a caption, never an edit.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from io import BytesIO
from uuid import UUID

from PIL import Image, ImageOps, UnidentifiedImageError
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
_PIL_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
MAX_EDGE_PX = 8000
MAX_PIXELS = 40_000_000  # ~40 MP: above any phone camera, far below a decompression bomb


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


def sanitize_image(data: bytes, content_type: str, *, kind: str) -> tuple[bytes, str]:
    """Decode with Pillow, bound the dimensions, and re-encode without any metadata.

    This is the privacy and safety control (the browser's resize is only a convenience):
    EXIF (including GPS), XMP, ICC and text chunks are not copied to the new image, the
    pixel count is checked before decoding, and only the re-encoded bytes are stored.
    Photos become JPEG; signatures become PNG (keeping transparency).
    """
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != _PIL_FORMATS[content_type]:
                raise JobError("The file isn't the image type it claims to be.")
            width, height = image.size
            if width < 1 or height < 1 or max(width, height) > MAX_EDGE_PX \
                    or width * height > MAX_PIXELS:
                raise JobError(
                    f"Images must be at most {MAX_EDGE_PX} pixels on a side "
                    f"and {MAX_PIXELS // 1_000_000} megapixels."
                )
            image.load()  # full decode: truncated or corrupt files fail here
            image = ImageOps.exif_transpose(image)  # keep the photo upright, then drop EXIF
            out = BytesIO()
            if kind == "signature":
                clean = image.convert("RGBA")
                clean.save(out, format="PNG", optimize=True)
                return out.getvalue(), "image/png"
            clean = image.convert("RGB")
            clean.save(out, format="JPEG", quality=85, optimize=True)
            return out.getvalue(), "image/jpeg"
    except JobError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError,
            SyntaxError) as exc:
        raise JobError("The image couldn't be read; it may be damaged.") from exc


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
    data, stored_type = sanitize_image(decode_image(data_base64, content_type), content_type,
                                       kind=kind)
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise JobError(f"Images must be at most {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB.")
    row = JobAttachment(
        company_id=actor.company_id,
        job_id=job.id,
        kind=kind,
        content_type=stored_type,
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

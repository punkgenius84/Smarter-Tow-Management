"""Driver field evidence (Milestone 3): job photos and customer signatures.

``job_attachments`` is append-only (trigger + ``db_roles.APPEND_ONLY_TABLES``): evidence is
never edited or deleted by the application. The image bytes live in the row (``bytea``) for
now, behind ``app.attachments`` so a blob-storage adapter can replace it without touching
callers; per-file size is capped and only JPEG, PNG and WebP are accepted.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

ATTACHMENT_KINDS = ("photo", "signature")
CONTENT_TYPES = ("image/jpeg", "image/png", "image/webp")
MAX_ATTACHMENT_BYTES = 8 * 1024 * 1024


class JobAttachment(Base):
    __tablename__ = "job_attachments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_job_attachments_job_company", ondelete="RESTRICT",
        ),
        CheckConstraint(
            "kind IN ('photo', 'signature')", name="ck_job_attachments_kind"
        ),
        CheckConstraint(
            "content_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="ck_job_attachments_content_type",
        ),
        CheckConstraint(
            f"byte_size > 0 AND byte_size <= {MAX_ATTACHMENT_BYTES} "
            "AND byte_size = octet_length(data)",
            name="ck_job_attachments_size",
        ),
        CheckConstraint("char_length(sha256) = 64", name="ck_job_attachments_sha256"),
        CheckConstraint(
            "(kind = 'signature') = (signer_name IS NOT NULL)",
            name="ck_job_attachments_signer_for_signatures",
        ),
        Index("ix_job_attachments_company_job", "company_id", "job_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True,
                                          default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    content_type: Mapped[str] = mapped_column(String(40), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)
    caption: Mapped[str | None] = mapped_column(String(500), nullable=True)
    job_status: Mapped[str] = mapped_column(String(30), nullable=False)
    signer_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    uploaded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # clock_timestamp(), not now(): several photos saved in one transaction keep their order.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("clock_timestamp()")
    )

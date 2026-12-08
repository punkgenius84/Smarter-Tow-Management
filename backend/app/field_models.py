"""Driver field data (Milestone 3): job photos, customer signatures and live locations.

``job_attachments`` is append-only (trigger + ``db_roles.APPEND_ONLY_TABLES``): evidence is
never edited or deleted by the application. The image bytes live in the row (``bytea``) for
now, behind ``app.attachments`` so a blob-storage adapter can replace it without touching
callers; per-file size is capped and only JPEG, PNG and WebP are accepted.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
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


LOCATION_RETENTION_DAYS = 30


class DriverLocation(Base):
    """A driver's reported position while working an active job (permission-based, browser).

    Positions are accepted only from the driver themselves, only while they hold an active
    assignment, and only after they turn sharing on in the app. Kept for
    ``LOCATION_RETENTION_DAYS`` (``app.locations.purge_old``), then deleted.
    """

    __tablename__ = "driver_locations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["driver_id", "company_id"], ["drivers.id", "drivers.company_id"],
            name="fk_driver_locations_driver_company", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_driver_locations_job_company", ondelete="CASCADE",
        ),
        CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_driver_locations_lat"),
        CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_driver_locations_lng"),
        CheckConstraint(
            "accuracy_m IS NULL OR (accuracy_m >= 0 AND accuracy_m <= 100000)",
            name="ck_driver_locations_accuracy",
        ),
        Index("ix_driver_locations_company_driver_time", "company_id", "driver_id", "received_at"),
        Index("ix_driver_locations_received_at", "received_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    driver_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    accuracy_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

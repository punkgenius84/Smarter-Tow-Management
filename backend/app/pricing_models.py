"""Pricing persistence for dispatch step 5a: schedules, snapshots, job price links.

- ``rate_schedule_versions``: a company's rate schedule, versioned. A **published** version
  is immutable (trigger); changing prices means publishing a new version. Each version
  lists the service types it covers, so a schedule is never applied to a service it
  doesn't name (e.g. a tow schedule is never used for a lockout).
- ``pricing_snapshots``: append-only (trigger + ``db_roles.APPEND_ONLY_TABLES``). Each row
  is a self-contained, hashed snapshot (``app.pricing.snapshot``) of what was sent or
  accepted: rules copied in full, so replaying reproduces the lines and totals exactly.
- ``job_price_links``: which snapshot is the job's estimate or accepted quote. A re-quote
  supersedes the previous accepted quote (kept for history); at most one is current.

All tenant-owned with composite ``(x_id, company_id)`` foreign keys (docs/PRICING_ENGINE.md
§10–§12, docs/DISPATCH.md §6).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ScheduleStatus(enum.StrEnum):
    DRAFT = "draft"
    PUBLISHED = "published"


class DocumentType(enum.StrEnum):
    ESTIMATE_SENT = "estimate_sent"
    QUOTE_ACCEPTED = "quote_accepted"


class PriceLinkRole(enum.StrEnum):
    ESTIMATE = "estimate"
    ACCEPTED_QUOTE = "accepted_quote"


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


def _company_id() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)


class RateScheduleVersion(Base):
    __tablename__ = "rate_schedule_versions"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_schedule_version_id_company"),
        UniqueConstraint(
            "company_id", "schedule_key", "version", name="uq_schedule_version_number"
        ),
        CheckConstraint(_in("status", ScheduleStatus), name="ck_schedule_status"),
        CheckConstraint("layer = 'company_base'", name="ck_schedule_layer"),
        CheckConstraint("currency = 'USD'", name="ck_schedule_currency"),
        CheckConstraint("version >= 1", name="ck_schedule_version_positive"),
        CheckConstraint("btrim(schedule_key) <> ''", name="ck_schedule_key_present"),
        CheckConstraint(
            "jsonb_typeof(service_types) = 'array' AND jsonb_array_length(service_types) > 0",
            name="ck_schedule_service_types",
        ),
        CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="ck_schedule_content_hash"),
        CheckConstraint(
            "(status = 'published') = (published_at IS NOT NULL)",
            name="ck_schedule_published_at",
        ),
        Index("ix_schedule_versions_lookup", "company_id", "status", "effective_from"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    schedule_key: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    layer: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'company_base'::character varying")
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, server_default=text("'USD'::character varying")
    )
    service_types: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    # {"rules": [...], "time_windows": [...]} in app.pricing.snapshot's encoding.
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = _now()
    published_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PricingSnapshot(Base):
    """Append-only: never updated or deleted."""

    __tablename__ = "pricing_snapshots"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_pricing_snapshot_id_company"),
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_snapshot_job_company",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["schedule_version_id", "company_id"],
            ["rate_schedule_versions.id", "rate_schedule_versions.company_id"],
            name="fk_snapshot_schedule_company",
            ondelete="RESTRICT",
        ),
        # Same-job lineage: a quote's source estimate belongs to the same job.
        UniqueConstraint("id", "company_id", "job_id", name="uq_pricing_snapshot_id_company_job"),
        ForeignKeyConstraint(
            ["source_snapshot_id", "company_id", "job_id"],
            ["pricing_snapshots.id", "pricing_snapshots.company_id", "pricing_snapshots.job_id"],
            name="fk_snapshot_source_same_job",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("document_type", DocumentType), name="ck_snapshot_document_type"),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="ck_snapshot_hash"),
        CheckConstraint("total_minor > 0", name="ck_snapshot_total_positive"),
        CheckConstraint("currency = 'USD'", name="ck_snapshot_currency"),
        CheckConstraint(
            "(document_type = 'quote_accepted') = (source_snapshot_id IS NOT NULL)",
            name="ck_snapshot_quote_has_source",
        ),
        Index("ix_pricing_snapshots_job", "job_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    schedule_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    # For an accepted quote: the sent estimate the customer accepted.
    source_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    document_type: Mapped[str] = mapped_column(String(20), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    engine_version: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    total_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = _now()


class JobPriceLink(Base):
    __tablename__ = "job_price_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_price_link_job_company",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "company_id", "job_id"],
            ["pricing_snapshots.id", "pricing_snapshots.company_id", "pricing_snapshots.job_id"],
            name="fk_price_link_snapshot_same_job",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("snapshot_id", name="uq_price_link_snapshot"),
        CheckConstraint(_in("role", PriceLinkRole), name="ck_price_link_role"),
        Index(
            "uq_price_link_current_quote",
            "job_id",
            unique=True,
            postgresql_where=text("role = 'accepted_quote' AND superseded_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    created_at: Mapped[datetime] = _now()
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

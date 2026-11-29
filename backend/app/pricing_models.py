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
- Step 5b: ``invoice_issued`` snapshots (at most one per job; must come from a same-job
  accepted quote on the same schedule version) and ``job_measurements``, append-only
  odometer readings and routing estimates whose sources are stored distinctly.

All tenant-owned with composite ``(x_id, company_id)`` foreign keys (docs/PRICING_ENGINE.md
§10–§12, docs/DISPATCH.md §6).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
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
    Numeric,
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
    INVOICE_ISSUED = "invoice_issued"  # step 5b


class PriceLinkRole(enum.StrEnum):
    ESTIMATE = "estimate"
    ACCEPTED_QUOTE = "accepted_quote"
    INVOICE = "invoice"  # step 5b


class MeasurementKind(enum.StrEnum):
    """Step 5b. Odometer readings and a routing estimate are different facts, kept apart."""

    ODOMETER_LOADED = "odometer_loaded"
    ODOMETER_AT_DEST = "odometer_at_dest"
    ROUTING_ESTIMATE = "routing_estimate"
    # Checkpoint 2 (owner decision 2026-11-29): actual add-on measurements for the invoice.
    DEADHEAD_MILES = "deadhead_miles"  # dispatcher; source dispatcher_entered/routing_estimate
    WINCH_FEET = "winch_feet"  # reported by the job's driver
    SKATES_DOLLIES = "skates_dollies"  # reported by the job's driver; 0 = not used, 1 = used


DRIVER_REPORTED_KINDS = (MeasurementKind.WINCH_FEET, MeasurementKind.SKATES_DOLLIES)


class ReportMethod(enum.StrEnum):
    """How a driver-reported measurement reached the system."""

    DRIVER_APP = "driver_app"  # the driver entered it against the job
    PHONE = "phone"  # dispatch entered what the driver said
    RADIO = "radio"
    IN_PERSON = "in_person"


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
            "(document_type IN ('quote_accepted', 'invoice_issued')) "
            "= (source_snapshot_id IS NOT NULL)",
            name="ck_snapshot_quote_has_source",
        ),
        Index("ix_pricing_snapshots_job", "job_id", "seq"),
        Index(
            "uq_snapshot_one_invoice_per_job",
            "job_id",
            unique=True,
            postgresql_where=text("document_type = 'invoice_issued'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    schedule_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    # Accepted quote: the sent estimate the customer accepted. Invoice: the accepted quote.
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


class JobMeasurement(Base):
    """A recorded measurement for a job (step 5b); append-only.

    Values are exact decimals (at most 3 places, never rounded). An odometer reading is
    the truck's odometer at ``LOADED`` or ``AT_DEST``; a routing estimate is loaded miles
    from a named routing source. Invoicing names which source it uses; one is never
    substituted for the other.

    One original per job and kind. An odometer reading can be **corrected** (owner decision,
    2026-11-29) only by a new row that supersedes it (``supersedes_id``, same job and kind,
    with a reason). Nothing is overwritten, and a reading can be superseded at most once,
    so the history is a single chain whose last row is the current value.
    """

    __tablename__ = "job_measurements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_measurement_job_company",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "company_id", name="uq_measurement_id_company"),
        Index(
            "uq_measurement_original_per_kind",
            "company_id",
            "job_id",
            "kind",
            unique=True,
            postgresql_where=text("supersedes_id IS NULL"),
        ),
        # Corrections: same job and kind as the reading they fix; no forks.
        UniqueConstraint("id", "company_id", "job_id", "kind", name="uq_measurement_lineage_key"),
        ForeignKeyConstraint(
            ["supersedes_id", "company_id", "job_id", "kind"],
            [
                "job_measurements.id",
                "job_measurements.company_id",
                "job_measurements.job_id",
                "job_measurements.kind",
            ],
            name="fk_measurement_supersedes_same_kind",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("supersedes_id", name="uq_measurement_superseded_once"),
        CheckConstraint(
            "(supersedes_id IS NULL) = (correction_reason IS NULL)",
            name="ck_measurement_correction_reason",
        ),
        CheckConstraint(
            "correction_reason IS NULL OR btrim(correction_reason) <> ''",
            name="ck_measurement_correction_reason_present",
        ),
        CheckConstraint(
            "supersedes_id IS NULL OR kind IN ('odometer_loaded', 'odometer_at_dest')",
            name="ck_measurement_correction_odometer_only",
        ),
        CheckConstraint(
            "(kind = 'deadhead_miles') = (source IS NOT NULL)", name="ck_measurement_source"
        ),
        CheckConstraint(
            "source IS NULL OR source IN ('dispatcher_entered', 'routing_estimate')",
            name="ck_measurement_source_values",
        ),
        CheckConstraint(
            "(kind IN ('winch_feet', 'skates_dollies')) = "
            "(reported_by_user_id IS NOT NULL AND report_method IS NOT NULL)",
            name="ck_measurement_driver_report",
        ),
        CheckConstraint(
            "report_method IS NULL OR " + _in("report_method", ReportMethod),
            name="ck_measurement_report_method",
        ),
        CheckConstraint(
            "(kind <> 'deadhead_miles' OR value <= 2000)"
            " AND (kind <> 'winch_feet' OR value <= 5000)"
            " AND (kind <> 'skates_dollies' OR value IN (0, 1))",
            name="ck_measurement_addon_values",
        ),
        CheckConstraint(_in("kind", MeasurementKind), name="ck_measurement_kind"),
        CheckConstraint(
            "value >= 0 AND value < 10000000 AND scale(value) <= 3", name="ck_measurement_value"
        ),
        CheckConstraint(
            "kind <> 'routing_estimate' OR value <= 2000", name="ck_measurement_routing_miles"
        ),
        CheckConstraint(
            "(kind = 'routing_estimate') = (provider IS NOT NULL)",
            name="ck_measurement_provider",
        ),
        CheckConstraint(
            "provider IS NULL OR btrim(provider) <> ''", name="ck_measurement_provider_present"
        ),
        CheckConstraint(
            "on_behalf_reason IS NULL OR btrim(on_behalf_reason) <> ''",
            name="ck_measurement_reason_present",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    value: Mapped[Decimal] = mapped_column(Numeric(), nullable=False)
    # Routing estimates only: the named routing source (e.g. the tool the miles came from).
    provider: Mapped[str | None] = mapped_column(String(80))
    # Set when someone other than the job's active driver recorded it.
    on_behalf_reason: Mapped[str | None] = mapped_column(String(500))
    recorded_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    recorded_at: Mapped[datetime] = _now()
    # Device time for late/offline uploads; stored as-is, never used for ordering or pricing.
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Deadhead only: where the miles came from (dispatcher_entered / routing_estimate).
    source: Mapped[str | None] = mapped_column(String(30))
    # Driver-reported kinds: the driver who reported it, and how. ``recorded_by_user_id`` is
    # whoever entered it (the driver in the app, or a dispatcher relaying the driver).
    reported_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    report_method: Mapped[str | None] = mapped_column(String(20))
    # A correction: the reading this row replaces, and why (supervisor/owner only).
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    correction_reason: Mapped[str | None] = mapped_column(String(500))


class PriceApprovalPin(Base):
    """A manager's or owner's personal price-approval PIN (owner requirement, 2026-11-29).

    One per membership, never shared. Only an Argon2 hash is stored (``pwdlib``, the same
    hasher as account passwords). Throttling lives in ``auth_rate_limits``; changes and
    revocations are recorded in ``audit_events``.
    """

    __tablename__ = "price_approval_pins"
    __table_args__ = (
        ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_approval_pin_membership_company",
            ondelete="CASCADE",
        ),
        UniqueConstraint("membership_id", name="uq_approval_pin_membership"),
        CheckConstraint("left(pin_hash, 1) = '$'", name="ck_approval_pin_is_a_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    membership_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    pin_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    set_at: Mapped[datetime] = _now()

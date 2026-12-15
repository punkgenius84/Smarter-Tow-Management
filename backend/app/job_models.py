"""Dispatch persistence: customers, jobs, job vehicles, job history (docs/DISPATCH.md §2, step 2).

Every table is tenant-owned (``company_id NOT NULL``) and every cross-table reference is a
composite ``(x_id, company_id)`` foreign key, so PostgreSQL rejects a job that points at
another company's customer, or a vehicle/event attached to another company's job.

``job_events`` is the append-only job history: a trigger rejects UPDATE/DELETE and the
runtime role only gets SELECT/INSERT (``app.db_roles.APPEND_ONLY_TABLES``). Status
transitions (step 3), assignments (step 4) and pricing links (step 5) build on these
tables; this module only defines the columns they need (``status``, ``held_from_status``,
``version``).
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class CustomerType(enum.StrEnum):
    INDIVIDUAL = "individual"
    COMMERCIAL = "commercial"
    AGENCY = "agency"
    MOTOR_CLUB = "motor_club"


class ContactKind(enum.StrEnum):
    PHONE = "phone"
    EMAIL = "email"


class JobSource(enum.StrEnum):
    PHONE = "phone"
    WALK_IN = "walk_in"
    POLICE = "police"
    MOTOR_CLUB = "motor_club"
    COMMERCIAL = "commercial"
    WEB = "web"


class ServiceType(enum.StrEnum):
    TOW = "tow"
    TRANSPORT = "transport"
    ACCIDENT_RECOVERY = "accident_recovery"
    JUMP_START = "jump_start"
    LOCKOUT = "lockout"
    TIRE_CHANGE = "tire_change"
    FUEL_DELIVERY = "fuel_delivery"
    WINCH_OUT = "winch_out"


# Services whose profile moves a vehicle (LOADED → … → AT_DEST); see DISPATCH.md §3.
TOWING_SERVICES = frozenset({ServiceType.TOW, ServiceType.TRANSPORT, ServiceType.ACCIDENT_RECOVERY})


class TowAuthority(enum.StrEnum):
    CONSENT = "consent"
    PRIVATE_PROPERTY_NONCONSENT = "private_property_nonconsent"
    LAW_ENFORCEMENT = "law_enforcement"
    ROTATION = "rotation"


class Urgency(enum.StrEnum):
    STANDARD = "standard"
    URGENT = "urgent"


class JobStatus(enum.StrEnum):
    NEW = "new"
    QUOTED = "quoted"
    DISPATCHED = "dispatched"
    ACCEPTED = "accepted"
    EN_ROUTE = "en_route"
    ON_SCENE = "on_scene"
    LOADED = "loaded"
    EN_ROUTE_TO_DEST = "en_route_to_dest"
    AT_DEST = "at_dest"
    COMPLETED = "completed"
    ON_HOLD = "on_hold"
    CANCELLED = "cancelled"
    UNABLE_TO_SERVICE = "unable_to_service"


TERMINAL_STATUSES = frozenset(
    {JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.UNABLE_TO_SERVICE}
)


class VehicleClass(enum.StrEnum):
    """Weight class of the vehicle being serviced (dispatcher-recorded; never guessed)."""

    LIGHT = "light"
    MEDIUM = "medium"
    HEAVY = "heavy"


class AssignmentState(enum.StrEnum):
    QUEUED = "queued"
    ACTIVE = "active"
    ENDED = "ended"


class AssignmentEndReason(enum.StrEnum):
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNABLE_TO_SERVICE = "unable_to_service"
    DECLINED = "declined"
    RETURNED = "returned"  # dispatcher returned the job to the queue
    UNASSIGNED = "unassigned"  # removed before dispatch


class JobEventType(enum.StrEnum):
    JOB_CREATED = "job_created"
    DETAILS_CORRECTED = "details_corrected"
    VEHICLE_ADDED = "vehicle_added"
    VEHICLE_CORRECTED = "vehicle_corrected"
    NOTE_ADDED = "note_added"
    STATUS_CHANGED = "status_changed"  # step 3
    ASSIGNMENT_CHANGED = "assignment_changed"  # step 4
    ESTIMATE_SENT = "estimate_sent"  # step 5a
    QUOTE_ACCEPTED = "quote_accepted"  # step 5a
    MEASUREMENT_RECORDED = "measurement_recorded"  # step 5b
    INVOICE_ISSUED = "invoice_issued"  # step 5b
    MEASUREMENT_CORRECTED = "measurement_corrected"  # 5b follow-up


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


def _company_id() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=text("now()"), nullable=False)


def _coordinate_checks(prefix: str) -> tuple[CheckConstraint, ...]:
    lat, lng = f"{prefix}_lat", f"{prefix}_lng"
    return (
        CheckConstraint(f"({lat} IS NULL) = ({lng} IS NULL)", name=f"ck_job_{prefix}_latlng_pair"),
        CheckConstraint(f"{lat} IS NULL OR {lat} BETWEEN -90 AND 90", name=f"ck_job_{prefix}_lat"),
        CheckConstraint(
            f"{lng} IS NULL OR {lng} BETWEEN -180 AND 180", name=f"ck_job_{prefix}_lng"
        ),
    )


# ------------------------------------------------------------------ customers


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_customer_id_company"),
        # Idempotent creates (ADR-0008 contract): one key per company, bound to a request hash.
        UniqueConstraint("company_id", "idempotency_key", name="uq_customer_idempotency"),
        CheckConstraint(_in("customer_type", CustomerType), name="ck_customer_type"),
        CheckConstraint("btrim(display_name) <> ''", name="ck_customer_name_present"),
        CheckConstraint(
            "(idempotency_key IS NULL) = (request_hash IS NULL)",
            name="ck_customer_key_has_hash",
        ),
        CheckConstraint(
            "request_hash IS NULL OR request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_customer_request_hash",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    customer_type: Mapped[str] = mapped_column(String(20), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    idempotency_key: Mapped[str | None] = mapped_column(String(80))
    request_hash: Mapped[str | None] = mapped_column(String(64))


class CustomerContact(Base):
    __tablename__ = "customer_contacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["customer_id", "company_id"],
            ["customers.id", "customers.company_id"],
            name="fk_contact_customer_company",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "company_id", "customer_id", "kind", "value", name="uq_contact_customer_value"
        ),
        CheckConstraint(_in("kind", ContactKind), name="ck_contact_kind"),
        # Stored normalized: E.164 phones, lower-cased trimmed emails.
        CheckConstraint(
            "kind <> 'phone' OR value ~ '^\\+[1-9][0-9]{6,14}$'", name="ck_contact_phone_e164"
        ),
        CheckConstraint(
            "kind <> 'email' OR (value = lower(btrim(value)) AND value LIKE '_%@_%')",
            name="ck_contact_email_normalized",
        ),
        CheckConstraint(
            "kind = 'phone' OR NOT sms_consent", name="ck_contact_sms_consent_phone_only"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    customer_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    value: Mapped[str] = mapped_column(String(254), nullable=False)
    label: Mapped[str | None] = mapped_column(String(40))
    # Recorded only; SMS sending and consent workflows are Milestone 6.
    sms_consent: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = _created_at()


# ------------------------------------------------------------------ jobs


class CompanyJobCounter(Base):
    """Per-company job numbers (1, 2, 3, ...) allocated under this row's lock."""

    __tablename__ = "company_job_counters"
    __table_args__ = (CheckConstraint("next_number >= 1", name="ck_job_counter_positive"),)

    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True
    )
    next_number: Mapped[int] = mapped_column(Integer, nullable=False)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_job_id_company"),
        UniqueConstraint("company_id", "number", name="uq_job_company_number"),
        ForeignKeyConstraint(
            ["customer_id", "company_id"],
            ["customers.id", "customers.company_id"],
            name="fk_job_customer_company",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["billing_customer_id", "company_id"],
            ["customers.id", "customers.company_id"],
            name="fk_job_billing_customer_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint("number >= 1", name="ck_job_number_positive"),
        CheckConstraint("version >= 1", name="ck_job_version_positive"),
        CheckConstraint(_in("source", JobSource), name="ck_job_source"),
        CheckConstraint(_in("service_type", ServiceType), name="ck_job_service_type"),
        CheckConstraint(
            "tow_authority IS NULL OR " + _in("tow_authority", TowAuthority),
            name="ck_job_tow_authority",
        ),
        CheckConstraint(
            f"tow_authority IS NOT NULL OR service_type NOT IN "
            f"({', '.join(repr(s.value) for s in sorted(TOWING_SERVICES))})",
            name="ck_job_tow_authority_required",
        ),
        CheckConstraint(_in("urgency", Urgency), name="ck_job_urgency"),
        CheckConstraint(_in("status", JobStatus), name="ck_job_status"),
        # ON_HOLD remembers exactly what it paused (DISPATCH.md §3).
        CheckConstraint(
            "(status = 'on_hold') = (held_from_status IS NOT NULL)",
            name="ck_job_held_from_iff_on_hold",
        ),
        CheckConstraint(
            "held_from_status IS NULL OR held_from_status NOT IN "
            "('on_hold', 'completed', 'cancelled', 'unable_to_service')",
            name="ck_job_held_from_resumable",
        ),
        CheckConstraint(
            "held_from_status IS NULL OR " + _in("held_from_status", JobStatus),
            name="ck_job_held_from_status",
        ),
        CheckConstraint("btrim(pickup_address) <> ''", name="ck_job_pickup_present"),
        *_coordinate_checks("pickup"),
        *_coordinate_checks("destination"),
        # Paper back-entry (issue #55): a run-sheet call is entered at most once per company,
        # and a received time can only be in the past relative to entry (small clock skew).
        UniqueConstraint("company_id", "paper_ref", name="uq_job_paper_ref"),
        CheckConstraint(
            "paper_ref IS NULL OR btrim(paper_ref) <> ''", name="ck_job_paper_ref_present"
        ),
        CheckConstraint(
            "received_at <= created_at + interval '5 minutes'", name="ck_job_received_not_future"
        ),
        Index("ix_jobs_company_status", "company_id", "status"),
        Index("ix_jobs_company_received", "company_id", "received_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    service_type: Mapped[str] = mapped_column(String(30), nullable=False)
    tow_authority: Mapped[str | None] = mapped_column(String(40))
    urgency: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'standard'::character varying")
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default=text("'new'::character varying")
    )
    held_from_status: Mapped[str | None] = mapped_column(String(30))
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    billing_customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    pickup_address: Mapped[str] = mapped_column(Text, nullable=False)
    pickup_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    pickup_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    pickup_notes: Mapped[str | None] = mapped_column(Text)
    destination_address: Mapped[str | None] = mapped_column(Text)
    destination_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    destination_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    destination_notes: Mapped[str | None] = mapped_column(Text)
    requested_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _created_at()
    # When the company received the call. Equal to ``created_at`` for live intake; earlier
    # for a call taken on the paper run sheet during an outage and entered afterwards.
    # ``created_at`` always stays the server's entry time. Neither is ever edited.
    received_at: Mapped[datetime] = _created_at()
    # The run-sheet reference of a back-entered paper call (e.g. "2026-12-01 A-07").
    paper_ref: Mapped[str | None] = mapped_column(String(40))


class JobVehicle(Base):
    """The vehicle as recorded on this job (one per job in the MVP)."""

    __tablename__ = "job_vehicles"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_job_vehicle_job_company",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("job_id", name="uq_job_vehicle_job"),
        CheckConstraint("vin IS NULL OR vin ~ '^[A-HJ-NPR-Z0-9]{17}$'", name="ck_job_vehicle_vin"),
        CheckConstraint(
            "model_year IS NULL OR model_year BETWEEN 1900 AND 2100", name="ck_job_vehicle_year"
        ),
        CheckConstraint(
            "plate_state IS NULL OR plate_state ~ '^[A-Z]{2}$'", name="ck_job_vehicle_plate_state"
        ),
        CheckConstraint(
            "vin IS NOT NULL OR NOT vin_check_digit_overridden",
            name="ck_job_vehicle_override_needs_vin",
        ),
        CheckConstraint(
            "vehicle_class IS NULL OR " + _in("vehicle_class", VehicleClass),
            name="ck_job_vehicle_class",
        ),
        CheckConstraint(
            "weight_lbs IS NULL OR weight_lbs BETWEEN 1 AND 200000",
            name="ck_job_vehicle_weight",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    vin: Mapped[str | None] = mapped_column(String(17))
    # True when a VIN that fails the North American check digit was accepted on purpose.
    vin_check_digit_overridden: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    model_year: Mapped[int | None] = mapped_column(SmallInteger)
    make: Mapped[str | None] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(60))
    color: Mapped[str | None] = mapped_column(String(30))
    plate: Mapped[str | None] = mapped_column(String(12))
    plate_state: Mapped[str | None] = mapped_column(String(2))
    drivable: Mapped[bool | None] = mapped_column(Boolean)
    keys_present: Mapped[bool | None] = mapped_column(Boolean)
    condition_notes: Mapped[str | None] = mapped_column(Text)
    # Suitability inputs (DISPATCH.md §4), recorded by the dispatcher; NULL means unknown.
    vehicle_class: Mapped[str | None] = mapped_column(String(10))
    weight_lbs: Mapped[int | None] = mapped_column(Integer)
    low_clearance: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = _created_at()


class JobAssignment(Base):
    """Driver (+ truck) on a job: queued → active → ended (DISPATCH.md §4.1).

    PostgreSQL guarantees at most one *active* assignment per job, per truck and per
    driver, and at most one non-ended assignment per job (partial unique indexes).
    """

    __tablename__ = "job_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_assignment_job_company",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["driver_id", "company_id"],
            ["drivers.id", "drivers.company_id"],
            name="fk_assignment_driver_company",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["truck_id", "company_id"],
            ["trucks.id", "trucks.company_id"],
            name="fk_assignment_truck_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("state", AssignmentState), name="ck_assignment_state"),
        CheckConstraint(
            "end_reason IS NULL OR " + _in("end_reason", AssignmentEndReason),
            name="ck_assignment_end_reason",
        ),
        CheckConstraint(
            "(state = 'ended') = (ended_at IS NOT NULL AND end_reason IS NOT NULL)",
            name="ck_assignment_ended_fields",
        ),
        CheckConstraint(
            "state <> 'active' OR (truck_id IS NOT NULL AND activated_at IS NOT NULL)",
            name="ck_assignment_active_has_truck",
        ),
        CheckConstraint(
            "(state = 'queued') = (queue_position IS NOT NULL)",
            name="ck_assignment_queue_position",
        ),
        Index(
            "uq_assignment_active_job",
            "job_id",
            unique=True,
            postgresql_where=text("state = 'active'"),
        ),
        Index(
            "uq_assignment_active_truck",
            "truck_id",
            unique=True,
            postgresql_where=text("state = 'active'"),
        ),
        Index(
            "uq_assignment_active_driver",
            "driver_id",
            unique=True,
            postgresql_where=text("state = 'active'"),
        ),
        Index(
            "uq_assignment_live_job",
            "job_id",
            unique=True,
            postgresql_where=text("state <> 'ended'"),
        ),
        Index("ix_assignment_driver_queue", "driver_id", "state", "queue_position"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    driver_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    truck_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    queue_position: Mapped[int | None] = mapped_column(Integer)
    # Set when a dispatcher accepted an unknown/unsuitable truck on purpose (§4).
    suitability_override_reason: Mapped[str | None] = mapped_column(Text)
    assigned_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    assigned_at: Mapped[datetime] = _created_at()
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(String(20))


class JobEvent(Base):
    """Append-only job history. Never updated or deleted (trigger + privileges)."""

    __tablename__ = "job_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_job_event_job_company",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "idempotency_key", name="uq_job_event_idempotency"),
        CheckConstraint(_in("event_type", JobEventType), name="ck_job_event_type"),
        CheckConstraint(
            "(idempotency_key IS NULL) = (request_hash IS NULL)",
            name="ck_job_event_key_has_hash",
        ),
        CheckConstraint(
            "request_hash IS NULL OR request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_job_event_request_hash",
        ),
        Index("ix_job_events_job_seq", "job_id", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # Monotonic insertion order; occurred_at can tie within one transaction.
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    company_id: Mapped[uuid.UUID] = _company_id()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(30))
    to_status: Mapped[str | None] = mapped_column(String(30))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    occurred_at: Mapped[datetime] = _created_at()
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str | None] = mapped_column(String(80))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


# ------------------------------------------------------------------ imported history


MAX_IMPORTED_MINOR = 1_000_000_000  # $10 million: well past any one tow


class ImportedCall(Base):
    """A past call brought over from another system's export (owner request, 2026-12-15).

    History only: it never enters the dispatch board, the job state machine or the invoice
    and payment ledger. Truck, driver and vehicle stay as the old system wrote them, and the
    money columns are what the old system said, shown apart from this company's own invoices.
    ``dedupe_key`` (from the source system plus the call number, or plus the row's details)
    makes importing the same call twice a no-op without colliding across systems.
    """

    __tablename__ = "imported_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["customer_id", "company_id"],
            ["customers.id", "customers.company_id"],
            name="fk_imported_call_customer_company",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("company_id", "dedupe_key", name="uq_imported_call_dedupe"),
        CheckConstraint("dedupe_key ~ '^[0-9a-f]{64}$'", name="ck_imported_call_dedupe_key"),
        CheckConstraint("btrim(source_system) <> ''", name="ck_imported_call_source"),
        CheckConstraint("file_sha256 ~ '^[0-9a-f]{64}$'", name="ck_imported_call_file_sha"),
        CheckConstraint(
            f"total_minor IS NULL OR total_minor BETWEEN 0 AND {MAX_IMPORTED_MINOR}",
            name="ck_imported_call_total",
        ),
        CheckConstraint(
            f"paid_minor IS NULL OR paid_minor BETWEEN 0 AND {MAX_IMPORTED_MINOR}",
            name="ck_imported_call_paid",
        ),
        Index("ix_imported_calls_customer", "company_id", "customer_id", "call_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_id()
    customer_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    # The system the file came from, as the importer named it (part of the dedupe key).
    source_system: Mapped[str] = mapped_column(String(40), nullable=False)
    call_ref: Mapped[str | None] = mapped_column(String(60))
    call_date: Mapped[date] = mapped_column(Date, nullable=False)
    service: Mapped[str | None] = mapped_column(String(80))
    pickup: Mapped[str | None] = mapped_column(String(300))
    destination: Mapped[str | None] = mapped_column(String(300))
    vehicle: Mapped[str | None] = mapped_column(String(200))
    plate: Mapped[str | None] = mapped_column(String(20))
    vin: Mapped[str | None] = mapped_column(String(17))
    truck: Mapped[str | None] = mapped_column(String(80))
    driver: Mapped[str | None] = mapped_column(String(120))
    reason: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str | None] = mapped_column(String(60))
    total_minor: Mapped[int | None] = mapped_column(BigInteger)
    paid_minor: Mapped[int | None] = mapped_column(BigInteger)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    imported_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()

"""Impound custody (Milestone 5) and parties on a call (issue #67).

All three tables are append-only (trigger + runtime grants). Current state is derived:

- ``impound_records``: one per job, the intake facts and a snapshot of the vehicle as
  recorded on the job at intake. Never edited.
- ``impound_events``: what happened afterwards (moved, hold placed, hold lifted, note,
  released). A hold is active until a ``hold_lifted`` event names it; a vehicle is in custody
  until its single ``released`` event.
- ``job_parties``: owner, lienholder, insurer or other party on the call, with a postal
  address and where the information came from. A change is a new row that supersedes the old
  one (``supersedes_id``, unique, so there are no forks); a removal is a superseding row with
  ``withdrawn = true``. Milestone 6 letters may go only to current parties with an address.

No legal rule is encoded here: hold kinds and release checks are operational records, and the
custody day count shown to staff is informational, never a storage charge.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class ImpoundEventKind(enum.StrEnum):
    MOVED = "moved"
    HOLD_PLACED = "hold_placed"
    HOLD_LIFTED = "hold_lifted"
    NOTE = "note"
    RELEASED = "released"


class HoldKind(enum.StrEnum):
    LAW_ENFORCEMENT = "law_enforcement"
    INSURANCE = "insurance"
    OWNER_DISPUTE = "owner_dispute"
    UNPAID = "unpaid"
    OTHER = "other"


class PartyRole(enum.StrEnum):
    OWNER = "owner"
    LIENHOLDER = "lienholder"
    INSURER = "insurer"
    OTHER = "other"


class ReleasedToRole(enum.StrEnum):
    OWNER = "owner"
    AGENT = "agent"
    LIENHOLDER = "lienholder"
    INSURER = "insurer"
    OTHER = "other"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _company() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )


def _user() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )


def _created() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )


class ImpoundRecord(Base):
    __tablename__ = "impound_records"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_impound_record_id_company"),
        UniqueConstraint("company_id", "job_id", name="uq_impound_record_job"),
        ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_impound_records_job_company", ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(location) <> ''", name="ck_impound_record_location"),
        CheckConstraint("jsonb_typeof(vehicle) = 'object'", name="ck_impound_record_vehicle"),
        Index("ix_impound_records_company_intake", "company_id", "intake_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = _company()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    vehicle: Mapped[dict] = mapped_column(JSONB, nullable=False)
    location: Mapped[str] = mapped_column(String(80), nullable=False)
    condition_notes: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    keys_present: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    intake_by_user_id: Mapped[uuid.UUID] = _user()
    intake_at: Mapped[datetime] = _created()


class ImpoundEvent(Base):
    __tablename__ = "impound_events"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_impound_event_id_company"),
        ForeignKeyConstraint(
            ["impound_id", "company_id"], ["impound_records.id", "impound_records.company_id"],
            name="fk_impound_events_record_company", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lifts_hold_id", "company_id"], ["impound_events.id", "impound_events.company_id"],
            name="fk_impound_events_lifted_hold_company", ondelete="RESTRICT",
        ),
        UniqueConstraint("lifts_hold_id", name="uq_impound_event_hold_lifted_once"),
        CheckConstraint(_in("kind", ImpoundEventKind), name="ck_impound_event_kind"),
        CheckConstraint(
            "(kind = 'hold_lifted') = (lifts_hold_id IS NOT NULL)",
            name="ck_impound_event_lift_names_hold",
        ),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="ck_impound_event_details"),
        Index("ix_impound_events_record", "company_id", "impound_id", "created_at"),
        Index(
            "uq_impound_event_released_once", "impound_id", unique=True,
            postgresql_where=text("kind = 'released'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = _company()
    impound_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    lifts_hold_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False)
    actor_user_id: Mapped[uuid.UUID] = _user()
    created_at: Mapped[datetime] = _created()


class JobParty(Base):
    __tablename__ = "job_parties"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_job_party_id_company"),
        # Lets a notice name a party on its own job (Milestone 6 groundwork).
        UniqueConstraint("id", "company_id", "job_id", name="uq_job_party_id_job"),
        UniqueConstraint("supersedes_id", name="uq_job_party_supersedes_once"),
        ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_job_parties_job_company", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["supersedes_id", "company_id"], ["job_parties.id", "job_parties.company_id"],
            name="fk_job_parties_supersedes_company", ondelete="RESTRICT",
        ),
        CheckConstraint(_in("role", PartyRole), name="ck_job_party_role"),
        CheckConstraint("btrim(name) <> ''", name="ck_job_party_name"),
        CheckConstraint("btrim(source) <> ''", name="ck_job_party_source"),
        CheckConstraint(
            "withdrawn = false OR supersedes_id IS NOT NULL",
            name="ck_job_party_withdrawal_supersedes",
        ),
        CheckConstraint(
            "supersedes_id IS NULL OR (change_reason IS NOT NULL AND btrim(change_reason) <> '')",
            name="ck_job_party_change_reason",
        ),
        CheckConstraint(
            "(address_line1 IS NULL) = (city IS NULL) AND (city IS NULL) = (state IS NULL) "
            "AND (state IS NULL) = (postal_code IS NULL)",
            name="ck_job_party_address_complete",
        ),
        CheckConstraint(
            "state IS NULL OR state ~ '^[A-Z]{2}$'", name="ck_job_party_state"
        ),
        CheckConstraint(
            "postal_code IS NULL OR postal_code ~ '^[0-9]{5}(-[0-9]{4})?$'",
            name="ck_job_party_postal_code",
        ),
        Index("ix_job_parties_job", "company_id", "job_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = _company()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    withdrawn: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    change_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    address_line1: Mapped[str | None] = mapped_column(String(160), nullable=True)
    address_line2: Mapped[str | None] = mapped_column(String(160), nullable=True)
    city: Mapped[str | None] = mapped_column(String(80), nullable=True)
    state: Mapped[str | None] = mapped_column(String(2), nullable=True)
    postal_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    source: Mapped[str] = mapped_column(String(200), nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID] = _user()
    created_at: Mapped[datetime] = _created()

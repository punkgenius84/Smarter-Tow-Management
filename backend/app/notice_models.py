"""Notice and letter records (Milestone 6 groundwork).

Both tables are append-only (trigger + runtime grants). This is a record of what staff
prepared and what happened to it, nothing more:

- ``notice_records``: one notice or letter to one party on the call. The recipient's name
  and mailing address are copied from the party entry at the time, so a later correction to
  the party never rewrites where a letter actually went.
- ``notice_events``: what happened afterwards (mailed, delivered, returned, cancelled, note).
  A notice is mailed at most once and ends at most once (delivered, returned or cancelled);
  partial unique indexes enforce that even under a race.

Deliberately absent: letter wording, legal deadlines, auction or lien eligibility, any
mailing provider, address lookup or sending. Status is derived from the events.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class NoticeKind(enum.StrEnum):
    NOTICE = "notice"
    LETTER = "letter"


class NoticeMethod(enum.StrEnum):
    CERTIFIED_MAIL = "certified_mail"
    FIRST_CLASS_MAIL = "first_class_mail"
    HAND_DELIVERED = "hand_delivered"
    OTHER = "other"


class NoticeEventKind(enum.StrEnum):
    MAILED = "mailed"
    DELIVERED = "delivered"
    RETURNED = "returned"
    CANCELLED = "cancelled"
    NOTE = "note"


TERMINAL_EVENTS = (NoticeEventKind.DELIVERED, NoticeEventKind.RETURNED, NoticeEventKind.CANCELLED)
DATED_EVENTS = (NoticeEventKind.MAILED, NoticeEventKind.DELIVERED, NoticeEventKind.RETURNED)
REASON_EVENTS = (NoticeEventKind.RETURNED, NoticeEventKind.CANCELLED, NoticeEventKind.NOTE)


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _seq() -> Mapped[int]:
    return mapped_column(BigInteger, Identity(always=True), nullable=False)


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


class NoticeRecord(Base):
    __tablename__ = "notice_records"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_notice_record_id_company"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_notice_record_idempotency"),
        ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_notice_records_job_company", ondelete="RESTRICT",
        ),
        # The recipient is a party recorded on this same job, in this company.
        ForeignKeyConstraint(
            ["party_id", "company_id", "job_id"],
            ["job_parties.id", "job_parties.company_id", "job_parties.job_id"],
            name="fk_notice_records_party_job", ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", NoticeKind), name="ck_notice_record_kind"),
        CheckConstraint(_in("method", NoticeMethod), name="ck_notice_record_method"),
        CheckConstraint("btrim(subject) <> ''", name="ck_notice_record_subject"),
        CheckConstraint("btrim(recipient_name) <> ''", name="ck_notice_record_recipient"),
        CheckConstraint(
            "btrim(address_line1) <> '' AND btrim(city) <> ''", name="ck_notice_record_address"
        ),
        CheckConstraint("state ~ '^[A-Z]{2}$'", name="ck_notice_record_state"),
        CheckConstraint(
            "postal_code ~ '^[0-9]{5}(-[0-9]{4})?$'", name="ck_notice_record_postal_code"
        ),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_notice_record_hash"),
        Index("ix_notice_records_job", "company_id", "job_id", "seq"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    seq: Mapped[int] = _seq()
    company_id: Mapped[uuid.UUID] = _company()
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    party_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    method: Mapped[str] = mapped_column(String(20), nullable=False)
    subject: Mapped[str] = mapped_column(String(160), nullable=False)
    reference: Mapped[str | None] = mapped_column(String(80), nullable=True)
    recipient_role: Mapped[str] = mapped_column(String(20), nullable=False)
    recipient_name: Mapped[str] = mapped_column(String(160), nullable=False)
    address_line1: Mapped[str] = mapped_column(String(160), nullable=False)
    address_line2: Mapped[str | None] = mapped_column(String(160), nullable=True)
    city: Mapped[str] = mapped_column(String(80), nullable=False)
    state: Mapped[str] = mapped_column(String(2), nullable=False)
    postal_code: Mapped[str] = mapped_column(String(10), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    prepared_by_user_id: Mapped[uuid.UUID] = _user()
    created_at: Mapped[datetime] = _created()


class NoticeEvent(Base):
    __tablename__ = "notice_events"
    __table_args__ = (
        UniqueConstraint("company_id", "idempotency_key", name="uq_notice_event_idempotency"),
        ForeignKeyConstraint(
            ["notice_id", "company_id"], ["notice_records.id", "notice_records.company_id"],
            name="fk_notice_events_notice_company", ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", NoticeEventKind), name="ck_notice_event_kind"),
        CheckConstraint(
            f"({_in('kind', DATED_EVENTS)}) = (happened_on IS NOT NULL)",
            name="ck_notice_event_date",
        ),
        CheckConstraint(
            "tracking_number IS NULL OR kind = 'mailed'", name="ck_notice_event_tracking"
        ),
        CheckConstraint(
            f"NOT ({_in('kind', REASON_EVENTS)}) OR (note IS NOT NULL AND btrim(note) <> '')",
            name="ck_notice_event_reason",
        ),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_notice_event_hash"),
        Index("ix_notice_events_notice", "notice_id", "seq"),
        Index(
            "uq_notice_event_mailed_once", "notice_id", unique=True,
            postgresql_where=text("kind = 'mailed'"),
        ),
        Index(
            "uq_notice_event_ends_once", "notice_id", unique=True,
            postgresql_where=text("kind IN ('delivered', 'returned', 'cancelled')"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    seq: Mapped[int] = _seq()
    company_id: Mapped[uuid.UUID] = _company()
    notice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    happened_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    tracking_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    note: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_user_id: Mapped[uuid.UUID] = _user()
    created_at: Mapped[datetime] = _created()

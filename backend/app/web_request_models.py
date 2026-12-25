"""Tow requests that arrive from a company's own website form (owner request 2026-12-25).

A web request is **not** a job. It waits in its own review queue until a dispatcher calls
the customer back and takes it as a call (which creates a normal ``source = web`` job
through the regular intake form) or dismisses it. Nothing on the public side can create,
change or dispatch a job, so spam or a fake address never reaches a truck.

``web_intake`` holds one row per company: the hash of the website's intake key (the key
itself is shown to the owner once and never stored) and the address that gets an email
when a request lands.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.job_models import ServiceType


class WebRequestLead(enum.StrEnum):
    """What the visitor seems to want, from the service and "when" they picked."""

    SERVICE = "service"  # roadside help or a tow
    QUOTE = "quote"  # "just pricing it"
    SHOP = "shop"  # shop work (auto repair and the like), not a truck


class WebRequestStatus(enum.StrEnum):
    NEW = "new"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"


def _in(column: str, values) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class WebIntake(Base):
    __tablename__ = "web_intake"
    __table_args__ = (
        CheckConstraint("(key_hash IS NULL) = (key_hint IS NULL)", name="ck_web_intake_key_pair"),
        CheckConstraint(
            "key_hash IS NULL OR key_hash ~ '^[0-9a-f]{64}$'", name="ck_web_intake_key_hash"
        ),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), primary_key=True
    )
    # sha256 of the key. Unique across companies, so a key names exactly one company.
    key_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    # The first characters of the key, so the owner can tell which key is live.
    key_hint: Mapped[str | None] = mapped_column(String(16))
    alert_email: Mapped[str | None] = mapped_column(String(254))
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class WebRequest(Base):
    __tablename__ = "web_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_web_request_job_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", WebRequestStatus), name="ck_web_request_status"),
        CheckConstraint(
            "service IS NULL OR " + _in("service", ServiceType), name="ck_web_request_service"
        ),
        CheckConstraint("btrim(customer_name) <> ''", name="ck_web_request_name"),
        CheckConstraint("btrim(pickup_address) <> ''", name="ck_web_request_pickup"),
        CheckConstraint(_in("lead", WebRequestLead), name="ck_web_request_lead"),
        CheckConstraint(
            "(pickup_lat IS NULL) = (pickup_lng IS NULL)", name="ck_web_request_latlng_pair"
        ),
        CheckConstraint(
            "pickup_lat IS NULL OR pickup_lat BETWEEN -90 AND 90", name="ck_web_request_lat"
        ),
        CheckConstraint(
            "pickup_lng IS NULL OR pickup_lng BETWEEN -180 AND 180", name="ck_web_request_lng"
        ),
        CheckConstraint("dedupe_hash ~ '^[0-9a-f]{64}$'", name="ck_web_request_dedupe"),
        # Taken as a call ⇔ it points at the job; reviewed ⇔ it left the queue.
        CheckConstraint(
            "(status = 'accepted') = (job_id IS NOT NULL)", name="ck_web_request_job_iff_accepted"
        ),
        CheckConstraint(
            "(status = 'new') = (reviewed_at IS NULL)", name="ck_web_request_reviewed_iff_closed"
        ),
        UniqueConstraint("job_id", name="uq_web_request_job"),
        Index("ix_web_requests_company_status", "company_id", "status", "received_at"),
        Index("ix_web_requests_dedupe", "company_id", "dedupe_hash", "received_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'new'::character varying")
    )
    customer_name: Mapped[str] = mapped_column(String(120), nullable=False)
    phone: Mapped[str] = mapped_column(String(20), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254))
    pickup_address: Mapped[str] = mapped_column(Text, nullable=False)
    # From the form's "Use my location" button, when the visitor used it (unverified).
    pickup_lat: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    pickup_lng: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    destination_address: Mapped[str | None] = mapped_column(Text)
    # Our service type when the visitor's pick maps to one; their own words are kept too.
    service: Mapped[str | None] = mapped_column(String(30))
    service_label: Mapped[str | None] = mapped_column(String(60))
    lead: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default=text("'service'::character varying")
    )
    vehicle: Mapped[str | None] = mapped_column(String(120))
    problem: Mapped[str | None] = mapped_column(Text)
    when_needed: Mapped[str | None] = mapped_column(String(100))
    # The page's Origin header when it was a plain https origin (where the form was).
    site_origin: Mapped[str | None] = mapped_column(String(200))
    # sha256 of the phone and pickup: a double-click or resubmit within minutes is one request.
    dedupe_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    job_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    dismiss_reason: Mapped[str | None] = mapped_column(String(200))

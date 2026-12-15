"""Recorded payments, refunds and voids against an issued invoice (Milestone 7).

``invoice_payments`` is append-only (trigger + runtime grants). Nothing here moves money:
staff record what already happened (cash in hand, a check, a card run on an outside
terminal, a motor-club or account payment, a refund paid out). The balance is derived:

    balance = invoice total - payments + refunds   (voided entries count as zero)

A mistake is never edited away: a ``void`` row names the entry it cancels (once, with a
reason), so the full history stays readable. No card number, bank account or routing number
is stored; ``reference`` is a short free-text receipt or check number, and the service
refuses anything that looks like a full card number.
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


class PaymentKind(enum.StrEnum):
    PAYMENT = "payment"
    REFUND = "refund"
    VOID = "void"


class PaymentMethod(enum.StrEnum):
    CASH = "cash"
    CHECK = "check"
    CARD_TERMINAL = "card_terminal"  # run on an outside terminal; no card data here
    ACH = "ach"
    MOTOR_CLUB = "motor_club"
    ACCOUNT = "account"
    OTHER = "other"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class InvoicePayment(Base):
    __tablename__ = "invoice_payments"
    __table_args__ = (
        UniqueConstraint("id", "company_id", "invoice_id", name="uq_invoice_payment_id_invoice"),
        UniqueConstraint("company_id", "idempotency_key", name="uq_invoice_payment_idempotency"),
        # The invoice belongs to this company and this job.
        ForeignKeyConstraint(
            ["invoice_id", "company_id", "job_id"],
            ["pricing_snapshots.id", "pricing_snapshots.company_id", "pricing_snapshots.job_id"],
            name="fk_invoice_payments_invoice_job", ondelete="RESTRICT",
        ),
        # A void cancels an entry on the same invoice, at most once.
        ForeignKeyConstraint(
            ["voids_id", "company_id", "invoice_id"],
            ["invoice_payments.id", "invoice_payments.company_id", "invoice_payments.invoice_id"],
            name="fk_invoice_payments_voids_same_invoice", ondelete="RESTRICT",
        ),
        UniqueConstraint("voids_id", name="uq_invoice_payment_voided_once"),
        CheckConstraint(_in("kind", PaymentKind), name="ck_invoice_payment_kind"),
        CheckConstraint("amount_minor > 0", name="ck_invoice_payment_amount_positive"),
        CheckConstraint("(kind = 'void') = (voids_id IS NOT NULL)", name="ck_invoice_payment_void"),
        CheckConstraint(
            f"(kind = 'void' AND method IS NULL) OR "
            f"(kind <> 'void' AND method IS NOT NULL AND {_in('method', PaymentMethod)})",
            name="ck_invoice_payment_method",
        ),
        CheckConstraint(
            "kind <> 'void' OR (note IS NOT NULL AND btrim(note) <> '')",
            name="ck_invoice_payment_void_reason",
        ),
        CheckConstraint("currency = 'USD'", name="ck_invoice_payment_currency"),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_invoice_payment_hash"),
        Index("ix_invoice_payments_invoice", "invoice_id", "seq"),
        Index("ix_invoice_payments_company_received", "company_id", "received_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )
    job_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    invoice_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    voids_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, server_default=text("'USD'"))
    method: Mapped[str | None] = mapped_column(String(20))
    reference: Mapped[str | None] = mapped_column(String(80))
    payer_name: Mapped[str | None] = mapped_column(String(120))
    received_on: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(String(1000))
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )

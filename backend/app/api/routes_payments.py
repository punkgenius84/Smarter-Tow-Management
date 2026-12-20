"""Recorded payments, refunds, voids and receivables (Milestone 7). Records only."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, Query, status
from pydantic import Field

from app import payments, statements
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["payments"])
CREATED = status.HTTP_201_CREATED


class PaymentEntryOut(Out):
    id: UUID
    kind: str
    amount_minor: int
    method: str | None
    reference: str | None
    payer_name: str | None
    received_on: date
    note: str | None
    voids_id: UUID | None
    voided: bool
    voided_reason: str | None
    recorded_by: str
    recorded_at: datetime


class JobPaymentsOut(Out):
    job_id: UUID
    invoice_id: UUID | None
    total_minor: int
    paid_minor: int
    refunded_minor: int
    balance_minor: int
    status: str
    entries: list[PaymentEntryOut]
    can_record: bool
    can_adjust: bool


class ReceivableRowOut(Out):
    job_id: UUID
    job_number: int
    invoice_id: UUID
    customer_id: UUID | None
    customer: str | None
    issued_on: date
    days_outstanding: int
    bucket: str
    total_minor: int
    paid_minor: int
    balance_minor: int
    status: str


class ReceivablesOut(Out):
    as_of: date
    rows: list[ReceivableRowOut]
    bucket_totals_minor: dict[str, int]
    total_outstanding_minor: int


class MoneyIn(In):
    amount: str = Field(max_length=32)
    method: str
    reference: str | None = None
    payer_name: str | None = None
    received_on: date | None = None
    note: str | None = None
    idempotency_key: str


class VoidIn(In):
    reason: str
    idempotency_key: str


@router.get("/jobs/{job_id}/payments", response_model=JobPaymentsOut)
def job_payments(job_id: UUID, actor: Reader, db: DB):
    return payments.job_payments(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/payments", response_model=JobPaymentsOut, status_code=CREATED)
def record_payment(job_id: UUID, body: MoneyIn, actor: Writer, db: DB):
    payments.record_payment(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return payments.job_payments(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/refunds", response_model=JobPaymentsOut, status_code=CREATED)
def record_refund(job_id: UUID, body: MoneyIn, actor: Writer, db: DB):
    payments.record_refund(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return payments.job_payments(db, actor, job_id=job_id)


@router.post("/payments/{entry_id}/void", response_model=JobPaymentsOut, status_code=CREATED)
def void_entry(entry_id: UUID, body: VoidIn, actor: Writer, db: DB):
    row = payments.void_entry(db, actor, entry_id=entry_id, **body.model_dump())
    db.commit()
    return payments.job_payments(db, actor, job_id=row.job_id)


class StatementContactOut(Out):
    kind: str
    value: str


class StatementRowOut(Out):
    job_id: UUID
    job_number: int
    invoice_id: UUID
    issued_on: date
    days_outstanding: int
    bucket: str
    vehicle: str | None
    total_minor: int
    paid_minor: int
    balance_minor: int


class StatementOut(Out):
    customer_id: UUID
    display_name: str
    customer_type: str
    contacts: list[StatementContactOut]
    as_of: date
    rows: list[StatementRowOut]
    bucket_totals_minor: dict[str, int]
    total_due_minor: int


@router.get("/customers/{customer_id}/statement", response_model=StatementOut)
def customer_statement(customer_id: UUID, actor: Reader, db: DB, as_of: date | None = Query(None)):
    return statements.statement(db, actor, customer_id=customer_id, as_of=as_of)


@router.get("/receivables", response_model=ReceivablesOut)
def receivables(actor: Reader, db: DB, as_of: date | None = Query(None)):
    return payments.receivables(db, actor, as_of=as_of)

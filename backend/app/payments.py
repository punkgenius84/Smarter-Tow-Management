"""Recorded payments, refunds, voids and receivables (Milestone 7).

Records only: nothing here charges a card, moves money or talks to a processor. Staff record
what already happened against a job's issued invoice:

- ``record_payment`` (``payments.record``): money received. It can't exceed the balance, so
  an invoice is never overpaid by a typo.
- ``record_refund`` (``payments.adjust``): money paid back. It can't exceed what was paid.
- ``void_entry`` (``payments.adjust``): cancels one earlier payment or refund with a reason,
  for entries made by mistake. Rows are never edited or deleted; a void can't itself be
  voided, and an entry can be voided once.

Every write locks the job row, so two clerks can't both take the last dollar of a balance,
and needs an idempotency key: a retry of the same request returns the original entry, while
the same key with different details is a 409. Each write is audited.

``reference`` is a short receipt or check number. Full card numbers are refused, and no
bank account or routing number field exists.

``receivables`` lists invoices with money still owed and buckets them by calendar days since
the invoice was issued, in the company's time zone (0–30, 31–60, 61–90, over 90). The day
count is for follow-up only; no late fee or interest is computed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import effective_permissions, require_permission
from app.fleet_upkeep import company_today
from app.job_invoicing import current_invoice
from app.job_models import Customer, Job
from app.jobs import (
    IdempotencyConflict,
    JobConflict,
    JobError,
    JobNotFound,
    _checked_key,
    _company_job,
    _request_hash,
)
from app.models import AuditEvent, User
from app.payment_models import InvoicePayment, PaymentKind, PaymentMethod
from app.pricing_models import DocumentType, PricingSnapshot
from app.tenant import TenantContext, scope_to_company

PAYMENTS_VIEW = "payments.view"
PAYMENTS_RECORD = "payments.record"
PAYMENTS_ADJUST = "payments.adjust"
RECEIVABLES_VIEW = "receivables.view"

MAX_AMOUNT_MINOR = 10_000_000_00  # $10 million: a sanity ceiling, not a business rule
MAX_AMOUNT_TEXT = 32
_AMOUNT = re.compile(r"(?P<dollars>\d+)(?:\.\d{1,2})?")
_AMOUNT_TOO_PRECISE = re.compile(r"\d+\.\d{3,}")
AGING_BUCKETS = ("0_30", "31_60", "61_90", "over_90")
# 13–19 digits, optionally split by spaces or dashes: the shape of a payment card number.
_CARD_NUMBER = re.compile(r"(?:\d[ -]?){12,18}\d")


class PaymentError(JobError):
    """Bad payment request (message is safe to show): HTTP 422."""


class PaymentNotFound(JobNotFound):
    """No such job invoice or ledger entry in this company: HTTP 404."""


class PaymentConflict(JobConflict):
    """The ledger doesn't allow this entry now (overpayment, already voided...): HTTP 409."""


# ----------------------------------------------------------------- helpers


def _text(value: Any, field: str, *, max_len: int, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise PaymentError(f"{field} is required.")
        return None
    if not isinstance(value, str):
        raise PaymentError(f"{field} must be text.")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise PaymentError(f"{field} is required.")
        return None
    if len(cleaned) > max_len:
        raise PaymentError(f"{field} can be at most {max_len} characters.")
    return cleaned


def _no_card_number(value: str | None, field: str) -> None:
    if value and _CARD_NUMBER.search(value):
        raise PaymentError(
            f"{field} looks like a card number. Don't record card numbers; use the "
            "terminal's receipt or approval number instead."
        )


def _checked_payment_key(value: Any) -> str:
    """The shared key rule, plus no card numbers: the key is stored on the ledger row."""
    key = _checked_key(value)
    if _CARD_NUMBER.search(key):
        raise PaymentError(
            "idempotency_key looks like a card number. Use a random key without long runs "
            "of digits."
        )
    return key


def _amount_minor(value: Any) -> int:
    """'125.50' or '125' (dollars, at most 2 decimal places) to cents.

    The text must be plain digits (no sign, exponent or separators) and is bounded before
    any arithmetic, so no input can make Python build a huge number.
    """
    if not isinstance(value, str):
        raise PaymentError("amount must be a dollar amount as text, such as \"125.50\".")
    text_value = value.strip()
    if len(text_value) > MAX_AMOUNT_TEXT:
        raise PaymentError("amount is too large.")
    if text_value.startswith("-"):
        raise PaymentError("amount must be more than zero.")
    match = _AMOUNT.fullmatch(text_value)
    if match is None:
        if _AMOUNT_TOO_PRECISE.fullmatch(text_value):
            raise PaymentError("amount can have at most 2 decimal places.")
        raise PaymentError("amount must be a dollar amount such as 125.50.")
    if len(match.group("dollars").lstrip("0")) > 8:
        raise PaymentError("amount is too large.")
    try:
        amount = Decimal(text_value)
    except InvalidOperation as exc:  # pragma: no cover - the pattern already rules this out
        raise PaymentError("amount must be a dollar amount such as 125.50.") from exc
    if amount <= 0:
        raise PaymentError("amount must be more than zero.")
    if amount > Decimal(MAX_AMOUNT_MINOR) / 100:
        raise PaymentError("amount is too large.")
    return int(amount * 100)


def _method(value: Any) -> str:
    try:
        return PaymentMethod(value).value
    except ValueError as exc:
        allowed = ", ".join(m.value for m in PaymentMethod)
        raise PaymentError(f"Invalid method {value!r}; expected one of: {allowed}.") from exc


def _received_on(db: Session, actor: TenantContext, value: Any) -> date:
    today = company_today(db, actor.company_id)
    if value is None or value == "":
        return today
    if isinstance(value, date) and not isinstance(value, datetime):
        day = value
    elif isinstance(value, str):
        try:
            day = date.fromisoformat(value.strip())
        except ValueError as exc:
            raise PaymentError("received_on must be a date such as 2026-12-14.") from exc
    else:
        raise PaymentError("received_on must be a date such as 2026-12-14.")
    if day > today:
        raise PaymentError("received_on can't be in the future.")
    return day


def _audit(db: Session, actor: TenantContext, action: str, target_id: UUID, **details) -> None:
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action=action,
            target_type="invoice_payment",
            target_id=str(target_id),
            details=details,
        )
    )


def _invoice(db: Session, job: Job) -> PricingSnapshot:
    invoice = current_invoice(db, job)
    if invoice is None:
        raise PaymentConflict("This job has no issued invoice yet.")
    return invoice


def _entries(db: Session, invoice_id: UUID) -> list[InvoicePayment]:
    return list(
        db.scalars(
            select(InvoicePayment)
            .where(InvoicePayment.invoice_id == invoice_id)
            .order_by(InvoicePayment.seq)
        )
    )


@dataclass(frozen=True)
class Balance:
    total_minor: int
    paid_minor: int
    refunded_minor: int

    @property
    def net_paid_minor(self) -> int:
        return self.paid_minor - self.refunded_minor

    @property
    def balance_minor(self) -> int:
        return self.total_minor - self.net_paid_minor

    @property
    def status(self) -> str:
        if self.balance_minor <= 0:
            return "paid"
        return "unpaid" if self.net_paid_minor == 0 else "partial"


def _balance(total_minor: int, entries: list[InvoicePayment]) -> Balance:
    voided = {e.voids_id for e in entries if e.kind == PaymentKind.VOID.value}
    paid = sum(
        e.amount_minor for e in entries
        if e.kind == PaymentKind.PAYMENT.value and e.id not in voided
    )
    refunded = sum(
        e.amount_minor for e in entries
        if e.kind == PaymentKind.REFUND.value and e.id not in voided
    )
    return Balance(total_minor, paid, refunded)


def _replay(
    db: Session, actor: TenantContext, *, key: str, request_hash: str
) -> InvoicePayment | None:
    row = db.scalar(
        select(InvoicePayment).where(
            InvoicePayment.company_id == actor.company_id,
            InvoicePayment.idempotency_key == key,
        )
    )
    if row is None:
        return None
    if row.recorded_by_user_id != actor.user_id or row.request_hash != request_hash:
        raise IdempotencyConflict("This idempotency key was already used for a different request.")
    return row


def _insert(db: Session, actor: TenantContext, row: InvoicePayment) -> InvoicePayment:
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError as exc:
        # A concurrent retry with the same key won the race: replay it, or 409.
        again = _replay(db, actor, key=row.idempotency_key, request_hash=row.request_hash)
        if again is not None:
            return again
        raise PaymentConflict(
            "This entry conflicts with the ledger; reload and try again."
        ) from exc
    return row


# ----------------------------------------------------------------- writes


def _money_in_or_out(
    db: Session,
    actor: TenantContext,
    *,
    kind: PaymentKind,
    job_id: Any,
    amount: Any,
    method: Any,
    reference: Any = None,
    payer_name: Any = None,
    received_on: Any = None,
    note: Any = None,
    idempotency_key: Any,
) -> InvoicePayment:
    key = _checked_payment_key(idempotency_key)
    amount_minor = _amount_minor(amount)
    method_value = _method(method)
    reference_value = _text(reference, "reference", max_len=80)
    payer_value = _text(payer_name, "payer_name", max_len=120)
    note_value = _text(note, "note", max_len=1000)
    if kind is PaymentKind.REFUND and note_value is None:
        raise PaymentError("note is required for a refund (why it was paid back).")
    for value, field in (
        (reference_value, "reference"), (payer_value, "payer_name"), (note_value, "note")
    ):
        _no_card_number(value, field)
    day = _received_on(db, actor, received_on)

    job = _company_job(db, actor, job_id, lock=True)
    request_hash = _request_hash(
        f"invoice_payment.{kind.value}",
        {
            "job_id": job.id, "amount_minor": amount_minor, "method": method_value,
            "reference": reference_value, "payer_name": payer_value,
            "received_on": day.isoformat(), "note": note_value,
        },
    )
    if (replayed := _replay(db, actor, key=key, request_hash=request_hash)) is not None:
        return replayed

    invoice = _invoice(db, job)
    balance = _balance(invoice.total_minor, _entries(db, invoice.id))
    if kind is PaymentKind.PAYMENT and amount_minor > balance.balance_minor:
        raise PaymentConflict(
            f"That's more than the balance (${balance.balance_minor / 100:,.2f}). "
            "Record only what was received toward this invoice."
        )
    if kind is PaymentKind.REFUND and amount_minor > balance.net_paid_minor:
        raise PaymentConflict(
            f"That's more than has been paid (${balance.net_paid_minor / 100:,.2f})."
        )

    row = _insert(
        db,
        actor,
        InvoicePayment(
            company_id=actor.company_id, job_id=job.id, invoice_id=invoice.id, kind=kind.value,
            amount_minor=amount_minor, method=method_value, reference=reference_value,
            payer_name=payer_value, received_on=day, note=note_value, idempotency_key=key,
            request_hash=request_hash, recorded_by_user_id=actor.user_id,
        ),
    )
    _audit(
        db, actor, f"payment.{'recorded' if kind is PaymentKind.PAYMENT else 'refunded'}", row.id,
        job_id=str(job.id), invoice_id=str(invoice.id), amount_minor=amount_minor,
        method=method_value, received_on=day.isoformat(),
    )
    return row


def record_payment(db: Session, actor: TenantContext, *, job_id: Any, **fields: Any):
    require_permission(db, actor, PAYMENTS_RECORD)
    return _money_in_or_out(db, actor, kind=PaymentKind.PAYMENT, job_id=job_id, **fields)


def record_refund(db: Session, actor: TenantContext, *, job_id: Any, **fields: Any):
    require_permission(db, actor, PAYMENTS_ADJUST)
    return _money_in_or_out(db, actor, kind=PaymentKind.REFUND, job_id=job_id, **fields)


def void_entry(
    db: Session, actor: TenantContext, *, entry_id: Any, reason: Any, idempotency_key: Any
) -> InvoicePayment:
    """Cancel one payment or refund recorded by mistake. The original row stays."""
    require_permission(db, actor, PAYMENTS_ADJUST)
    key = _checked_payment_key(idempotency_key)
    reason_value = _text(reason, "reason", max_len=1000, required=True)
    _no_card_number(reason_value, "reason")
    try:
        eid = UUID(str(entry_id))
    except ValueError as exc:
        raise PaymentNotFound("Payment entry not found in this company.") from exc
    target = db.scalar(
        scope_to_company(select(InvoicePayment).where(InvoicePayment.id == eid),
                         InvoicePayment, actor)
    )
    if target is None:
        raise PaymentNotFound("Payment entry not found in this company.")

    job = _company_job(db, actor, target.job_id, lock=True)
    request_hash = _request_hash(
        "invoice_payment.void", {"entry_id": target.id, "reason": reason_value}
    )
    if (replayed := _replay(db, actor, key=key, request_hash=request_hash)) is not None:
        return replayed

    if target.kind == PaymentKind.VOID.value:
        raise PaymentConflict("A void can't be voided. Record the entry again instead.")
    entries = _entries(db, target.invoice_id)
    if any(e.voids_id == target.id for e in entries):
        raise PaymentConflict("This entry is already voided.")
    invoice = db.get(PricingSnapshot, target.invoice_id)
    if invoice is None or invoice.document_type != DocumentType.INVOICE_ISSUED.value:
        # Can't happen: entries reference issued invoices by foreign key. Checked explicitly
        # so the guard also holds under `python -O`, which strips asserts.
        raise RuntimeError("Payment entry does not reference an issued invoice.")
    before = _balance(invoice.total_minor, entries)
    if target.kind == PaymentKind.PAYMENT.value and target.amount_minor > before.net_paid_minor:
        raise PaymentConflict(
            "Voiding this payment would leave more refunded than paid. Void the refund first."
        )
    if target.kind == PaymentKind.REFUND.value and target.amount_minor > before.balance_minor:
        raise PaymentConflict("Voiding this refund would overpay the invoice.")

    row = _insert(
        db,
        actor,
        InvoicePayment(
            company_id=actor.company_id, job_id=job.id, invoice_id=target.invoice_id,
            kind=PaymentKind.VOID.value, voids_id=target.id, amount_minor=target.amount_minor,
            method=None, received_on=company_today(db, actor.company_id), note=reason_value,
            idempotency_key=key, request_hash=request_hash, recorded_by_user_id=actor.user_id,
        ),
    )
    _audit(
        db, actor, "payment.voided", row.id, job_id=str(job.id),
        invoice_id=str(target.invoice_id), voided_entry_id=str(target.id),
        voided_kind=target.kind, amount_minor=target.amount_minor,
    )
    return row


# ----------------------------------------------------------------- reads


def _names(db: Session, user_ids: set[UUID]) -> dict[UUID, str]:
    if not user_ids:
        return {}
    return dict(db.execute(select(User.id, User.display_name).where(User.id.in_(user_ids))).all())


def _entry_dict(e: InvoicePayment, voided_by: dict[UUID, InvoicePayment], names) -> dict:
    void = voided_by.get(e.id)
    return {
        "id": e.id, "kind": e.kind, "amount_minor": e.amount_minor, "method": e.method,
        "reference": e.reference, "payer_name": e.payer_name, "received_on": e.received_on,
        "note": e.note, "voids_id": e.voids_id, "voided": void is not None,
        "voided_reason": void.note if void else None,
        "recorded_by": names.get(e.recorded_by_user_id, ""), "recorded_at": e.recorded_at,
    }


def bill_status(db: Session, job: Job) -> dict:
    """The job's tow bill, for internal checks (impound release): no permission check.

    ``status`` is ``not_invoiced``, ``unpaid``, ``partial`` or ``paid``; callers decide what
    the user may see of the amounts.
    """
    invoice = current_invoice(db, job)
    if invoice is None:
        return {"status": "not_invoiced", "total_minor": 0, "balance_minor": 0}
    balance = _balance(invoice.total_minor, _entries(db, invoice.id))
    return {
        "status": balance.status,
        "total_minor": balance.total_minor,
        "balance_minor": max(balance.balance_minor, 0),
    }


def job_payments(db: Session, actor: TenantContext, *, job_id: Any) -> dict:
    """The invoice's balance and every ledger entry, oldest first."""
    require_permission(db, actor, PAYMENTS_VIEW)
    job = _company_job(db, actor, job_id)
    granted = effective_permissions(db, actor)
    invoice = current_invoice(db, job)
    base = {
        "job_id": job.id, "invoice_id": None, "total_minor": 0, "paid_minor": 0,
        "refunded_minor": 0, "balance_minor": 0, "status": "not_invoiced", "entries": [],
        "can_record": PAYMENTS_RECORD in granted, "can_adjust": PAYMENTS_ADJUST in granted,
    }
    if invoice is None:
        return base
    entries = _entries(db, invoice.id)
    balance = _balance(invoice.total_minor, entries)
    voided_by = {e.voids_id: e for e in entries if e.voids_id is not None}
    names = _names(db, {e.recorded_by_user_id for e in entries})
    return {
        **base, "invoice_id": invoice.id, "total_minor": balance.total_minor,
        "paid_minor": balance.paid_minor, "refunded_minor": balance.refunded_minor,
        "balance_minor": balance.balance_minor, "status": balance.status,
        "entries": [_entry_dict(e, voided_by, names) for e in entries],
    }


def _bucket(days: int) -> str:
    if days <= 30:
        return "0_30"
    if days <= 60:
        return "31_60"
    if days <= 90:
        return "61_90"
    return "over_90"


def receivables(db: Session, actor: TenantContext, *, as_of: date | None = None) -> dict:
    """Invoices with a balance still owed, oldest first, with aging totals."""
    require_permission(db, actor, RECEIVABLES_VIEW)
    today = as_of or company_today(db, actor.company_id)
    invoices = list(
        db.scalars(
            scope_to_company(
                select(PricingSnapshot).where(
                    PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value
                ),
                PricingSnapshot,
                actor,
            ).order_by(PricingSnapshot.created_at)
        )
    )
    entries_by_invoice: dict[UUID, list[InvoicePayment]] = {}
    if invoices:
        for e in db.scalars(
            select(InvoicePayment)
            .where(InvoicePayment.company_id == actor.company_id,
                   InvoicePayment.invoice_id.in_([i.id for i in invoices]))
            .order_by(InvoicePayment.seq)
        ):
            entries_by_invoice.setdefault(e.invoice_id, []).append(e)
    jobs = {
        j.id: j for j in db.scalars(
            select(Job).where(Job.company_id == actor.company_id,
                              Job.id.in_([i.job_id for i in invoices]))
        )
    } if invoices else {}
    customer_ids = {
        cid for j in jobs.values() for cid in (j.billing_customer_id or j.customer_id,) if cid
    }
    customers = dict(
        db.execute(
            select(Customer.id, Customer.display_name).where(
                Customer.company_id == actor.company_id, Customer.id.in_(customer_ids)
            )
        ).all()
    ) if customer_ids else {}

    rows: list[dict] = []
    totals = dict.fromkeys(AGING_BUCKETS, 0)
    for inv in invoices:
        balance = _balance(inv.total_minor, entries_by_invoice.get(inv.id, []))
        if balance.balance_minor <= 0:
            continue
        issued_on = _local_date(db, actor.company_id, inv.created_at)
        days = max((today - issued_on).days, 0)
        bucket = _bucket(days)
        totals[bucket] += balance.balance_minor
        job = jobs[inv.job_id]
        bill_to = job.billing_customer_id or job.customer_id
        rows.append({
            "job_id": job.id, "job_number": job.number, "invoice_id": inv.id,
            "customer_id": bill_to,
            "customer": customers.get(bill_to or UUID(int=0)),
            "issued_on": issued_on, "days_outstanding": days, "bucket": bucket,
            "total_minor": balance.total_minor, "paid_minor": balance.net_paid_minor,
            "balance_minor": balance.balance_minor, "status": balance.status,
        })
    return {
        "as_of": today, "rows": rows, "bucket_totals_minor": totals,
        "total_outstanding_minor": sum(totals.values()),
    }


def _local_date(db: Session, company_id: UUID, moment: datetime) -> date:
    return company_today(db, company_id, now=moment)

"""A customer's calls and invoices, newest first (owner request, 2026-12-14).

Read-only, for dispatch (``jobs.view_all``) or billing (``payments.view``), with
``customers.view``. Lists every job where the customer is the job's customer or its billing
customer, with the latest issued invoice's total, net paid and balance. Money columns
appear only for members with ``payments.view``; without it they're ``None``, so the list
never shows more than the job and payments screens already would.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, effective_permissions, require_permission
from app.call_import import customer_calls
from app.fleet_upkeep import company_today
from app.job_models import Job
from app.jobs import CUSTOMERS_VIEW, JOBS_VIEW_ALL, _company_customer
from app.payment_models import InvoicePayment
from app.payments import PAYMENTS_VIEW, RECEIVABLES_VIEW, _balance
from app.pricing_models import DocumentType, PricingSnapshot
from app.tenant import TenantContext, scope_to_company

MAX_ROWS = 200


def customer_history(
    db: Session, actor: TenantContext, *, customer_id: Any, limit: int = 100
) -> dict[str, Any]:
    require_permission(db, actor, CUSTOMERS_VIEW)
    granted = effective_permissions(db, actor)
    show_money = PAYMENTS_VIEW in granted
    # Dispatch sees every company job; billing sees the jobs behind its invoices. A
    # driver has neither and only ever sees its own assigned jobs.
    if JOBS_VIEW_ALL not in granted and not show_money:
        raise PermissionDenied(f"Missing permission {JOBS_VIEW_ALL}.")
    customer = _company_customer(db, actor, customer_id)
    jobs = list(
        db.scalars(
            scope_to_company(
                select(Job).where(
                    or_(Job.customer_id == customer.id, Job.billing_customer_id == customer.id)
                ),
                Job,
                actor,
            )
            .order_by(Job.received_at.desc(), Job.number.desc())
            .limit(max(1, min(limit, MAX_ROWS)))
        )
    )
    invoices: dict[UUID, PricingSnapshot] = {}
    entries: dict[UUID, list[InvoicePayment]] = {}
    if jobs and show_money:
        for inv in db.scalars(
            scope_to_company(
                select(PricingSnapshot).where(
                    PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value,
                    PricingSnapshot.job_id.in_([j.id for j in jobs]),
                ),
                PricingSnapshot,
                actor,
            )
        ):
            invoices[inv.job_id] = inv
        if invoices:
            for entry in db.scalars(
                select(InvoicePayment)
                .where(
                    InvoicePayment.company_id == actor.company_id,
                    InvoicePayment.invoice_id.in_([i.id for i in invoices.values()]),
                )
                .order_by(InvoicePayment.seq)
            ):
                entries.setdefault(entry.invoice_id, []).append(entry)

    rows = []
    owed = 0
    for job in jobs:
        roles = []
        if job.customer_id == customer.id:
            roles.append("customer")
        if job.billing_customer_id == customer.id:
            roles.append("billing")
        invoice = invoices.get(job.id)
        money: dict[str, Any] = {
            "invoiced_on": None, "total_minor": None, "paid_minor": None,
            "balance_minor": None, "payment_status": None,
        }
        if show_money:
            money["payment_status"] = "not_invoiced"
            if invoice is not None:
                balance = _balance(invoice.total_minor, entries.get(invoice.id, []))
                money = {
                    "invoiced_on": company_today(db, actor.company_id, now=invoice.created_at),
                    "total_minor": balance.total_minor,
                    "paid_minor": balance.net_paid_minor,
                    "balance_minor": balance.balance_minor,
                    "payment_status": balance.status,
                }
                owed += max(balance.balance_minor, 0)
        rows.append({
            "job_id": job.id,
            "job_number": job.number,
            "received_at": job.received_at,
            "service_type": job.service_type,
            "status": job.status,
            "tow_authority": job.tow_authority,
            "pickup_address": job.pickup_address,
            "roles": roles,
            **money,
        })
    return {
        "customer_id": customer.id,
        "display_name": customer.display_name,
        "shows_money": show_money,
        # The printable statement needs receivables.view too (owner and billing).
        "can_print_statement": show_money and RECEIVABLES_VIEW in granted,
        "owed_minor": owed if show_money else None,
        "jobs": rows,
        "imported_calls": customer_calls(db, actor, customer.id, show_money=show_money,
                                         limit=max(1, min(limit, MAX_ROWS))),
    }

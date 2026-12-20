"""Company reports: calls, money invoiced and collected, and work per driver.

Read-only. Everything is scoped to the caller's company and needs ``receivables.view``
(owner and billing by default), because the report shows money. Days are the company's
own calendar days (``Company.timezone``), the same days the dispatch board and the
receivables aging use.

What each figure means, so the totals can be checked by hand:

- **Calls** are jobs *received* in the range (``Job.received_at``: when the call came in,
  which for a paper call is the time on the run sheet). They're counted by their status
  now: completed, cancelled, unable to service, or still open.
- **Invoiced** is the total of invoices *issued* in the range (one invoice per job).
- **Collected** is payments *received* in the range (``received_on``, the date staff
  recorded) minus refunds received in the range. A payment or refund that was later voided
  doesn't count, whenever the void was recorded.
- **Still owed** is today's unpaid balance across every invoice, whatever the range, the
  same figure as the Receivables page.
- **Per driver** counts the calls each driver *completed* in the range (the assignment
  that ended as completed) and the invoiced total of those calls.

No figure here is an accounting statement; it's an operating view built from the records.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.fleet_models import Driver
from app.job_models import AssignmentEndReason, Job, JobAssignment, JobStatus
from app.jobs import JobError
from app.models import Company, CompanyMembership, User
from app.payment_models import InvoicePayment, PaymentKind
from app.payments import RECEIVABLES_VIEW, receivables
from app.pricing_models import DocumentType, PricingSnapshot
from app.tenant import TenantContext

MAX_DAYS = 366

_CLOSED = {
    JobStatus.COMPLETED.value: "completed",
    JobStatus.CANCELLED.value: "cancelled",
    JobStatus.UNABLE_TO_SERVICE.value: "unable_to_service",
}


def _zone(db: Session, company_id: UUID) -> ZoneInfo:
    name = db.scalar(select(Company.timezone).where(Company.id == company_id)) or "UTC"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _bounds(zone: ZoneInfo, start: date, end: date) -> tuple[datetime, datetime]:
    """The instants that start ``start`` and end ``end`` (exclusive) in the company's zone."""
    first = datetime.combine(start, time.min, tzinfo=zone).astimezone(UTC)
    after = datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
    return first, after


def summary(db: Session, actor: TenantContext, *, start: date, end: date) -> dict:
    require_permission(db, actor, RECEIVABLES_VIEW)
    if end < start:
        raise JobError("The end date is before the start date.")
    if (end - start).days + 1 > MAX_DAYS:
        raise JobError(f"Pick a range of {MAX_DAYS} days or fewer.")
    company_id = actor.company_id
    zone = _zone(db, company_id)
    first, after = _bounds(zone, start, end)

    def local(moment: datetime) -> date:
        return moment.astimezone(zone).date()

    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    per_day = {
        day: {"date": day, "calls": 0, "invoiced_minor": 0, "collected_minor": 0} for day in days
    }

    # Calls received in the range, by their status now and by service.
    calls = db.execute(
        select(Job.received_at, Job.status, Job.service_type).where(
            Job.company_id == company_id, Job.received_at >= first, Job.received_at < after
        )
    ).all()
    by_state: Counter[str] = Counter()
    by_service: Counter[str] = Counter()
    for received_at, status, service in calls:
        by_state[_CLOSED.get(status, "open")] += 1
        by_service[service] += 1
        per_day[local(received_at)]["calls"] += 1

    # Invoices issued in the range.
    invoices = db.execute(
        select(PricingSnapshot.created_at, PricingSnapshot.total_minor).where(
            PricingSnapshot.company_id == company_id,
            PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value,
            PricingSnapshot.created_at >= first,
            PricingSnapshot.created_at < after,
        )
    ).all()
    invoiced = 0
    for created_at, total in invoices:
        invoiced += total
        per_day[local(created_at)]["invoiced_minor"] += total

    # Payments and refunds received in the range that were never voided.
    voided = select(InvoicePayment.voids_id).where(
        InvoicePayment.company_id == company_id,
        InvoicePayment.kind == PaymentKind.VOID.value,
        InvoicePayment.voids_id.is_not(None),
    )
    entries = db.execute(
        select(InvoicePayment.kind, InvoicePayment.amount_minor, InvoicePayment.received_on).where(
            InvoicePayment.company_id == company_id,
            InvoicePayment.kind.in_((PaymentKind.PAYMENT.value, PaymentKind.REFUND.value)),
            InvoicePayment.received_on >= start,
            InvoicePayment.received_on <= end,
            InvoicePayment.id.not_in(voided),
        )
    ).all()
    paid = refunded = 0
    for kind, amount, received_on in entries:
        signed = amount if kind == PaymentKind.PAYMENT.value else -amount
        if kind == PaymentKind.PAYMENT.value:
            paid += amount
        else:
            refunded += amount
        per_day[received_on]["collected_minor"] += signed

    # Calls each driver completed in the range, and what those calls were invoiced at.
    done = db.execute(
        select(JobAssignment.driver_id, JobAssignment.job_id).where(
            JobAssignment.company_id == company_id,
            JobAssignment.end_reason == AssignmentEndReason.COMPLETED.value,
            JobAssignment.ended_at >= first,
            JobAssignment.ended_at < after,
        )
    ).all()
    driver_jobs: dict[UUID, set[UUID]] = defaultdict(set)
    for driver_id, job_id in done:
        driver_jobs[driver_id].add(job_id)
    job_totals: dict[UUID, int] = {}
    names: dict[UUID, str] = {}
    if driver_jobs:
        all_jobs = {job for jobs in driver_jobs.values() for job in jobs}
        job_totals = dict(
            db.execute(
                select(PricingSnapshot.job_id, PricingSnapshot.total_minor).where(
                    PricingSnapshot.company_id == company_id,
                    PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value,
                    PricingSnapshot.job_id.in_(all_jobs),
                )
            ).all()
        )
        names = dict(
            db.execute(
                select(Driver.id, User.display_name)
                .join(CompanyMembership, CompanyMembership.id == Driver.membership_id)
                .join(User, User.id == CompanyMembership.user_id)
                .where(Driver.company_id == company_id, Driver.id.in_(list(driver_jobs)))
            ).all()
        )
    drivers = sorted(
        (
            {
                "driver_id": driver_id,
                "name": names.get(driver_id, "Former driver"),
                "completed_calls": len(jobs),
                "invoiced_minor": sum(job_totals.get(job, 0) for job in jobs),
                "uninvoiced_calls": sum(1 for job in jobs if job not in job_totals),
            }
            for driver_id, jobs in driver_jobs.items()
        ),
        key=lambda row: (-row["completed_calls"], row["name"].lower()),
    )

    return {
        "start": start,
        "end": end,
        "calls": {
            "total": len(calls),
            "completed": by_state["completed"],
            "cancelled": by_state["cancelled"],
            "unable_to_service": by_state["unable_to_service"],
            "open": by_state["open"],
            "by_service": dict(sorted(by_service.items(), key=lambda item: (-item[1], item[0]))),
        },
        "money": {
            "invoiced_minor": invoiced,
            "invoice_count": len(invoices),
            "paid_minor": paid,
            "refunded_minor": refunded,
            "collected_minor": paid - refunded,
            "outstanding_now_minor": receivables(db, actor)["total_outstanding_minor"],
        },
        "drivers": drivers,
        "days": [per_day[day] for day in days],
    }

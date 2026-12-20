"""Account statements: what one customer owes, invoice by invoice (read-only).

For commercial accounts and motor clubs that are billed for many calls. A statement lists
every issued invoice *billed to* the customer that still has a balance, oldest first, with
the same aging buckets and balances as the Receivables page (it filters that list, so the
two can't disagree). An invoice is billed to the job's billing customer, or to the job's
customer when no separate billing customer was set: the same rule receivables use.

Needs ``receivables.view`` and ``customers.view`` (owner and billing by default). Nothing
is sent anywhere: the screen prints it, or the browser saves it as a PDF.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.job_models import CustomerContact, JobVehicle
from app.jobs import CUSTOMERS_VIEW, _company_customer
from app.payments import AGING_BUCKETS, RECEIVABLES_VIEW, receivables
from app.tenant import TenantContext, scope_to_company


def _vehicle(row: JobVehicle | None) -> str | None:
    if row is None:
        return None
    parts = [str(row.model_year) if row.model_year else None, row.make, row.model, row.color]
    text = " ".join(part for part in parts if part)
    if row.plate:
        plate = f"{row.plate_state} {row.plate}" if row.plate_state else row.plate
        text = f"{text}, plate {plate}" if text else f"Plate {plate}"
    return text or None


def statement(
    db: Session, actor: TenantContext, *, customer_id: Any, as_of: date | None = None
) -> dict[str, Any]:
    require_permission(db, actor, RECEIVABLES_VIEW)
    require_permission(db, actor, CUSTOMERS_VIEW)
    customer = _company_customer(db, actor, customer_id)
    owed = receivables(db, actor, as_of=as_of)
    rows = sorted(
        (row for row in owed["rows"] if row["customer_id"] == customer.id),
        key=lambda row: (row["issued_on"], row["job_number"]),
    )
    vehicles: dict[Any, JobVehicle] = {}
    if rows:
        for vehicle in db.scalars(
            scope_to_company(
                select(JobVehicle).where(JobVehicle.job_id.in_([row["job_id"] for row in rows])),
                JobVehicle,
                actor,
            )
        ):
            vehicles.setdefault(vehicle.job_id, vehicle)
    totals = dict.fromkeys(AGING_BUCKETS, 0)
    for row in rows:
        totals[row["bucket"]] += row["balance_minor"]
    contacts = [
        {"kind": kind, "value": value}
        for kind, value in db.execute(
            scope_to_company(
                select(CustomerContact.kind, CustomerContact.value).where(
                    CustomerContact.customer_id == customer.id
                ),
                CustomerContact,
                actor,
            ).order_by(CustomerContact.created_at)
        )
    ]
    return {
        "customer_id": customer.id,
        "display_name": customer.display_name,
        "customer_type": customer.customer_type,
        "contacts": contacts,
        "as_of": owed["as_of"],
        "rows": [
            {
                "job_id": row["job_id"],
                "job_number": row["job_number"],
                "invoice_id": row["invoice_id"],
                "issued_on": row["issued_on"],
                "days_outstanding": row["days_outstanding"],
                "bucket": row["bucket"],
                "vehicle": _vehicle(vehicles.get(row["job_id"])),
                "total_minor": row["total_minor"],
                "paid_minor": row["paid_minor"],
                "balance_minor": row["balance_minor"],
            }
            for row in rows
        ],
        "bucket_totals_minor": totals,
        "total_due_minor": sum(totals.values()),
    }

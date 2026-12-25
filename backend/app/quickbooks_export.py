"""Download for QuickBooks: invoices and payments for a date range, as a zip of CSV files.

Owner's choice (2026-12-25): an export file first; a live QuickBooks Online connection may
come in a later update. Nothing is sent anywhere: the office downloads the zip and imports
it in QuickBooks Online themselves.

What's in the zip, and why it's shaped this way (QuickBooks Online's own help articles,
"Import multiple invoices at once", checked 2026-12-25):

- ``quickbooks-invoices-N.csv``: invoices *issued* in the range, one row per invoice line,
  in the columns of QuickBooks Online's invoice import (``InvoiceNo``, ``Customer``,
  ``InvoiceDate``, ``DueDate``, ``Terms``, ``Memo``, ``Item(Product/Service)``,
  ``ItemDescription``, ``ItemQuantity``, ``ItemRate``, ``ItemAmount``). QuickBooks takes at
  most 100 invoices and 1,000 rows per file, so a longer range is split into several files.
  QuickBooks refuses negative lines (discounts, credits), so an invoice with a discount, or
  any line that isn't a positive charge, becomes one line for its final total, with the
  discount named in the description. The invoice number is the call number; the due date
  is the invoice date (terms "Due on receipt"), because the app has no payment terms yet.
  ``Item(Product/Service)`` is left empty on purpose: QuickBooks only matches items that
  already exist in its own list, so the charge name goes in the description instead.
- ``payments-received.csv``: payments and refunds *received* in the range that were never
  voided (the same rule as the Reports page), for the books. QuickBooks Online's built-in
  import has no payments option, so these are recorded in QuickBooks by hand (Receive
  payment) or matched to bank deposits there.
- ``READ-ME-FIRST.txt``: the import steps and totals to check against the Reports page.

Needs ``receivables.view`` (owner and billing by default), like the Reports page, because
it shows money and customer names. Scoped to the caller's company only, and every export is
written to the audit trail (dates and counts, never the file's contents).

Text cells that a spreadsheet could read as a formula (starting with ``=``, ``+``, ``-``,
``@``, tab or carriage return) get a leading apostrophe, so a customer name typed as a
formula can't run in Excel or Google Sheets when someone opens the file.
"""

from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.job_models import Customer, Job, JobVehicle
from app.jobs import JobError
from app.models import AuditEvent
from app.payment_models import InvoicePayment, PaymentKind
from app.payments import RECEIVABLES_VIEW
from app.pricing_models import DocumentType, PricingSnapshot
from app.reports import MAX_DAYS, _bounds, _zone
from app.statements import _vehicle
from app.tenant import TenantContext

# QuickBooks Online's invoice import limits (per file).
MAX_INVOICES_PER_FILE = 100
MAX_ROWS_PER_FILE = 1000

INVOICE_COLUMNS = (
    "InvoiceNo", "Customer", "InvoiceDate", "DueDate", "Terms", "Memo",
    "Item(Product/Service)", "ItemDescription", "ItemQuantity", "ItemRate", "ItemAmount",
)
PAYMENT_COLUMNS = (
    "Date", "Type", "InvoiceNo", "Customer", "Amount", "Method", "Reference", "ReceivedFrom",
)
TERMS = "Due on receipt"
NO_CUSTOMER = "Cash customer"
DATE_FORMAT = "%m/%d/%Y"  # QuickBooks asks which format the file uses; this is MM/DD/YYYY.

METHOD_LABELS = {
    "cash": "Cash", "check": "Check", "card_terminal": "Card (outside terminal)",
    "ach": "Bank transfer", "motor_club": "Motor club", "account": "Account billing",
    "other": "Other",
}

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_text(value: Any) -> str:
    """A text cell that a spreadsheet won't run as a formula, on one line."""
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if text.startswith(_FORMULA_START):
        return "'" + text
    return text


def dollars(minor: int) -> str:
    """Cents as a plain number QuickBooks reads: 14110 -> "141.10", -1000 -> "-10.00"."""
    sign = "-" if minor < 0 else ""
    whole, cents = divmod(abs(minor), 100)
    return f"{sign}{whole}.{cents:02d}"


def charge_name(code: str) -> str:
    words = code.replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else "Charge"


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


@dataclass(frozen=True)
class InvoiceLine:
    description: str
    amount_minor: int
    quantity: str = ""
    rate: str = ""


def invoice_lines(payload: dict[str, Any], total_minor: int) -> list[InvoiceLine]:
    """The lines QuickBooks will take for one invoice, always adding up to its total.

    Each positive charge line becomes a row. Quantity and rate are filled in only when
    quantity × rate is exactly the line amount (a minimum charge or a rounded rate would
    otherwise disagree with the amount in QuickBooks). If the invoice has a discount or any
    other adjustment, a line that isn't a positive charge, or lines that don't add up to the
    total, it becomes one line for the final total instead, because QuickBooks refuses
    negative lines.
    """
    raw = [line for line in payload.get("lines") or [] if isinstance(line, dict)]
    totals = payload.get("totals") or {}
    adjustments = int(totals.get("adjustments_minor") or 0)
    amounts = [int(line.get("amount_minor") or 0) for line in raw]
    clean = (
        raw
        and adjustments == 0
        and all(amount > 0 for amount in amounts)
        and sum(amounts) == total_minor
    )
    if not clean:
        names = ", ".join(charge_name(str(line.get("code") or "")) for line in raw) or "Charges"
        description = f"Towing services: {names}"
        discount = payload.get("discount") or {}
        if discount.get("amount_minor"):
            description += (
                f". Includes a {discount.get('percent')}% discount of "
                f"${dollars(int(discount['amount_minor']))}"
            )
        elif adjustments:
            description += f". Includes adjustments of ${dollars(adjustments)}"
        return [InvoiceLine(description=description, amount_minor=total_minor)]

    out = []
    for line, amount in zip(raw, amounts, strict=True):
        quantity = rate = ""
        try:
            qty = Decimal(str(line["billable_qty"])) if line.get("billable_qty") else None
            each = Decimal(str(line["rate"])) if line.get("rate") else None
        except (InvalidOperation, ValueError):
            qty = each = None
        if qty is not None and each is not None and qty * each == Decimal(amount) / 100:
            quantity, rate = _plain(qty), _plain(each)
        out.append(InvoiceLine(
            description=charge_name(str(line.get("code") or "")), amount_minor=amount,
            quantity=quantity, rate=rate,
        ))
    return out


def chunk(invoices: list[list[dict[str, str]]]) -> list[list[dict[str, str]]]:
    """Group invoices' rows into files within QuickBooks' per-file limits, never splitting
    one invoice across two files."""
    files: list[list[dict[str, str]]] = []
    rows: list[dict[str, str]] = []
    count = 0
    for invoice_rows in invoices:
        if rows and (
            count >= MAX_INVOICES_PER_FILE or len(rows) + len(invoice_rows) > MAX_ROWS_PER_FILE
        ):
            files.append(rows)
            rows, count = [], 0
        rows.extend(invoice_rows)
        count += 1
    if rows:
        files.append(rows)
    return files


def _csv(columns: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _readme(*, start: date, end: date, files: list[str], invoice_count: int,
            invoiced_minor: int, paid_minor: int, refunded_minor: int, payment_rows: int) -> str:
    lines = [
        "SMARTER TOW MANAGEMENT: QUICKBOOKS EXPORT",
        f"Dates: {start:%m/%d/%Y} to {end:%m/%d/%Y}",
        "",
        "TOTALS (these match the Reports page for the same dates)",
        f"  Invoices issued: {invoice_count}, totaling ${dollars(invoiced_minor)}",
        f"  Payments received: ${dollars(paid_minor)}",
        f"  Refunds paid out: ${dollars(refunded_minor)}",
        f"  Collected (payments less refunds): ${dollars(paid_minor - refunded_minor)}",
        "",
        "FILES",
    ]
    if files:
        lines += [f"  {name}: invoices to import into QuickBooks Online" for name in files]
    else:
        lines.append("  No invoices were issued in these dates, so there's no invoice file.")
    lines += [
        f"  payments-received.csv: {payment_rows} payments and refunds, for your records",
        "",
        "BEFORE THE FIRST IMPORT (once)",
        "  1. In QuickBooks Online, open Settings (the gear), then Account and settings,",
        "     then Sales. Turn on Custom transaction numbers, so QuickBooks keeps the call",
        "     numbers as the invoice numbers.",
        "  2. QuickBooks says it can't import invoices when sales tax is set up in the",
        "     company. These invoices have no sales tax lines.",
        "",
        "IMPORT THE INVOICES (each quickbooks-invoices file, one at a time)",
        "  1. Open Settings (the gear) and choose Import data, then Invoices.",
        "  2. Upload the file. Tick the box to add new customers if some aren't in",
        "     QuickBooks yet.",
        "  3. Match the columns if QuickBooks asks: InvoiceNo is the invoice number,",
        "     ItemAmount is the line amount. Pick the date format MM/DD/YYYY.",
        "  4. Check the summary and start the import.",
        "  Each invoice line goes to your default sales item, with the charge name in the",
        "  description. Customer names must match QuickBooks exactly, or a new customer is",
        "  made. Don't import the same file twice: QuickBooks would make the invoices again.",
        "",
        "PAYMENTS",
        "  QuickBooks Online's import has no option for payments. Record each one in",
        "  QuickBooks with New, then Receive payment, against its invoice, or match it to",
        "  the bank deposit in Banking. A refund is a negative amount in the payments file.",
        "",
        "QuickBooks Desktop uses a different import format (IIF) that this file is not.",
    ]
    return "\r\n".join(lines) + "\r\n"


def export(db: Session, actor: TenantContext, *, start: date, end: date) -> tuple[str, bytes]:
    """Build the zip for invoices issued and payments received from ``start`` to ``end``
    (the company's own calendar days). Returns ``(filename, zip_bytes)`` and records an
    audit event; the caller commits."""
    require_permission(db, actor, RECEIVABLES_VIEW)
    if not isinstance(start, date) or not isinstance(end, date):
        raise JobError("Pick a start and an end date.")
    if end < start:
        raise JobError("The end date is before the start date.")
    if (end - start).days + 1 > MAX_DAYS:
        raise JobError(f"Pick a range of {MAX_DAYS} days or fewer.")
    company_id = actor.company_id
    zone = _zone(db, company_id)
    first, after = _bounds(zone, start, end)

    invoices = list(db.scalars(
        select(PricingSnapshot).where(
            PricingSnapshot.company_id == company_id,
            PricingSnapshot.document_type == DocumentType.INVOICE_ISSUED.value,
            PricingSnapshot.created_at >= first,
            PricingSnapshot.created_at < after,
        ).order_by(PricingSnapshot.created_at, PricingSnapshot.seq)
    ))

    voided = select(InvoicePayment.voids_id).where(
        InvoicePayment.company_id == company_id,
        InvoicePayment.kind == PaymentKind.VOID.value,
        InvoicePayment.voids_id.is_not(None),
    )
    entries = list(db.scalars(
        select(InvoicePayment).where(
            InvoicePayment.company_id == company_id,
            InvoicePayment.kind.in_((PaymentKind.PAYMENT.value, PaymentKind.REFUND.value)),
            InvoicePayment.received_on >= start,
            InvoicePayment.received_on <= end,
            InvoicePayment.id.not_in(voided),
        ).order_by(InvoicePayment.received_on, InvoicePayment.seq)
    ))

    job_ids = {inv.job_id for inv in invoices} | {entry.job_id for entry in entries}
    jobs: dict[UUID, Job] = {}
    vehicles: dict[UUID, JobVehicle] = {}
    names: dict[UUID, str] = {}
    if job_ids:
        jobs = {job.id: job for job in db.scalars(
            select(Job).where(Job.company_id == company_id, Job.id.in_(job_ids))
        )}
        for vehicle in db.scalars(
            select(JobVehicle).where(
                JobVehicle.company_id == company_id, JobVehicle.job_id.in_(job_ids)
            )
        ):
            vehicles.setdefault(vehicle.job_id, vehicle)
        bill_to = {job.billing_customer_id or job.customer_id for job in jobs.values()} - {None}
        if bill_to:
            names = dict(db.execute(
                select(Customer.id, Customer.display_name).where(
                    Customer.company_id == company_id, Customer.id.in_(bill_to)
                )
            ).all())

    def customer(job: Job) -> str:
        cid = job.billing_customer_id or job.customer_id
        return safe_text(names.get(cid) if cid else None) or NO_CUSTOMER

    per_invoice: list[list[dict[str, str]]] = []
    invoiced = 0
    for inv in invoices:
        job = jobs[inv.job_id]
        issued_on = inv.created_at.astimezone(zone).date().strftime(DATE_FORMAT)
        memo = f"Smarter Tow call {job.number}"
        vehicle = _vehicle(vehicles.get(job.id))
        if vehicle:
            memo += f": {vehicle}"
        invoiced += inv.total_minor
        rows = []
        for line in invoice_lines(inv.payload, inv.total_minor):
            rows.append({
                "InvoiceNo": str(job.number), "Customer": customer(job),
                "InvoiceDate": issued_on, "DueDate": issued_on, "Terms": TERMS,
                "Memo": safe_text(memo), "Item(Product/Service)": "",
                "ItemDescription": safe_text(line.description),
                "ItemQuantity": line.quantity, "ItemRate": line.rate,
                "ItemAmount": dollars(line.amount_minor),
            })
        per_invoice.append(rows)

    paid = refunded = 0
    payment_rows = []
    for entry in entries:
        job = jobs[entry.job_id]
        is_refund = entry.kind == PaymentKind.REFUND.value
        if is_refund:
            refunded += entry.amount_minor
        else:
            paid += entry.amount_minor
        payment_rows.append({
            "Date": entry.received_on.strftime(DATE_FORMAT),
            "Type": "Refund" if is_refund else "Payment",
            "InvoiceNo": str(job.number), "Customer": customer(job),
            "Amount": dollars(-entry.amount_minor if is_refund else entry.amount_minor),
            "Method": METHOD_LABELS.get(entry.method or "", safe_text(entry.method)),
            "Reference": safe_text(entry.reference),
            "ReceivedFrom": safe_text(entry.payer_name),
        })

    invoice_files = chunk(per_invoice)
    file_names = [
        "quickbooks-invoices.csv" if len(invoice_files) == 1 else f"quickbooks-invoices-{n}.csv"
        for n in range(1, len(invoice_files) + 1)
    ]
    stamp = datetime.now(UTC).astimezone(zone).timetuple()[:6]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        def add(name: str, data: bytes) -> None:
            info = zipfile.ZipInfo(name, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)

        add("READ-ME-FIRST.txt", _readme(
            start=start, end=end, files=file_names, invoice_count=len(invoices),
            invoiced_minor=invoiced, paid_minor=paid, refunded_minor=refunded,
            payment_rows=len(payment_rows),
        ).encode("utf-8"))
        for name, rows in zip(file_names, invoice_files, strict=True):
            add(name, _csv(INVOICE_COLUMNS, rows))
        add("payments-received.csv", _csv(PAYMENT_COLUMNS, payment_rows))

    db.add(AuditEvent(
        company_id=company_id, actor_user_id=actor.user_id,
        action="reports.quickbooks_exported", target_type="company",
        target_id=str(company_id),
        details={
            "start": start.isoformat(), "end": end.isoformat(),
            "invoice_count": len(invoices), "invoice_files": len(invoice_files),
            "payment_rows": len(payment_rows),
        },
    ))
    db.flush()
    filename = f"smarter-tow-quickbooks-{start.isoformat()}-to-{end.isoformat()}.zip"
    return filename, buffer.getvalue()

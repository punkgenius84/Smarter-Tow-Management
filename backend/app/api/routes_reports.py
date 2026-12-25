"""Company reports: calls, money invoiced and collected, work per driver, and the
QuickBooks export (a download; the only write is its audit record)."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Query, Response

from app import quickbooks_export, reports
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, Out

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["reports"])


class CallCountsOut(Out):
    total: int
    completed: int
    cancelled: int
    unable_to_service: int
    open: int
    by_service: dict[str, int]


class MoneyOut(Out):
    invoiced_minor: int
    invoice_count: int
    paid_minor: int
    refunded_minor: int
    collected_minor: int
    outstanding_now_minor: int


class DriverRowOut(Out):
    driver_id: UUID
    name: str
    completed_calls: int
    invoiced_minor: int
    uninvoiced_calls: int


class DayOut(Out):
    date: date
    calls: int
    invoiced_minor: int
    collected_minor: int


class ReportOut(Out):
    start: date
    end: date
    calls: CallCountsOut
    money: MoneyOut
    drivers: list[DriverRowOut]
    days: list[DayOut]


@router.get("/reports/summary", response_model=ReportOut)
def report_summary(actor: Reader, db: DB, start: date = Query(...), end: date = Query(...)):
    return reports.summary(db, actor, start=start, end=end)


class QuickBooksExportIn(In):
    start: date
    end: date


@router.post("/reports/quickbooks-export")
def report_quickbooks_export(body: QuickBooksExportIn, actor: Writer, db: DB):
    """A zip of QuickBooks Online invoice import files plus a payments list for the range.

    A POST (with the CSRF token) because each export is recorded in the audit trail."""
    filename, data = quickbooks_export.export(db, actor, start=body.start, end=body.end)
    db.commit()
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )

"""Rate schedules, estimates and quotes, measurements, invoices and price-approval PINs.

Price-sensitive actions (publishing a schedule, an invoice discount) carry a manager/owner
PIN approval in the request body; the service verifies it in the same call, so the API
adds no way around it.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Query, Response, status

from app import job_invoicing as inv
from app import job_pricing as pricing
from app import job_routes
from app.api.deps import DB, Reader, Writer
from app.api.schemas import (
    AcceptIn,
    ApprovalIn,
    ApproverOut,
    DeadheadIn,
    DriverReportIn,
    EstimateIn,
    InvoiceIn,
    LineOut,
    MeasurementOut,
    OdometerCorrectionIn,
    OdometerIn,
    PinIn,
    PinRevokeIn,
    PreviewIn,
    PreviewOut,
    PriceIn,
    PublishIn,
    RateSheetOut,
    RouteChoiceIn,
    RouteOptionsOut,
    RouteStatusOut,
    RoutingEstimateIn,
    ScheduleDraftIn,
    ScheduleFromSheetIn,
    ScheduleOut,
    ScheduleRevisionIn,
    SnapshotOut,
)
from app.pin_recovery import send_pin_code
from app.price_approval import (
    PinApproval,
    PinCodeRejected,
    list_approvers,
    pin_code_required,
    request_pin_code,
    revoke_approval_pin,
    set_approval_pin,
)
from app.rate_sheets import draft_from_public_sheet, public_rate_sheets

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["dispatch: pricing"])
CREATED = status.HTTP_201_CREATED


def _approval(body: ApprovalIn | None) -> PinApproval | None:
    return PinApproval(body.approver_user_id, body.pin) if body is not None else None


def _measurements(body: PriceIn) -> dict | None:
    if body.measurements is None:
        return None
    return {name: m.model_dump() for name, m in body.measurements.items()}


def _str(value) -> str | None:
    return None if value is None else str(value)


# ------------------------------------------------------------------ rate schedules


@router.get("/rate-schedules", response_model=list[ScheduleOut])
def list_schedules(actor: Reader, db: DB, schedule_key: Annotated[str | None, Query()] = None):
    return pricing.list_schedules(db, actor, schedule_key=schedule_key)


@router.post("/rate-schedules", response_model=ScheduleOut, status_code=CREATED)
def draft_schedule(body: ScheduleDraftIn, actor: Writer, db: DB):
    draft = pricing.create_schedule_draft(db, actor, **body.model_dump())
    db.commit()
    return draft


@router.get("/rate-sheets", response_model=list[RateSheetOut])
def list_rate_sheets(actor: Reader, db: DB):
    """Neutral starting points a company can draft its first schedule from."""
    return public_rate_sheets()


@router.post("/rate-schedules/from-sheet", response_model=ScheduleOut, status_code=CREATED)
def draft_from_sheet(body: ScheduleFromSheetIn, actor: Writer, db: DB):
    """Draft a public rate sheet as this company's schedule (publish it separately)."""
    draft = draft_from_public_sheet(db, actor, **body.model_dump())
    db.commit()
    return draft


@router.post("/rate-schedules/revisions", response_model=ScheduleOut, status_code=CREATED)
def revise_item(body: ScheduleRevisionIn, actor: Writer, db: DB):
    """Draft the next version with one charge item changed (publish it separately)."""
    draft = pricing.revise_schedule_item(db, actor, **body.model_dump())
    db.commit()
    return draft


@router.post("/rate-schedules/{version_id}/publish", response_model=ScheduleOut)
def publish(version_id: UUID, body: PublishIn, actor: Writer, db: DB):
    row = pricing.publish_schedule(
        db, actor, version_id=version_id, approval=_approval(body.approval)
    )
    db.commit()
    return row


# ------------------------------------------------------------------ estimates and quotes


@router.post("/jobs/{job_id}/price-preview", response_model=PreviewOut)
def price_preview(job_id: UUID, body: PreviewIn, actor: Writer, db: DB):
    """Price a job without storing anything. A POST, so it needs CSRF like every mutation."""
    result = pricing.price_job(
        db,
        actor,
        job_id=job_id,
        loaded_miles=body.loaded_miles,
        loaded_miles_source=body.loaded_miles_source,
        priced_at=body.priced_at,
        measurements=_measurements(body),
    )
    return PreviewOut(
        lines=[
            LineOut(
                code=line.code,
                rule_id=line.rule_id,
                amount_minor=line.amount_minor,
                raw_qty=_str(line.raw_qty),
                billable_qty=_str(line.billable_qty),
                rate=_str(line.rate),
                explain=line.explain,
            )
            for line in result.lines
        ],
        subtotal_minor=result.subtotal_minor,
        adjustments_minor=result.adjustments_minor,
        total_minor=result.total_minor,
        currency=result.currency,
    )


@router.post("/jobs/{job_id}/estimates", response_model=SnapshotOut, status_code=CREATED)
def send_estimate(job_id: UUID, body: EstimateIn, actor: Writer, db: DB):
    estimate = pricing.send_estimate(
        db,
        actor,
        job_id=job_id,
        loaded_miles=body.loaded_miles,
        loaded_miles_source=body.loaded_miles_source,
        measurements=_measurements(body),
        idempotency_key=body.idempotency_key,
    )
    db.commit()
    return estimate


@router.post("/jobs/{job_id}/quote", response_model=SnapshotOut, status_code=CREATED)
def accept_quote(job_id: UUID, body: AcceptIn, actor: Writer, db: DB):
    quote = pricing.accept_quote(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return quote


@router.get("/jobs/{job_id}/pricing", response_model=list[SnapshotOut])
def pricing_history(job_id: UUID, actor: Reader, db: DB):
    """Every estimate, accepted quote and invoice for the job, in order."""
    return pricing.job_pricing_history(db, actor, job_id=job_id)


# ------------------------------------------------------------------ measurements


@router.get("/jobs/{job_id}/routes", response_model=RouteStatusOut)
def route_status(job_id: UUID, actor: Reader, db: DB):
    return job_routes.route_status(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/routes/lookup", response_model=RouteOptionsOut)
def route_lookup(job_id: UUID, actor: Writer, db: DB):
    # A POST with CSRF: each lookup spends the company's routing quota.
    return job_routes.route_options(db, actor, job_id=job_id)


@router.post("/jobs/{job_id}/routes/choose", response_model=RouteStatusOut)
def route_choose(job_id: UUID, body: RouteChoiceIn, actor: Writer, db: DB):
    result = job_routes.choose_route(db, actor, job_id=job_id, token=body.token)
    db.commit()
    return result


@router.get("/jobs/{job_id}/measurements", response_model=list[MeasurementOut])
def list_measurements(job_id: UUID, actor: Reader, db: DB):
    return inv.list_job_measurements(db, actor, job_id=job_id)


@router.post(
    "/jobs/{job_id}/measurements/odometer", response_model=MeasurementOut, status_code=CREATED
)
def record_odometer(job_id: UUID, body: OdometerIn, actor: Writer, db: DB):
    row = inv.record_odometer_reading(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


@router.post(
    "/jobs/{job_id}/measurements/odometer/corrections",
    response_model=MeasurementOut,
    status_code=CREATED,
)
def correct_odometer(job_id: UUID, body: OdometerCorrectionIn, actor: Writer, db: DB):
    row = inv.correct_odometer_reading(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


@router.post(
    "/jobs/{job_id}/measurements/routing-estimate",
    response_model=MeasurementOut,
    status_code=CREATED,
)
def record_routing_estimate(job_id: UUID, body: RoutingEstimateIn, actor: Writer, db: DB):
    row = inv.record_routing_estimate(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


@router.post(
    "/jobs/{job_id}/measurements/deadhead", response_model=MeasurementOut, status_code=CREATED
)
def record_deadhead(job_id: UUID, body: DeadheadIn, actor: Writer, db: DB):
    row = inv.record_deadhead_miles(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


@router.post(
    "/jobs/{job_id}/measurements/driver-reports", response_model=MeasurementOut, status_code=CREATED
)
def record_driver_report(job_id: UUID, body: DriverReportIn, actor: Writer, db: DB):
    row = inv.record_driver_report(db, actor, job_id=job_id, **body.model_dump())
    db.commit()
    return row


# ------------------------------------------------------------------ invoices


@router.post("/jobs/{job_id}/invoice", response_model=SnapshotOut, status_code=CREATED)
def issue_invoice(job_id: UUID, body: InvoiceIn, actor: Writer, db: DB):
    discount = body.discount
    invoice = inv.issue_invoice(
        db,
        actor,
        job_id=job_id,
        expected_version=body.expected_version,
        miles_source=body.miles_source,
        idempotency_key=body.idempotency_key,
        discount_percent=discount.percent if discount else None,
        discount_reason=discount.reason if discount else None,
        discount_approval=_approval(discount.approval) if discount else None,
    )
    db.commit()
    return invoice


# ------------------------------------------------------------------ price-approval PINs


@router.get("/approvers", response_model=list[ApproverOut])
def approvers(actor: Reader, db: DB):
    return list_approvers(db, actor)


@router.post("/me/approval-pin/code", status_code=status.HTTP_202_ACCEPTED)
def request_pin_code_email(actor: Writer, db: DB, background: BackgroundTasks) -> dict[str, str]:
    """Email a one-time code to your verified address for setting or changing your PIN."""
    email, code, hashed = request_pin_code(db, actor)
    db.commit()
    background.add_task(send_pin_code, actor.user_id, actor.company_id, email, code, hashed)
    return {"detail": "We've emailed you a code. It works once, for 10 minutes."}


@router.get("/me/approval-pin/requirements")
def pin_requirements(actor: Reader) -> dict[str, bool]:
    """What setting a PIN needs here (the screen shows the code step only when true)."""
    return {"email_code_required": pin_code_required()}


@router.put("/me/approval-pin", status_code=status.HTTP_204_NO_CONTENT)
def set_pin(body: PinIn, actor: Writer, db: DB) -> Response:
    try:
        set_approval_pin(
            db,
            actor,
            pin=body.pin,
            current_password=body.current_password,
            email_code=body.email_code,
        )
    except PinCodeRejected:
        db.commit()  # keep the counted try, so the 5-try limit holds
        raise
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/members/{membership_id}/approval-pin/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_pin(membership_id: UUID, body: PinRevokeIn, actor: Writer, db: DB) -> Response:
    revoke_approval_pin(db, actor, membership_id=membership_id, reason=body.reason)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

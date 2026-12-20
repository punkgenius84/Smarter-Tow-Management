"""Request and response bodies.

Money and measurements travel as **decimal strings** ("7.30"); JSON numbers are refused for
them (pydantic does not coerce a number into a ``str`` field), matching the services'
no-floats rule. Version numbers, IDs and timestamps are ordinary JSON types. Responses
expose stored fields only: no hashes, secrets or idempotency request fingerprints.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ customers


class ContactIn(In):
    kind: str
    value: str
    label: str | None = None
    sms_consent: bool = False


class CustomerIn(In):
    customer_type: str
    display_name: str
    contacts: list[ContactIn] = Field(default_factory=list)
    idempotency_key: str | None = None


class ContactOut(Out):
    id: UUID
    customer_id: UUID
    kind: str
    value: str
    label: str | None
    sms_consent: bool
    created_at: datetime


class CustomerOut(Out):
    id: UUID
    customer_type: str
    display_name: str
    created_at: datetime


class RouteChoiceIn(In):
    token: str = Field(max_length=2000)


class RouteOptionOut(Out):
    token: str
    miles: Decimal
    minutes: int
    summary: str
    differs_from_quote: bool


class RouteOptionsOut(Out):
    provider_label: str
    quoted_miles: Decimal | None
    options: list[RouteOptionOut]


class RouteStatusOut(Out):
    job_id: UUID
    routing_available: bool
    provider_label: str | None
    quoted_miles: Decimal | None
    routed_miles: Decimal | None
    routed_by: str | None
    needs_approval: bool


class CustomerHistoryRow(Out):
    job_id: UUID
    job_number: int
    received_at: datetime
    service_type: str
    status: str
    tow_authority: str | None
    pickup_address: str
    roles: list[str]
    invoiced_on: date | None
    total_minor: int | None
    paid_minor: int | None
    balance_minor: int | None
    payment_status: str | None


class ImportedCallRow(Out):
    id: UUID
    source_system: str
    call_ref: str | None
    call_date: date
    service: str | None
    pickup: str | None
    destination: str | None
    vehicle: str | None
    plate: str | None
    truck: str | None
    driver: str | None
    reason: str | None
    status: str | None
    total_minor: int | None
    paid_minor: int | None


class CustomerHistoryOut(Out):
    customer_id: UUID
    display_name: str
    shows_money: bool
    can_print_statement: bool = False
    owed_minor: int | None
    jobs: list[CustomerHistoryRow]
    # Past calls brought over from another system (history only; never in owed_minor).
    imported_calls: list[ImportedCallRow] = []


# ------------------------------------------------------------------ jobs


class JobIn(In):
    source: str
    service_type: str
    pickup_address: str
    tow_authority: str | None = None
    urgency: str | None = None
    customer_id: UUID | None = None
    billing_customer_id: UUID | None = None
    pickup_lat: str | None = None
    pickup_lng: str | None = None
    pickup_notes: str | None = None
    destination_address: str | None = None
    destination_lat: str | None = None
    destination_lng: str | None = None
    destination_notes: str | None = None
    requested_for: datetime | None = None
    vehicle: dict[str, Any] | None = None
    idempotency_key: str | None = None
    reported_at: datetime | None = None
    # Paper back-entry (issue #55): both or neither.
    received_at: datetime | None = None
    paper_ref: str | None = None


class JobDetailsIn(In):
    expected_version: int
    changes: dict[str, Any]
    reason: str | None = None
    # After dispatch, a change to what the accepted quote was priced on needs this.
    reprice: bool = False


class VehicleIn(In):
    expected_version: int
    vehicle: dict[str, Any]
    reason: str | None = None
    reprice: bool = False


class NoteIn(In):
    note: str
    idempotency_key: str | None = None


class StatusIn(In):
    expected_version: int
    to_status: str
    reason: str | None = None
    idempotency_key: str | None = None
    reported_at: datetime | None = None


class JobOut(Out):
    id: UUID
    number: int
    version: int
    source: str
    service_type: str
    tow_authority: str | None
    urgency: str | None
    status: str
    held_from_status: str | None
    customer_id: UUID | None
    billing_customer_id: UUID | None
    pickup_address: str
    pickup_lat: Decimal | None = None
    pickup_lng: Decimal | None = None
    pickup_notes: str | None
    destination_address: str | None
    destination_lat: Decimal | None = None
    destination_lng: Decimal | None = None
    destination_notes: str | None
    requested_for: datetime | None
    created_at: datetime
    updated_at: datetime
    received_at: datetime
    paper_ref: str | None


class LocateIn(In):
    expected_version: int


class LocateOut(Out):
    job: JobOut
    located: list[str]
    not_found: list[str]
    geocoder_label: str | None


class VehicleOut(Out):
    id: UUID
    job_id: UUID
    vin: str | None
    model_year: int | None
    make: str | None
    model: str | None
    color: str | None
    plate: str | None
    plate_state: str | None
    drivable: bool | None
    keys_present: bool | None
    condition_notes: str | None
    vehicle_class: str | None
    weight_lbs: int | None
    low_clearance: bool | None


class EventOut(Out):
    id: UUID
    seq: int
    event_type: str
    from_status: str | None
    to_status: str | None
    actor_user_id: UUID | None
    occurred_at: datetime
    reported_at: datetime | None
    payload: dict[str, Any]


# ------------------------------------------------------------------ fleet


class TruckIn(In):
    unit_number: str
    truck_class: str
    body_type: str
    has_winch: bool = False
    has_dollies: bool = False
    has_go_jacks: bool = False
    low_clearance_capable: bool = False
    max_tow_weight_lbs: int | None = None
    plate: str | None = None
    vin: str | None = None
    allow_unverified_vin: bool = False


class TruckStatusIn(In):
    status: str
    reason: str | None = None


class TruckOut(Out):
    id: UUID
    unit_number: str
    truck_class: str
    body_type: str
    has_winch: bool
    has_dollies: bool
    has_go_jacks: bool
    low_clearance_capable: bool
    max_tow_weight_lbs: int | None
    plate: str | None
    vin: str | None
    status: str


class DriverIn(In):
    membership_id: UUID
    phone: str | None = Field(default=None, max_length=40)
    license_class: str | None = None
    license_expires_on: date | None = None
    can_operate_light: bool = False
    can_operate_medium: bool = False
    can_operate_heavy: bool = False


class DriverUpdateIn(In):
    phone: str | None = Field(default=None, max_length=40)
    license_class: str | None = None
    license_expires_on: date | None = None
    can_operate_light: bool | None = None
    can_operate_medium: bool | None = None
    can_operate_heavy: bool | None = None
    reason: str = Field(max_length=500)


class MemberOut(Out):
    membership_id: UUID
    user_id: UUID
    display_name: str
    email: str
    status: str
    roles: list[str]
    driver_id: UUID | None


class DutyIn(In):
    status: str


class DriverOut(Out):
    id: UUID
    membership_id: UUID
    display_name: str
    phone: str | None = None
    license_class: str | None
    license_expires_on: date | None
    can_operate_light: bool
    can_operate_medium: bool
    can_operate_heavy: bool
    duty_status: str


# ------------------------------------------------------------------ assignments


class AssignIn(In):
    driver_id: UUID
    truck_id: UUID
    override_reason: str | None = None
    idempotency_key: str | None = None


class ReasonIn(In):
    reason: str


class TruckChangeIn(In):
    truck_id: UUID
    reason: str
    override_reason: str | None = None


class ActivateIn(In):
    truck_id: UUID | None = None
    override_reason: str | None = None


class QueueOrderIn(In):
    assignment_ids: list[UUID]


class AssignmentOut(Out):
    id: UUID
    job_id: UUID
    driver_id: UUID
    truck_id: UUID
    state: str
    queue_position: int | None
    suitability_override_reason: str | None
    assigned_at: datetime
    activated_at: datetime | None
    ended_at: datetime | None
    end_reason: str | None


# ------------------------------------------------------------------ pricing


class MeasurementValue(In):
    value: str
    source: str


class PriceIn(In):
    loaded_miles: str | None = None
    loaded_miles_source: str | None = None
    measurements: dict[str, MeasurementValue] | None = None


class PreviewIn(PriceIn):
    priced_at: datetime | None = None


class EstimateIn(PriceIn):
    """Send an estimate. A preview takes no key: it stores nothing."""

    idempotency_key: str | None = None


class AcceptIn(In):
    estimate_id: UUID
    expected_version: int


class ApprovalIn(In):
    """A manager's or owner's PIN approval for exactly this one change."""

    approver_user_id: UUID
    pin: str = Field(repr=False)


class ScheduleDraftIn(In):
    schedule_key: str
    service_types: list[str]
    effective_from: datetime
    rules: list[dict[str, Any]]
    time_windows: list[dict[str, Any]] = Field(default_factory=list)


class ScheduleFromSheetIn(In):
    name: str
    effective_from: datetime


class RateSheetOut(Out):
    name: str
    title: str
    schedule_key: str
    service_types: list[str]
    notes: str


class ScheduleRevisionIn(In):
    schedule_key: str
    rule_id: str
    effective_from: datetime
    reason: str
    amount: str | None = None
    rate: str | None = None
    included_qty: str | None = None


class PublishIn(In):
    approval: ApprovalIn


class ScheduleOut(Out):
    id: UUID
    schedule_key: str
    version: int
    layer: str
    currency: str
    service_types: list[str]
    effective_from: datetime
    status: str
    definition: dict[str, Any]
    content_sha256: str
    created_at: datetime
    published_at: datetime | None


class SnapshotOut(Out):
    id: UUID
    job_id: UUID
    document_type: str
    schedule_version_id: UUID
    source_snapshot_id: UUID | None
    engine_version: str
    total_minor: int
    currency: str
    payload_sha256: str
    payload: dict[str, Any]
    created_at: datetime


class LineOut(BaseModel):
    code: str
    rule_id: str
    amount_minor: int
    raw_qty: str | None
    billable_qty: str | None
    rate: str | None
    explain: str


class PreviewOut(BaseModel):
    lines: list[LineOut]
    subtotal_minor: int
    adjustments_minor: int
    total_minor: int
    currency: str


# ------------------------------------------------------------------ measurements and invoices


class OdometerIn(In):
    stage: Literal["loaded", "at_dest"]
    reading: str
    reason: str | None = None
    reported_at: datetime | None = None


class OdometerCorrectionIn(In):
    stage: Literal["loaded", "at_dest"]
    corrects_id: UUID
    reading: str
    reason: str


class RoutingEstimateIn(In):
    loaded_miles: str
    provider: str


class DeadheadIn(In):
    miles: str
    source: str


class DriverReportIn(In):
    kind: str
    value: str
    report_method: str
    reported_by_user_id: UUID | None = None
    reported_at: datetime | None = None


class MeasurementOut(Out):
    id: UUID
    job_id: UUID
    kind: str
    value: Decimal  # serialized as a decimal string
    provider: str | None
    source: str | None
    on_behalf_reason: str | None
    recorded_by_user_id: UUID | None
    recorded_at: datetime
    reported_at: datetime | None
    reported_by_user_id: UUID | None
    report_method: str | None
    supersedes_id: UUID | None
    correction_reason: str | None


class DiscountIn(In):
    percent: str
    reason: str
    approval: ApprovalIn


class InvoiceIn(In):
    expected_version: int
    miles_source: str | None = None
    idempotency_key: str | None = None
    discount: DiscountIn | None = None


# ------------------------------------------------------------------ PINs


class PinIn(In):
    pin: str = Field(repr=False)
    current_password: str = Field(repr=False)
    # Needed when the server sends mail: POST /me/approval-pin/code emails one.
    email_code: str | None = Field(default=None, max_length=20, repr=False)


class ApproverOut(Out):
    user_id: UUID
    display_name: str
    has_pin: bool


class PinRevokeIn(In):
    reason: str

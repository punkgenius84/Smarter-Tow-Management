"""Fleet service: trucks and driver profiles (docs/DISPATCH.md step 1).

Tenant-safe by construction: every function takes a ``TenantContext``, checks an explicit
permission through ``app.authz``, pins every query to ``actor.company_id``, and returns the
same "not found" error for missing rows and other companies' rows (no existence oracle).
Changes write an audit event. Functions flush but never commit.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.dispatch_validation import InvalidValue, normalize_phone, normalize_vin, vin_check_digit_ok
from app.errors import NotFound
from app.fleet_models import (
    Driver,
    DutyStatus,
    LicenseClass,
    Truck,
    TruckBody,
    TruckClass,
    TruckStatus,
)
from app.job_models import AssignmentState, JobAssignment
from app.models import AuditEvent, CompanyMembership, MembershipStatus, User
from app.tenant import TenantContext, scope_to_company

FLEET_VIEW = "fleet.view"
FLEET_MANAGE = "fleet.manage"


class FleetError(ValueError):
    """Invalid fleet request (not found in this company, duplicate, bad value)."""


class FleetNotFound(FleetError, NotFound):
    """The row isn't in this company: one answer for missing and other tenants' rows."""


def _audit(db: Session, actor: TenantContext, action: str, target_type: str, target_id, **details):
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details,
        )
    )


def _enum(value: str, kind: type, field: str) -> str:
    try:
        return kind(value).value
    except ValueError as exc:
        allowed = ", ".join(v.value for v in kind)
        raise FleetError(f"Invalid {field} {value!r}; expected one of: {allowed}.") from exc


# ------------------------------------------------------------------ trucks


def _truck_vin(raw: str | None, allow_unverified: bool) -> str | None:
    """Same VIN rule as a job's vehicle: shape always, check digit unless confirmed."""
    if raw is None or not raw.strip():
        return None
    try:
        vin = normalize_vin(raw)
    except InvalidValue as exc:
        raise FleetError(str(exc)) from exc
    if not vin_check_digit_ok(vin) and not allow_unverified:
        raise FleetError(
            "The VIN's check digit doesn't match. Re-check the VIN, or confirm it as "
            "recorded (some non-North American VINs have no check digit)."
        )
    return vin


def create_truck(
    db: Session,
    actor: TenantContext,
    *,
    unit_number: str,
    truck_class: str,
    body_type: str,
    has_winch: bool = False,
    has_dollies: bool = False,
    has_go_jacks: bool = False,
    low_clearance_capable: bool = False,
    max_tow_weight_lbs: int | None = None,
    plate: str | None = None,
    vin: str | None = None,
    allow_unverified_vin: bool = False,
) -> Truck:
    require_permission(db, actor, FLEET_MANAGE)
    vin = _truck_vin(vin, allow_unverified_vin)
    unit = unit_number.strip()
    if not unit:
        raise FleetError("Unit number is required.")
    if max_tow_weight_lbs is not None and max_tow_weight_lbs <= 0:
        raise FleetError("Max tow weight must be positive.")
    truck = Truck(
        company_id=actor.company_id,
        unit_number=unit,
        truck_class=_enum(truck_class, TruckClass, "truck class"),
        body_type=_enum(body_type, TruckBody, "body type"),
        has_winch=has_winch,
        has_dollies=has_dollies,
        has_go_jacks=has_go_jacks,
        low_clearance_capable=low_clearance_capable,
        max_tow_weight_lbs=max_tow_weight_lbs,
        plate=plate.strip().upper() if plate else None,
        vin=vin,
    )
    try:
        with db.begin_nested():
            db.add(truck)
            db.flush()
    except IntegrityError as exc:
        raise FleetError(f"Unit number {unit!r} already exists in this company.") from exc
    _audit(db, actor, "fleet.truck_created", "truck", truck.id, unit_number=unit)
    db.flush()
    return truck


def _company_truck(db: Session, actor: TenantContext, truck_id: UUID) -> Truck:
    truck = db.scalar(scope_to_company(select(Truck).where(Truck.id == truck_id), Truck, actor))
    if truck is None:
        raise FleetNotFound("Truck not found in this company.")
    return truck


def set_truck_status(
    db: Session, actor: TenantContext, *, truck_id: UUID, status: str, reason: str
) -> Truck:
    require_permission(db, actor, FLEET_MANAGE)
    if not reason.strip():
        raise FleetError("A reason is required to change truck status.")
    new_status = _enum(status, TruckStatus, "truck status")
    truck = db.scalar(scope_to_company(
        select(Truck).where(Truck.id == truck_id).with_for_update(), Truck, actor))
    if truck is None:
        raise FleetNotFound("Truck not found in this company.")
    if new_status == TruckStatus.IN_SERVICE.value and truck.status != new_status:
        from app.fleet_upkeep import open_out_of_service_defects  # noqa: PLC0415 (cycle)

        open_count = open_out_of_service_defects(db, actor.company_id, truck.id)
        if open_count:
            raise FleetError(
                f"This truck has {open_count} unresolved out-of-service defect(s). "
                "Resolve them before returning it to service."
            )
    if truck.status != new_status:
        old = truck.status
        truck.status = new_status
        _audit(db, actor, "fleet.truck_status_changed", "truck", truck.id,
               old=old, new=new_status, reason=reason.strip())
        db.flush()
    return truck


def list_trucks(db: Session, actor: TenantContext, *, in_service_only: bool = False) -> list[Truck]:
    require_permission(db, actor, FLEET_VIEW)
    stmt = select(Truck).order_by(Truck.unit_number)
    if in_service_only:
        stmt = stmt.where(Truck.status == TruckStatus.IN_SERVICE.value)
    return list(db.scalars(scope_to_company(stmt, Truck, actor)))


# ------------------------------------------------------------------ drivers


def create_driver_profile(
    db: Session,
    actor: TenantContext,
    *,
    membership_id: UUID,
    license_class: str | None = None,
    license_expires_on: date | None = None,
    can_operate_light: bool = True,
    can_operate_medium: bool = False,
    can_operate_heavy: bool = False,
    phone: str | None = None,
) -> Driver:
    require_permission(db, actor, FLEET_MANAGE)
    phone = _driver_phone(phone)
    # Lock the membership so a concurrent suspension can't commit between this check
    # and the insert (the database trigger enforces the same rule as a backstop).
    membership = db.scalar(
        scope_to_company(
            select(CompanyMembership).where(CompanyMembership.id == membership_id),
            CompanyMembership,
            actor,
        ).with_for_update()
    )
    if membership is None:
        raise FleetNotFound("Membership not found in this company.")
    if membership.status != MembershipStatus.ACTIVE.value:
        # Invited (not yet accepted), suspended and removed staff can't be provisioned as
        # operational drivers; same active-membership boundary as TenantContext.
        raise FleetError("Membership is not active.")
    driver = Driver(
        company_id=actor.company_id,
        membership_id=membership.id,
        license_class=_enum(license_class, LicenseClass, "license class")
        if license_class
        else None,
        license_expires_on=license_expires_on,
        can_operate_light=can_operate_light,
        can_operate_medium=can_operate_medium,
        can_operate_heavy=can_operate_heavy,
        phone=phone,
    )
    try:
        with db.begin_nested():
            db.add(driver)
            db.flush()
    except IntegrityError as exc:
        raise FleetError("This member already has a driver profile.") from exc
    _audit(db, actor, "fleet.driver_created", "driver", driver.id, membership_id=str(membership.id))
    db.flush()
    return driver


def _driver_phone(raw: object) -> str | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        raise FleetError("phone must be text.")
    try:
        return normalize_phone(raw)
    except InvalidValue as exc:
        raise FleetError(str(exc)) from exc


_DRIVER_EDITABLE = (
    "phone",
    "license_class",
    "license_expires_on",
    "can_operate_light",
    "can_operate_medium",
    "can_operate_heavy",
)


def update_driver_profile(
    db: Session,
    actor: TenantContext,
    *,
    driver_id: UUID,
    changes: dict[str, object],
    reason: str,
) -> Driver:
    """Correct a driver profile's phone, license and truck-class qualifications.

    Only the fields in ``_DRIVER_EDITABLE``. A reason is required and the old and new
    values go in the audit trail. A driver on an active job keeps the qualification for
    that job's truck: remove it only after the job ends or the truck is changed. The
    driver's name comes from their account and active/inactive from their company
    membership (Team page), so neither is edited here.
    """
    require_permission(db, actor, FLEET_MANAGE)
    cleaned = (reason or "").strip()
    if not cleaned:
        raise FleetError("A reason is required to change a driver profile.")
    if len(cleaned) > 500:
        raise FleetError("The reason can be at most 500 characters.")
    unknown = sorted(set(changes) - set(_DRIVER_EDITABLE))
    if unknown:
        raise FleetError(f"These driver fields can't be edited here: {', '.join(unknown)}.")
    driver = db.scalar(
        scope_to_company(
            select(Driver).where(Driver.id == driver_id).with_for_update(), Driver, actor
        )
    )
    if driver is None:
        raise FleetNotFound("Driver not found in this company.")
    wanted: dict[str, object] = {}
    for field, value in changes.items():
        if field == "phone":
            value = _driver_phone(value)
        elif field == "license_class":
            value = _enum(value, LicenseClass, "license class") if value else None
        elif field == "license_expires_on":
            if value is not None and not isinstance(value, date):
                raise FleetError("license_expires_on must be a date.")
        elif not isinstance(value, bool):
            raise FleetError(f"{field} must be true or false.")
        wanted[field] = value
    if not any(
        wanted.get(f"can_operate_{c}", getattr(driver, f"can_operate_{c}"))
        for c in ("light", "medium", "heavy")
    ):
        raise FleetError("A driver must be able to operate at least one truck class.")
    active = db.scalar(
        select(JobAssignment).where(
            JobAssignment.company_id == actor.company_id,
            JobAssignment.driver_id == driver.id,
            JobAssignment.state == AssignmentState.ACTIVE.value,
        )
    )
    if active is not None and active.truck_id is not None:
        truck = db.scalar(
            select(Truck).where(
                Truck.company_id == actor.company_id, Truck.id == active.truck_id
            )
        )
        if truck is not None and wanted.get(f"can_operate_{truck.truck_class}") is False:
            raise FleetError(
                f"This driver is on an active job with {truck.truck_class}-duty truck "
                f"{truck.unit_number}. Change the truck or finish the job first."
            )
    diff = {
        field: {"old": _plain(getattr(driver, field)), "new": _plain(value)}
        for field, value in wanted.items()
        if getattr(driver, field) != value
    }
    if not diff:
        return driver
    for field, value in wanted.items():
        setattr(driver, field, value)
    _audit(db, actor, "fleet.driver_updated", "driver", driver.id, changes=diff, reason=cleaned)
    db.flush()
    return driver


def _plain(value: object) -> object:
    return value.isoformat() if isinstance(value, date) else value


def _company_driver(db: Session, actor: TenantContext, driver_id: UUID) -> Driver:
    driver = db.scalar(
        scope_to_company(select(Driver).where(Driver.id == driver_id), Driver, actor)
    )
    if driver is None:
        raise FleetNotFound("Driver not found in this company.")
    return driver


def set_duty_status(
    db: Session, actor: TenantContext, *, driver_id: UUID, status: str
) -> Driver:
    """A driver may change their own duty status; anyone else needs ``fleet.manage``."""
    driver = _company_driver(db, actor, driver_id)
    if driver.membership_id != actor.membership_id:
        require_permission(db, actor, FLEET_MANAGE)
    new_status = _enum(status, DutyStatus, "duty status")
    if new_status == DutyStatus.ON_DUTY.value:
        # Same lock order as a suspension (membership, then driver). A suspension that
        # commits later takes the driver off duty via the database trigger.
        membership_status = db.scalar(
            select(CompanyMembership.status)
            .where(
                CompanyMembership.id == driver.membership_id,
                CompanyMembership.company_id == actor.company_id,
            )
            .with_for_update()
        )
        if membership_status != MembershipStatus.ACTIVE.value:
            raise FleetError("Only drivers with an active membership can go on duty.")
    elif driver.duty_status == DutyStatus.ON_DUTY.value:
        # Driver row lock serializes with assignment activation (job → driver → truck), so
        # a job can't be activated for a driver in the middle of going off duty (§8).
        db.execute(select(Driver.id).where(Driver.id == driver.id).with_for_update())
        active = db.scalar(
            select(JobAssignment.id).where(
                JobAssignment.company_id == actor.company_id,
                JobAssignment.driver_id == driver.id,
                JobAssignment.state == AssignmentState.ACTIVE.value,
            )
        )
        if active is not None:
            raise FleetError(
                "This driver has an active job. Complete it or move it to another driver "
                "before going off duty."
            )
    if driver.duty_status != new_status:
        old = driver.duty_status
        driver.duty_status = new_status
        _audit(db, actor, "fleet.duty_status_changed", "driver", driver.id,
               old=old, new=new_status, self_service=driver.membership_id == actor.membership_id)
        db.flush()
    return driver


def list_drivers(
    db: Session, actor: TenantContext, *, on_duty_only: bool = False
) -> list[Driver]:
    require_permission(db, actor, FLEET_VIEW)
    stmt = select(Driver).order_by(Driver.created_at)
    if on_duty_only:
        stmt = stmt.where(Driver.duty_status == DutyStatus.ON_DUTY.value)
    return list(db.scalars(scope_to_company(stmt, Driver, actor)))


def driver_response_rows(
    db: Session, actor: TenantContext, drivers: list[Driver]
) -> list[dict[str, object]]:
    """Serialize driver profiles with names from this tenant's memberships."""
    if not drivers:
        return []
    membership_ids = [driver.membership_id for driver in drivers]
    names = dict(
        db.execute(
            scope_to_company(
                select(CompanyMembership.id, User.display_name)
                .join(User, User.id == CompanyMembership.user_id)
                .where(CompanyMembership.id.in_(membership_ids)),
                CompanyMembership,
                actor,
            )
        ).all()
    )
    if len(names) != len(set(membership_ids)):
        raise FleetNotFound("Driver membership not found in this company.")
    return [
        {
            "id": driver.id,
            "membership_id": driver.membership_id,
            "display_name": names[driver.membership_id],
            "phone": driver.phone,
            "license_class": driver.license_class,
            "license_expires_on": driver.license_expires_on,
            "can_operate_light": driver.can_operate_light,
            "can_operate_medium": driver.can_operate_medium,
            "can_operate_heavy": driver.can_operate_heavy,
            "duty_status": driver.duty_status,
        }
        for driver in drivers
    ]

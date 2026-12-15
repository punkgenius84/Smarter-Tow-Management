"""Fleet persistence models: trucks and driver profiles (docs/DISPATCH.md §2, step 1).

Both tables are tenant-owned (``company_id NOT NULL``) and expose ``UNIQUE (id, company_id)``
so later dispatch tables (jobs, assignments) can reference them with composite foreign
keys. A driver profile references its membership through ``(membership_id, company_id)``,
so PostgreSQL rejects a profile that points at another company's member.
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class TruckClass(enum.StrEnum):
    LIGHT = "light"
    MEDIUM = "medium"
    HEAVY = "heavy"


class TruckBody(enum.StrEnum):
    ROLLBACK = "rollback"
    WHEEL_LIFT = "wheel_lift"
    INTEGRATED = "integrated"
    HEAVY_WRECKER = "heavy_wrecker"
    SERVICE_VEHICLE = "service_vehicle"


class TruckStatus(enum.StrEnum):
    IN_SERVICE = "in_service"
    OUT_OF_SERVICE = "out_of_service"


class DutyStatus(enum.StrEnum):
    ON_DUTY = "on_duty"
    OFF_DUTY = "off_duty"


class LicenseClass(enum.StrEnum):
    """Florida driver-license classes (A/B/C commercial, E non-commercial)."""

    A = "A"
    B = "B"
    C = "C"
    E = "E"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Truck(Base):
    __tablename__ = "trucks"
    __table_args__ = (
        UniqueConstraint("company_id", "unit_number", name="uq_truck_company_unit"),
        UniqueConstraint("id", "company_id", name="uq_truck_id_company"),
        CheckConstraint(_in("truck_class", TruckClass), name="ck_truck_class"),
        CheckConstraint(_in("body_type", TruckBody), name="ck_truck_body_type"),
        CheckConstraint(_in("status", TruckStatus), name="ck_truck_status"),
        CheckConstraint(
            "max_tow_weight_lbs IS NULL OR max_tow_weight_lbs > 0",
            name="ck_truck_max_tow_weight_positive",
        ),
        CheckConstraint("btrim(unit_number) <> ''", name="ck_truck_unit_number_present"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    unit_number: Mapped[str] = mapped_column(String(40), nullable=False)
    truck_class: Mapped[str] = mapped_column(String(20), nullable=False)
    body_type: Mapped[str] = mapped_column(String(30), nullable=False)
    has_winch: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    has_dollies: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    has_go_jacks: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    low_clearance_capable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    max_tow_weight_lbs: Mapped[int | None] = mapped_column(Integer, nullable=True)
    plate: Mapped[str | None] = mapped_column(String(20), nullable=True)
    vin: Mapped[str | None] = mapped_column(String(17), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=text("'in_service'::character varying"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


class Driver(Base):
    """Driver profile for one company membership (one profile per membership)."""

    __tablename__ = "drivers"
    __table_args__ = (
        UniqueConstraint("membership_id", name="uq_driver_membership"),
        UniqueConstraint("id", "company_id", name="uq_driver_id_company"),
        ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_driver_membership_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("duty_status", DutyStatus), name="ck_driver_duty_status"),
        CheckConstraint(
            "license_class IS NULL OR " + _in("license_class", LicenseClass),
            name="ck_driver_license_class",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    membership_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    license_class: Mapped[str | None] = mapped_column(String(2), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    license_expires_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    can_operate_light: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    can_operate_medium: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    can_operate_heavy: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    duty_status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=text("'off_duty'::character varying"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("now()"), nullable=False
    )


# ------------------------------------------------------------------ upkeep (Milestone 4)
#
# Inspections, defects, defect resolutions, maintenance and truck documents are append-only
# records (trigger + runtime grants, like ``job_measurements``). A defect is "open" until a
# resolution row exists for it. Each table references its truck through ``(truck_id,
# company_id)``, so PostgreSQL rejects a row pointing at another company's truck.


class InspectionKind(enum.StrEnum):
    PRE_TRIP = "pre_trip"
    POST_TRIP = "post_trip"


class DefectSeverity(enum.StrEnum):
    MINOR = "minor"
    OUT_OF_SERVICE = "out_of_service"


class TruckDocumentKind(enum.StrEnum):
    INSURANCE = "insurance"
    REGISTRATION = "registration"
    OTHER = "other"


def _truck_fk(table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["truck_id", "company_id"], ["trucks.id", "trucks.company_id"],
        name=f"fk_{table}_truck_company", ondelete="RESTRICT",
    )


def _company_fk() -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False
    )


def _user_fk(nullable: bool = False) -> Mapped[uuid.UUID]:
    return mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=nullable
    )


def _created() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), server_default=text("clock_timestamp()"), nullable=False
    )


class TruckInspection(Base):
    __tablename__ = "truck_inspections"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_truck_inspection_id_company"),
        _truck_fk("truck_inspections"),
        CheckConstraint(_in("kind", InspectionKind), name="ck_truck_inspection_kind"),
        CheckConstraint(
            "odometer IS NULL OR (odometer >= 0 AND odometer <= 9999999)",
            name="ck_truck_inspection_odometer",
        ),
        CheckConstraint("jsonb_typeof(items) = 'array'", name="ck_truck_inspection_items"),
        Index("ix_truck_inspections_company_truck", "company_id", "truck_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_fk()
    truck_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    items: Mapped[list] = mapped_column(JSONB, nullable=False)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    inspected_by_user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[datetime] = _created()


class TruckDefect(Base):
    __tablename__ = "truck_defects"
    __table_args__ = (
        UniqueConstraint("id", "company_id", name="uq_truck_defect_id_company"),
        _truck_fk("truck_defects"),
        ForeignKeyConstraint(
            ["inspection_id", "company_id"],
            ["truck_inspections.id", "truck_inspections.company_id"],
            name="fk_truck_defects_inspection_company", ondelete="RESTRICT",
        ),
        CheckConstraint(_in("severity", DefectSeverity), name="ck_truck_defect_severity"),
        CheckConstraint("btrim(description) <> ''", name="ck_truck_defect_description"),
        Index("ix_truck_defects_company_truck", "company_id", "truck_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_fk()
    truck_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    inspection_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    item: Mapped[str | None] = mapped_column(String(40), nullable=True)
    description: Mapped[str] = mapped_column(String(1000), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    reported_by_user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[datetime] = _created()


class TruckDefectResolution(Base):
    __tablename__ = "truck_defect_resolutions"
    __table_args__ = (
        UniqueConstraint("defect_id", name="uq_truck_defect_resolution_defect"),
        ForeignKeyConstraint(
            ["defect_id", "company_id"], ["truck_defects.id", "truck_defects.company_id"],
            name="fk_truck_defect_resolutions_defect_company", ondelete="RESTRICT",
        ),
        CheckConstraint("btrim(note) <> ''", name="ck_truck_defect_resolution_note"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_fk()
    defect_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    note: Mapped[str] = mapped_column(String(1000), nullable=False)
    resolved_by_user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[datetime] = _created()


class TruckMaintenance(Base):
    __tablename__ = "truck_maintenance"
    __table_args__ = (
        _truck_fk("truck_maintenance"),
        CheckConstraint("btrim(work) <> ''", name="ck_truck_maintenance_work"),
        CheckConstraint(
            "odometer IS NULL OR (odometer >= 0 AND odometer <= 9999999)",
            name="ck_truck_maintenance_odometer",
        ),
        CheckConstraint(
            "next_due_odometer IS NULL OR (next_due_odometer >= 0 "
            "AND next_due_odometer <= 9999999)",
            name="ck_truck_maintenance_next_due_odometer",
        ),
        CheckConstraint(
            "cost_minor IS NULL OR (cost_minor >= 0 AND cost_minor <= 100000000)",
            name="ck_truck_maintenance_cost",
        ),
        Index("ix_truck_maintenance_company_truck", "company_id", "truck_id", "performed_on"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_fk()
    truck_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    performed_on: Mapped[date] = mapped_column(Date, nullable=False)
    work: Mapped[str] = mapped_column(String(500), nullable=False)
    odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    vendor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    cost_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notes: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    next_due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    next_due_odometer: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recorded_by_user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[datetime] = _created()


class TruckDocument(Base):
    """An insurance policy, registration or other dated document. The newest row per
    ``(truck, kind)`` is the current one; earlier rows stay as history."""

    __tablename__ = "truck_documents"
    __table_args__ = (
        _truck_fk("truck_documents"),
        CheckConstraint(_in("kind", TruckDocumentKind), name="ck_truck_document_kind"),
        CheckConstraint("btrim(reference) <> ''", name="ck_truck_document_reference"),
        Index("ix_truck_documents_company_truck", "company_id", "truck_id", "kind", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = _company_fk()
    truck_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    reference: Mapped[str] = mapped_column(String(160), nullable=False)
    label: Mapped[str | None] = mapped_column(String(160), nullable=True)
    expires_on: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_by_user_id: Mapped[uuid.UUID] = _user_fk()
    created_at: Mapped[datetime] = _created()

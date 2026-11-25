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
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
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

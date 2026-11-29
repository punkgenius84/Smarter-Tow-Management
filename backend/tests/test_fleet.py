"""Fleet service tests (trucks, driver profiles) against migrated PostgreSQL."""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, provision_company_roles, sync_permission_catalog
from app.fleet import (
    FleetError,
    create_driver_profile,
    create_truck,
    list_drivers,
    list_trucks,
    set_duty_status,
    set_truck_status,
)
from app.fleet_models import Driver, Truck
from app.models import AuditEvent, Company, CompanyMembership, MembershipRole, Role, User
from app.tenant import TenantContext, load_active_membership


@pytest.fixture
def catalog(db: Session) -> None:
    sync_permission_catalog(db)


def company(db: Session, slug: str) -> Company:
    c = Company(name=slug.title(), slug=slug)
    db.add(c)
    db.flush()
    provision_company_roles(db, company_id=c.id, actor_user_id=None)
    return c


def member(db: Session, c: Company, email: str, *roles: str) -> CompanyMembership:
    u = User(email=email, display_name=email.split("@")[0])
    db.add(u)
    db.flush()
    m = CompanyMembership(company_id=c.id, user_id=u.id, status="active")
    db.add(m)
    db.flush()
    for key in roles:
        role = db.scalar(select(Role).where(Role.company_id == c.id, Role.key == key))
        db.add(MembershipRole(company_id=c.id, membership_id=m.id, role_id=role.id))
    db.flush()
    return m


def ctx(db: Session, m: CompanyMembership) -> TenantContext:
    return load_active_membership(db, user_id=m.user_id, company_id=m.company_id)


def actions(db: Session, company_id) -> list[str]:
    return list(db.scalars(select(AuditEvent.action).where(AuditEvent.company_id == company_id)))


# ------------------------------------------------------------------ trucks


def test_owner_creates_truck_with_normalized_fields_and_audit(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    t = create_truck(
        db, owner, unit_number=" 12 ", truck_class="light", body_type="rollback",
        has_winch=True, low_clearance_capable=True, max_tow_weight_lbs=10000,
        plate="abc123", vin="1hgcm82633a004352",
    )
    assert (t.unit_number, t.plate, t.vin, t.status) == ("12", "ABC123", "1HGCM82633A004352",
                                                        "in_service")
    assert "fleet.truck_created" in actions(db, a.id)


def test_dispatcher_can_view_but_not_manage_fleet(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    dispatcher = ctx(db, member(db, a, "d@a.test", "dispatcher"))
    create_truck(db, owner, unit_number="1", truck_class="light", body_type="wheel_lift")
    assert [t.unit_number for t in list_trucks(db, dispatcher)] == ["1"]
    with pytest.raises(PermissionDenied):
        create_truck(db, dispatcher, unit_number="2", truck_class="light", body_type="rollback")


def test_driver_role_cannot_view_fleet(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    driver = ctx(db, member(db, a, "dr@a.test", "driver"))
    with pytest.raises(PermissionDenied):
        list_trucks(db, driver)


def test_unit_number_unique_per_company_but_reusable_across_companies(db: Session, catalog):
    a, b = company(db, "a-towing"), company(db, "b-towing")
    owner_a = ctx(db, member(db, a, "o@a.test", "owner"))
    owner_b = ctx(db, member(db, b, "o@b.test", "owner"))
    create_truck(db, owner_a, unit_number="7", truck_class="light", body_type="rollback")
    create_truck(db, owner_b, unit_number="7", truck_class="heavy", body_type="heavy_wrecker")
    with pytest.raises(FleetError, match="already exists"):
        create_truck(db, owner_a, unit_number="7", truck_class="light", body_type="rollback")


@pytest.mark.parametrize(
    ("field", "value"),
    [("truck_class", "jumbo"), ("body_type", "flatbed_spaceship")],
)
def test_invalid_truck_values_rejected(db: Session, catalog, field: str, value: str) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    kwargs = {"unit_number": "1", "truck_class": "light", "body_type": "rollback", field: value}
    with pytest.raises(FleetError, match="Invalid"):
        create_truck(db, owner, **kwargs)


def test_database_constraints_backstop_service_validation(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    for column, value in (("truck_class", "jumbo"), ("max_tow_weight_lbs", -5),
                          ("unit_number", "   ")):
        values = {"truck_class": "light", "max_tow_weight_lbs": None, "unit_number": "9"}
        values[column] = value
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO trucks (id, company_id, unit_number, truck_class, body_type, "
                    "max_tow_weight_lbs) VALUES (:id, :c, :u, :tc, 'rollback', :w)"
                ),
                {"id": uuid.uuid4(), "c": a.id, "u": values["unit_number"],
                 "tc": values["truck_class"], "w": values["max_tow_weight_lbs"]},
            )


def test_truck_status_change_requires_reason_and_is_audited(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    t = create_truck(db, owner, unit_number="3", truck_class="medium", body_type="integrated")
    with pytest.raises(FleetError, match="reason"):
        set_truck_status(db, owner, truck_id=t.id, status="out_of_service", reason=" ")
    set_truck_status(db, owner, truck_id=t.id, status="out_of_service", reason="hydraulic leak")
    assert list_trucks(db, owner, in_service_only=True) == []
    assert "fleet.truck_status_changed" in actions(db, a.id)


def test_cannot_touch_another_companys_truck(db: Session, catalog) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    owner_a = ctx(db, member(db, a, "o@a.test", "owner"))
    owner_b = ctx(db, member(db, b, "o@b.test", "owner"))
    tb = create_truck(db, owner_b, unit_number="1", truck_class="light", body_type="rollback")
    with pytest.raises(FleetError, match="not found in this company"):
        set_truck_status(db, owner_a, truck_id=tb.id, status="out_of_service", reason="x")
    assert [t.unit_number for t in list_trucks(db, owner_a)] == []
    assert db.get(Truck, tb.id).status == "in_service"


# ------------------------------------------------------------------ drivers


def test_driver_profile_for_own_company_member(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    dm = member(db, a, "dr@a.test", "driver")
    d = create_driver_profile(db, owner, membership_id=dm.id, license_class="E",
                              can_operate_medium=True)
    assert (d.duty_status, d.license_class, d.can_operate_medium) == ("off_duty", "E", True)
    with pytest.raises(FleetError, match="already has"):
        create_driver_profile(db, owner, membership_id=dm.id)
    assert "fleet.driver_created" in actions(db, a.id)


@pytest.mark.parametrize("status", ["invited", "suspended", "removed"])
def test_driver_profile_requires_active_membership(db: Session, catalog, status: str) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    dm = member(db, a, "dr@a.test", "driver")
    dm.status = status
    db.flush()
    with pytest.raises(FleetError, match="not active"):
        create_driver_profile(db, owner, membership_id=dm.id)
    assert db.scalar(select(Driver).where(Driver.membership_id == dm.id)) is None


@pytest.mark.parametrize("status", ["suspended", "removed"])
def test_inactive_member_cannot_be_put_on_duty(db: Session, catalog, status: str) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    dm = member(db, a, "dr@a.test", "driver")
    d = create_driver_profile(db, owner, membership_id=dm.id)
    dm.status = status
    db.flush()
    with pytest.raises(FleetError, match="active membership"):
        set_duty_status(db, owner, driver_id=d.id, status="on_duty")
    assert set_duty_status(db, owner, driver_id=d.id, status="off_duty").duty_status == "off_duty"


def test_cannot_create_driver_profile_for_other_companys_member(db: Session, catalog) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    owner_a = ctx(db, member(db, a, "o@a.test", "owner"))
    bm = member(db, b, "dr@b.test", "driver")
    with pytest.raises(FleetError, match="not found in this company"):
        create_driver_profile(db, owner_a, membership_id=bm.id)


def test_composite_fk_rejects_cross_company_driver_profile_in_raw_sql(db: Session, catalog):
    a, b = company(db, "a-towing"), company(db, "b-towing")
    bm = member(db, b, "dr@b.test", "driver")
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(
            text("INSERT INTO drivers (id, company_id, membership_id) VALUES (:i, :c, :m)"),
            {"i": uuid.uuid4(), "c": a.id, "m": bm.id},  # A's company, B's member
        )


def test_invalid_license_class_rejected(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    dm = member(db, a, "dr@a.test", "driver")
    with pytest.raises(FleetError, match="license class"):
        create_driver_profile(db, owner, membership_id=dm.id, license_class="Z")


def test_driver_sets_own_duty_status_but_not_others(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    owner = ctx(db, member(db, a, "o@a.test", "owner"))
    m1, m2 = member(db, a, "d1@a.test", "driver"), member(db, a, "d2@a.test", "driver")
    d1 = create_driver_profile(db, owner, membership_id=m1.id)
    d2 = create_driver_profile(db, owner, membership_id=m2.id)
    me = ctx(db, m1)
    assert set_duty_status(db, me, driver_id=d1.id, status="on_duty").duty_status == "on_duty"
    with pytest.raises(PermissionDenied):
        set_duty_status(db, me, driver_id=d2.id, status="on_duty")
    set_duty_status(db, owner, driver_id=d2.id, status="on_duty")  # manager may
    assert {d.id for d in list_drivers(db, owner, on_duty_only=True)} == {d1.id, d2.id}
    assert actions(db, a.id).count("fleet.duty_status_changed") == 2


def test_driver_lists_are_tenant_scoped(db: Session, catalog) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    owner_a = ctx(db, member(db, a, "o@a.test", "owner"))
    owner_b = ctx(db, member(db, b, "o@b.test", "owner"))
    create_driver_profile(db, owner_b, membership_id=member(db, b, "x@b.test").id)
    assert list_drivers(db, owner_a) == []
    assert db.scalar(select(Driver.company_id)) == b.id

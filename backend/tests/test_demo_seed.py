"""Synthetic demo seed (``python -m app.demo_seed``): environment gate, fail-closed, scope."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import provision_company_roles, sync_permission_catalog
from app.demo_seed import DemoSeedRefused, main, seed_demo_company
from app.fleet import create_truck
from app.fleet_models import Driver, Truck
from app.job_models import Customer
from app.models import AuditEvent, Company, CompanyMembership, MembershipRole, Role, User
from app.pricing_models import RateScheduleVersion
from app.rate_sheets import available_rate_sheets, load_rate_sheet
from app.tenant import load_active_membership

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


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


def rows(db: Session, model, company_id) -> list:
    return list(db.scalars(select(model).where(model.company_id == company_id)))


def test_seed_creates_demo_rows_through_services(db: Session, catalog) -> None:
    c = company(db, "demo-towing")
    owner = member(db, c, "owner@demo.example", "owner")
    result = seed_demo_company(
        db, company_slug="demo-towing", owner_email=" Owner@Demo.Example ", env="development",
        now=NOW,
    )
    trucks = rows(db, Truck, c.id)
    assert sorted(t.unit_number for t in trucks) == ["D-101", "D-201"]
    assert {t.id for t in trucks} == set(result.truck_ids)
    (driver,) = rows(db, Driver, c.id)
    assert driver.id == result.driver_id and driver.membership_id == owner.id
    assert driver.can_operate_light and driver.can_operate_medium and not driver.can_operate_heavy
    customers = rows(db, Customer, c.id)
    assert len(customers) == 2 and all("Sample" in x.display_name for x in customers)
    (schedule,) = rows(db, RateScheduleVersion, c.id)
    assert schedule.id == result.rate_schedule_id
    assert schedule.status == "draft" and schedule.schedule_key == "sample-starter"
    # Same audit trail as the API, attributed to the owner.
    audit = rows(db, AuditEvent, c.id)
    assert {"fleet.truck_created", "fleet.driver_created"} <= {a.action for a in audit}
    assert all(a.actor_user_id == owner.user_id for a in audit if a.action.startswith("fleet."))


@pytest.mark.parametrize("env", ["staging", "production"])
def test_refuses_outside_development_and_test(db: Session, catalog, env: str) -> None:
    c = company(db, "strict-towing")
    member(db, c, "owner@strict.example", "owner")
    with pytest.raises(DemoSeedRefused, match="only for development and test"):
        seed_demo_company(
            db, company_slug="strict-towing", owner_email="owner@strict.example", env=env
        )
    assert rows(db, Truck, c.id) == []


def test_refuses_when_company_has_data(db: Session, catalog) -> None:
    c = company(db, "busy-towing")
    m = member(db, c, "owner@busy.example", "owner")
    actor = load_active_membership(db, user_id=m.user_id, company_id=c.id)
    create_truck(db, actor, unit_number="7", truck_class="light", body_type="rollback")
    with pytest.raises(DemoSeedRefused, match="already has trucks"):
        seed_demo_company(db, company_slug="busy-towing", owner_email="owner@busy.example",
                          env="test")
    assert len(rows(db, Truck, c.id)) == 1


def test_refuses_unknown_company_or_non_member(db: Session, catalog) -> None:
    a = company(db, "a-towing")
    b = company(db, "b-towing")
    member(db, a, "owner@a.example", "owner")
    member(db, b, "owner@b.example", "owner")
    with pytest.raises(DemoSeedRefused, match="No such company"):
        seed_demo_company(db, company_slug="nope", owner_email="owner@a.example", env="test")
    # A member of another company can't seed this one (tenant boundary).
    with pytest.raises(DemoSeedRefused, match="No such company"):
        seed_demo_company(db, company_slug="b-towing", owner_email="owner@a.example", env="test")
    assert rows(db, Truck, b.id) == []


def test_requires_fleet_permission(db: Session, catalog) -> None:
    from app.authz import PermissionDenied

    c = company(db, "perm-towing")
    member(db, c, "driver@perm.example", "driver")
    with pytest.raises(PermissionDenied):
        seed_demo_company(db, company_slug="perm-towing", owner_email="driver@perm.example",
                          env="test")


def test_cli_refuses_in_strict_environment(monkeypatch, capsys) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    assert main(["--company", "x", "--as", "y@z.example"]) == 2
    assert "only for development and test" in capsys.readouterr().err


def test_sample_rate_sheet_is_neutral_and_public() -> None:
    assert "sample_starter" in available_rate_sheets()
    sheet = load_rate_sheet("sample_starter")
    assert sheet["public"] is True
    assert "example" in sheet["title"].lower()
    text = str(sheet).lower()
    # No other company's identity or location leaks into the shared sample.
    assert "big jay" not in text and "ocala" not in text and "marion" not in text
    # A company's own sheet is never offered to other companies.
    assert load_rate_sheet("big_jays").get("public", False) is False


# ------------------------------------------------------------------ the sample sheet prices jobs

from tests.pricing_fixtures import EPOCH, approve  # noqa: E402
from tests.test_assignments import Shop  # noqa: E402
from tests.test_company_pricing import tow_price  # noqa: E402


def test_sample_sheet_publishes_and_prices_a_tow(db: Session, catalog) -> None:
    from app.rate_sheets import apply_rate_sheet

    shop = Shop(db)
    apply_rate_sheet(
        db, shop.owner, name="sample_starter", effective_from=EPOCH, publish=True,
        approval=approve(db, shop.owner),
    )
    # $100 hookup incl. 5 loaded mi, then $4/mi: 8 mi -> 100 + 3*4 = $112;
    # deadhead first 10 free, then $1.50: 14 mi -> $6.00.
    result = tow_price(db, shop, shop.tow(), "8", deadhead="14")
    by_code = {line.code: line.amount_minor for line in result.lines}
    assert by_code == {"hookup": 10000, "loaded_mile": 1200, "deadhead_mile": 600}
    assert result.total_minor == 11800

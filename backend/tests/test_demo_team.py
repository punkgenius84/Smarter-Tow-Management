# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Synthetic demo team (``python -m app.demo_team``): environment gate, fail-closed, roles."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied, effective_permissions
from app.demo_seed import DemoSeedRefused
from app.demo_team import TEAM, main, seed_demo_team
from app.fleet_models import Driver
from app.models import AuditEvent, CompanyMembership, User
from app.tenant import load_active_membership
from tests.test_demo_seed import catalog, company, member  # noqa: F401 - fixtures/helpers

PASSWORD = "demo team password 1"


def team_users(db: Session) -> list[User]:
    emails = [email for email, _, _ in TEAM]
    return list(db.scalars(select(User).where(User.email.in_(emails))))


def test_adds_one_member_per_role_through_invites(db: Session, catalog) -> None:
    c = company(db, "demo-towing")
    owner = member(db, c, "owner@demo.example", "owner")
    result = seed_demo_team(db, company_slug="demo-towing", owner_email="owner@demo.example",
                            password=PASSWORD, env="development")
    assert set(result.members) == {email for email, _, _ in TEAM}
    users = {u.email: u for u in team_users(db)}
    assert set(users) == set(result.members)
    perms = {}
    for email, _, role in TEAM:
        m = db.get(CompanyMembership, result.members[email])
        assert m.company_id == c.id and m.status == "active"
        perms[role] = effective_permissions(db, load_active_membership(
            db, user_id=users[email].id, company_id=c.id))
    # Each demo member gets exactly its role's permissions, so role tests are meaningful.
    assert "payments.record" in perms["billing"] and "payments.adjust" not in perms["billing"]
    assert "payments.view" in perms["dispatcher"] and "payments.record" not in perms["dispatcher"]
    assert not any(p.startswith("payments.") for p in perms["driver"])
    (driver,) = db.scalars(select(Driver).where(Driver.membership_id == result.members[
        "driver@example.com"]))
    assert driver.id == result.driver_id and driver.can_operate_medium
    audit = list(db.scalars(select(AuditEvent).where(AuditEvent.company_id == c.id)))
    assert [a.action for a in audit].count("company.invite_accepted") == 3
    invites = [a for a in audit if a.action == "company.invite_created"]
    assert invites and all(a.actor_user_id == owner.user_id for a in invites)


@pytest.mark.parametrize("env", ["staging", "production"])
def test_refuses_outside_development_and_test(db: Session, catalog, env: str) -> None:
    c = company(db, "strict-towing")
    member(db, c, "owner@strict.example", "owner")
    with pytest.raises(DemoSeedRefused, match="only for development and test"):
        seed_demo_team(db, company_slug="strict-towing", owner_email="owner@strict.example",
                       password=PASSWORD, env=env)
    assert team_users(db) == []


def test_refuses_when_an_address_already_exists(db: Session, catalog) -> None:
    c = company(db, "busy-towing")
    member(db, c, "owner@busy.example", "owner")
    other = company(db, "other-towing")
    member(db, other, "billing@example.com", "billing")
    with pytest.raises(DemoSeedRefused, match="billing@example.com already has an account"):
        seed_demo_team(db, company_slug="busy-towing", owner_email="owner@busy.example",
                       password=PASSWORD, env="test")
    assert {u.email for u in team_users(db)} == {"billing@example.com"}


def test_refuses_a_second_run(db: Session, catalog) -> None:
    c = company(db, "twice-towing")
    member(db, c, "owner@twice.example", "owner")
    seed_demo_team(db, company_slug="twice-towing", owner_email="owner@twice.example",
                   password=PASSWORD, env="test")
    with pytest.raises(DemoSeedRefused, match="driver@example.com already have an account"):
        seed_demo_team(db, company_slug="twice-towing", owner_email="owner@twice.example",
                       password=PASSWORD, env="test")


def test_weak_password_and_non_owner_are_refused(db: Session, catalog) -> None:
    c = company(db, "weak-towing")
    member(db, c, "owner@weak.example", "owner")
    member(db, c, "dispatch@weak.example", "dispatcher")
    with pytest.raises(DemoSeedRefused, match="at least"):
        seed_demo_team(db, company_slug="weak-towing", owner_email="owner@weak.example",
                       password="short", env="test")
    assert team_users(db) == []
    with pytest.raises(PermissionDenied):
        seed_demo_team(db, company_slug="weak-towing", owner_email="dispatch@weak.example",
                       password=PASSWORD, env="test")


def test_tenant_boundary(db: Session, catalog) -> None:
    company(db, "a-towing")
    b = company(db, "b-towing")
    member(db, b, "owner@b.example", "owner")
    with pytest.raises(DemoSeedRefused, match="No such company"):
        seed_demo_team(db, company_slug="a-towing", owner_email="owner@b.example",
                       password=PASSWORD, env="test")


def test_cli_refuses_in_strict_environment_before_asking(monkeypatch, capsys) -> None:
    monkeypatch.setenv("APP_ENV", "staging")
    assert main(["--company", "x", "--as", "y@z.example"]) == 2
    assert "only for development and test" in capsys.readouterr().err

"""Two-transaction PostgreSQL tests: driver lifecycle vs membership suspension.

A suspension can be committed by another transaction at any moment. These tests hold
one transaction open, start the other in a thread, and prove that the two serialize on
the membership row and that the invariant holds in both orders:
an inactive membership never has a driver profile created under it and never has an
on-duty driver. Like ``test_authz_concurrency.py`` they COMMIT, so they use unique names
and clean up afterwards.
"""

import os
import threading
import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.authz import provision_company_roles, sync_permission_catalog
from app.fleet import FleetError, create_driver_profile, set_duty_status
from app.fleet_models import Driver
from app.models import (
    Company,
    CompanyMembership,
    MembershipRole,
    Permission,
    Role,
    RoleTemplate,
    User,
    role_permissions,
    role_template_permissions,
)
from app.tenant import load_active_membership


@pytest.fixture
def engine(pg_engine):
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=4)
    yield eng
    eng.dispose()


@pytest.fixture
def crew(engine):
    """A committed company with an owner and a driver-role member (no profile yet)."""
    tag = uuid.uuid4().hex[:10]
    with Session(engine) as s:
        catalog_existed = s.scalar(select(Permission.id).limit(1)) is not None
        sync_permission_catalog(s)
        company = Company(name=f"Fleet race {tag}", slug=f"fleet-race-{tag}")
        s.add(company)
        s.flush()
        provision_company_roles(s, company_id=company.id, actor_user_id=None)
        ids = {}
        for name, role_key in (("owner", "owner"), ("driver", "driver")):
            user = User(email=f"{name}-{tag}@race.test", display_name=name)
            s.add(user)
            s.flush()
            m = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
            s.add(m)
            s.flush()
            role = s.scalar(
                select(Role).where(Role.company_id == company.id, Role.key == role_key)
            )
            s.add(MembershipRole(company_id=company.id, membership_id=m.id, role_id=role.id))
            ids[name] = (m.id, user.id)
        s.commit()
        company_id = company.id
    yield company_id, ids
    with Session(engine) as s:
        role_ids = select(Role.id).where(Role.company_id == company_id)
        s.execute(delete(Driver).where(Driver.company_id == company_id))
        s.execute(delete(MembershipRole).where(MembershipRole.company_id == company_id))
        s.execute(delete(role_permissions).where(role_permissions.c.role_id.in_(role_ids)))
        s.execute(delete(Role).where(Role.company_id == company_id))
        s.execute(delete(CompanyMembership).where(CompanyMembership.company_id == company_id))
        if not catalog_existed:
            s.execute(delete(role_template_permissions))
            s.execute(delete(RoleTemplate))
            s.execute(delete(Permission))
        s.commit()


def owner_ctx(s: Session, company_id, ids):
    return load_active_membership(s, user_id=ids["owner"][1], company_id=company_id)


def suspend(s: Session, membership_id) -> None:
    # Raw SQL on purpose: there is no suspension API yet, and the invariant must hold for
    # any future path (the database triggers enforce it).
    s.execute(
        text("UPDATE company_memberships SET status = 'suspended' WHERE id = :m"),
        {"m": membership_id},
    )


def race(engine, first: Callable[[Session], None], second: Callable[[Session], None]) -> dict:
    """Run ``first`` and hold it open; run ``second`` in a thread; then commit ``first``."""
    outcome: dict[str, object] = {}
    started = threading.Event()
    s1, s2 = Session(engine), Session(engine)
    for s in (s1, s2):
        s.execute(text("SET lock_timeout = '10s'"))
    try:
        first(s1)

        def run_second() -> None:
            started.set()
            try:
                second(s2)
                s2.commit()
                outcome["second"] = "committed"
            except FleetError as exc:
                s2.rollback()
                outcome["second"] = f"fleet error: {exc}"
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion message
                s2.rollback()
                outcome["second"] = f"error: {type(exc).__name__}: {exc}"

        thread = threading.Thread(target=run_second)
        thread.start()
        assert started.wait(10)
        thread.join(timeout=1.0)
        outcome["blocked"] = thread.is_alive()
        s1.commit()
        thread.join(timeout=15)
        assert not thread.is_alive(), "second transaction never finished"
    finally:
        s1.close()
        s2.close()
    return outcome


def driver_row(engine, membership_id):
    with Session(engine) as s:
        return s.execute(
            select(Driver.id, Driver.duty_status).where(Driver.membership_id == membership_id)
        ).one_or_none()


def make_profile(engine, company_id, ids, *, on_duty: bool = False):
    with Session(engine) as s:
        owner = owner_ctx(s, company_id, ids)
        d = create_driver_profile(s, owner, membership_id=ids["driver"][0])
        if on_duty:
            set_duty_status(s, owner, driver_id=d.id, status="on_duty")
        s.commit()
        return d.id


# ------------------------------------------------------------ profile creation


def test_suspension_first_then_profile_creation_is_rejected(engine, crew) -> None:
    company_id, ids = crew
    out = race(
        engine,
        lambda s: suspend(s, ids["driver"][0]),
        lambda s: create_driver_profile(
            s, owner_ctx(s, company_id, ids), membership_id=ids["driver"][0]
        ),
    )
    assert out["blocked"] is True, out
    assert out["second"] == "fleet error: Membership is not active.", out
    assert driver_row(engine, ids["driver"][0]) is None


def test_profile_creation_first_then_suspension_leaves_driver_off_duty(engine, crew) -> None:
    company_id, ids = crew
    out = race(
        engine,
        lambda s: create_driver_profile(
            s, owner_ctx(s, company_id, ids), membership_id=ids["driver"][0]
        ),
        lambda s: suspend(s, ids["driver"][0]),
    )
    assert out == {"blocked": True, "second": "committed"}, out
    assert driver_row(engine, ids["driver"][0]).duty_status == "off_duty"


# ------------------------------------------------------------ going on duty


def test_suspension_first_then_on_duty_is_rejected(engine, crew) -> None:
    company_id, ids = crew
    driver_id = make_profile(engine, company_id, ids)
    out = race(
        engine,
        lambda s: suspend(s, ids["driver"][0]),
        lambda s: set_duty_status(
            s, owner_ctx(s, company_id, ids), driver_id=driver_id, status="on_duty"
        ),
    )
    assert out["blocked"] is True, out
    assert "active membership" in str(out["second"]), out
    assert driver_row(engine, ids["driver"][0]).duty_status == "off_duty"


def test_on_duty_first_then_suspension_takes_driver_off_duty(engine, crew) -> None:
    company_id, ids = crew
    driver_id = make_profile(engine, company_id, ids)
    out = race(
        engine,
        lambda s: set_duty_status(
            s, owner_ctx(s, company_id, ids), driver_id=driver_id, status="on_duty"
        ),
        lambda s: suspend(s, ids["driver"][0]),
    )
    assert out == {"blocked": True, "second": "committed"}, out
    assert driver_row(engine, ids["driver"][0]).duty_status == "off_duty"


# ------------------------------------------------------------ database backstop


def test_suspending_an_on_duty_driver_takes_them_off_duty(engine, crew) -> None:
    company_id, ids = crew
    make_profile(engine, company_id, ids, on_duty=True)
    assert driver_row(engine, ids["driver"][0]).duty_status == "on_duty"
    with Session(engine) as s:
        suspend(s, ids["driver"][0])
        s.commit()
    assert driver_row(engine, ids["driver"][0]).duty_status == "off_duty"


def test_raw_sql_cannot_put_an_inactive_members_driver_on_duty(engine, crew) -> None:
    company_id, ids = crew
    driver_id = make_profile(engine, company_id, ids)
    with Session(engine) as s:
        suspend(s, ids["driver"][0])
        s.commit()
    with Session(engine) as s, pytest.raises(DBAPIError, match="active company membership"):
        s.execute(
            text("UPDATE drivers SET duty_status = 'on_duty' WHERE id = :d"), {"d": driver_id}
        )
    with Session(engine) as s:  # going off duty / other edits stay allowed
        s.execute(
            text("UPDATE drivers SET duty_status = 'off_duty', license_class = 'C' WHERE id = :d"),
            {"d": driver_id},
        )
        s.commit()


def test_raw_sql_cannot_create_a_profile_for_an_inactive_member(engine, crew) -> None:
    company_id, ids = crew
    with Session(engine) as s:
        suspend(s, ids["driver"][0])
        s.commit()
    with Session(engine) as s, pytest.raises(DBAPIError, match="active company membership"):
        s.execute(
            text(
                "INSERT INTO drivers (id, company_id, membership_id) "
                "VALUES (gen_random_uuid(), :c, :m)"
            ),
            {"c": company_id, "m": ids["driver"][0]},
        )

"""Two-transaction PostgreSQL test for the last-active-owner safeguard.

Unlike the other tests, this one must COMMIT so two independent connections can see the
same rows. It uses unique identifiers and removes what it can afterwards. Audit events
are append-only, so the company/users they reference are left behind with random names
and never collide with other tests.
"""

import os
import threading
import uuid

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import Session

from app.authz import (
    AuthorizationConflict,
    provision_company_roles,
    remove_role,
    sync_permission_catalog,
)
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
    # Dedicated engine so each thread gets its own connection/transaction.
    eng = create_engine(os.environ["DATABASE_URL"], pool_size=4)
    yield eng
    eng.dispose()


@pytest.fixture
def two_owner_company(engine):
    tag = uuid.uuid4().hex[:10]
    with Session(engine) as s:
        catalog_existed = s.scalar(select(Permission.id).limit(1)) is not None
        sync_permission_catalog(s)
        company = Company(name=f"Race {tag}", slug=f"race-{tag}")
        s.add(company)
        s.flush()
        provision_company_roles(s, company_id=company.id, actor_user_id=None)
        owner_role = s.scalar(
            select(Role).where(Role.company_id == company.id, Role.key == "owner")
        )
        memberships = []
        for name in ("alpha", "bravo"):
            user = User(email=f"{name}-{tag}@race.test", display_name=name)
            s.add(user)
            s.flush()
            m = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
            s.add(m)
            s.flush()
            s.add(
                MembershipRole(company_id=company.id, membership_id=m.id, role_id=owner_role.id)
            )
            memberships.append((m.id, user.id))
        s.commit()
        company_id = company.id
    yield company_id, memberships
    with Session(engine) as s:  # best-effort cleanup of everything not referenced by audits
        role_ids = select(Role.id).where(Role.company_id == company_id)
        s.execute(delete(MembershipRole).where(MembershipRole.company_id == company_id))
        s.execute(delete(role_permissions).where(role_permissions.c.role_id.in_(role_ids)))
        s.execute(delete(Role).where(Role.company_id == company_id))
        s.execute(delete(CompanyMembership).where(CompanyMembership.company_id == company_id))
        if not catalog_existed:
            s.execute(delete(role_template_permissions))
            s.execute(delete(RoleTemplate))
            s.execute(delete(Permission))
        s.commit()


def owner_count(engine, company_id) -> int:
    with Session(engine) as s:
        return len(
            s.scalars(
                select(MembershipRole.membership_id)
                .join(Role, Role.id == MembershipRole.role_id)
                .where(Role.company_id == company_id, Role.key == "owner")
            ).all()
        )


def test_concurrent_cross_removal_of_two_owners_leaves_one_owner(engine, two_owner_company):
    """Alpha removes Bravo's owner role while Bravo removes Alpha's, at the same time.

    Exactly one transaction may commit; the other must fail with the last-owner error,
    and the company must still have one active owner.
    """
    company_id, [(alpha_m, alpha_u), (bravo_m, bravo_u)] = two_owner_company
    first_done_check = threading.Event()
    outcome: dict[str, object] = {}

    s1, s2 = Session(engine), Session(engine)
    for s in (s1, s2):
        s.execute(text("SET lock_timeout = '10s'"))
    try:
        # T1: alpha removes bravo's owner role; holds its transaction open.
        t1_ctx = load_active_membership(s1, user_id=alpha_u, company_id=company_id)
        assert remove_role(s1, t1_ctx, membership_id=bravo_m, role_key="owner")

        def second() -> None:
            try:
                t2_ctx = load_active_membership(s2, user_id=bravo_u, company_id=company_id)
                first_done_check.set()
                remove_role(s2, t2_ctx, membership_id=alpha_m, role_key="owner")
                s2.commit()
                outcome["t2"] = "committed"
            except AuthorizationConflict as exc:
                s2.rollback()
                outcome["t2"] = f"conflict: {exc}"
            except Exception as exc:  # noqa: BLE001 - recorded for the assertion message
                s2.rollback()
                outcome["t2"] = f"error: {type(exc).__name__}: {exc}"

        thread = threading.Thread(target=second)
        thread.start()
        assert first_done_check.wait(10)
        thread.join(timeout=1.0)
        outcome["t2_blocked_while_t1_open"] = thread.is_alive()
        s1.commit()
        thread.join(timeout=15)
        assert not thread.is_alive(), "second transaction never finished"
    finally:
        s1.close()
        s2.close()

    assert outcome["t2_blocked_while_t1_open"] is True, outcome
    assert str(outcome["t2"]).startswith("conflict: Cannot remove the last active owner"), outcome
    assert owner_count(engine, company_id) == 1

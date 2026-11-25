"""Tenant identity foundation tests against the migrated PostgreSQL schema.

Each negative test maps to a PR #1 review finding (B3, B4, S1-S5, TenantContext).
"""

import copy
import uuid
from contextlib import contextmanager

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, SAWarning
from sqlalchemy.orm import Session, aliased

from app.models import (
    AuditEvent,
    Company,
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Permission,
    PermissionScope,
    Role,
    RoleTemplate,
    User,
    role_permissions,
    role_template_permissions,
)
from app.tenant import (
    TenantAccessDenied,
    TenantContext,
    TenantScopeError,
    load_active_membership,
    require_active_membership,
    scope_to_company,
)

# ---------------------------------------------------------------- helpers


@contextmanager
def rejected_by_db(exc_type=IntegrityError, match: str | None = None):
    """Assert PostgreSQL rejects the statements in the block (savepoint is rolled back)."""
    with pytest.raises(exc_type, match=match):
        yield


def company(db: Session, slug: str, *, active: bool = True) -> Company:
    c = Company(name=slug.title(), slug=slug, is_active=active)
    db.add(c)
    db.flush()
    return c


def user(db: Session, email: str, *, active: bool = True) -> User:
    u = User(email=email, display_name=email.split("@")[0], is_active=active)
    db.add(u)
    db.flush()
    return u


def membership(
    db: Session, c: Company, u: User, status: MembershipStatus = MembershipStatus.ACTIVE
) -> CompanyMembership:
    m = CompanyMembership(company_id=c.id, user_id=u.id, status=status.value)
    db.add(m)
    db.flush()
    return m


def role(db: Session, c: Company, key: str) -> Role:
    r = Role(company_id=c.id, key=key, name=key.title())
    db.add(r)
    db.flush()
    return r


def permission(db: Session, key: str, scope: PermissionScope | str) -> Permission:
    p = Permission(key=key, scope=str(scope), description=key)
    db.add(p)
    db.flush()
    return p


def ctx(db: Session, u: User, c: Company) -> TenantContext:
    return load_active_membership(db, user_id=u.id, company_id=c.id)


# ------------------------------------------------- TenantContext / S1 guard


def test_load_active_membership_returns_context(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    m = membership(db, a, alice)

    t = ctx(db, alice, a)

    assert (t.user_id, t.company_id, t.membership_id) == (alice.id, a.id, m.id)


@pytest.mark.parametrize(
    "case",
    ["no_membership", "other_company", "invited", "suspended", "removed",
     "user_disabled", "company_inactive"],
)
def test_load_active_membership_fails_closed(db: Session, case: str) -> None:
    a = company(db, "a-towing", active=case != "company_inactive")
    b = company(db, "b-towing")
    alice = user(db, "alice@a.test", active=case != "user_disabled")
    status = {
        "invited": MembershipStatus.INVITED,
        "suspended": MembershipStatus.SUSPENDED,
        "removed": MembershipStatus.REMOVED,
    }.get(case, MembershipStatus.ACTIVE)
    if case != "no_membership":
        membership(db, a, alice, status)
    target = b if case == "other_company" else a

    with pytest.raises(TenantAccessDenied):
        load_active_membership(db, user_id=alice.id, company_id=target.id)


def test_tenant_context_cannot_be_constructed_or_altered(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    membership(db, a, alice)
    t = ctx(db, alice, a)

    with pytest.raises(TypeError):
        TenantContext(user_id=alice.id, company_id=uuid.uuid4(), membership_id=uuid.uuid4())
    with pytest.raises(AttributeError):
        t.company_id = uuid.uuid4()  # type: ignore[misc]
    assert copy.copy(t) is t and copy.deepcopy(t) is t


@pytest.mark.parametrize("case", ["user_disabled", "company_inactive", "suspended"])
def test_require_active_membership_checks_user_and_company(db: Session, case: str) -> None:
    a = company(db, "a-towing", active=case != "company_inactive")
    alice = user(db, "alice@a.test", active=case != "user_disabled")
    m = membership(
        db, a, alice,
        MembershipStatus.SUSPENDED if case == "suspended" else MembershipStatus.ACTIVE,
    )

    with pytest.raises(TenantAccessDenied):
        require_active_membership(m, user_id=alice.id, company_id=a.id)


def test_require_active_membership_accepts_valid(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    m = membership(db, a, alice)
    assert require_active_membership(m, user_id=alice.id, company_id=a.id) is m


# ------------------------------------------------------- scope_to_company


def test_scope_to_company_filters_rows_by_validated_tenant(db: Session) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    alice, bob = user(db, "alice@a.test"), user(db, "bob@b.test")
    ma, mb = membership(db, a, alice), membership(db, b, bob)

    rows = db.scalars(
        scope_to_company(select(CompanyMembership), CompanyMembership, ctx(db, alice, a))
    ).all()

    assert [r.id for r in rows] == [ma.id]
    assert mb.id not in [r.id for r in rows]


def test_scope_to_company_rejects_raw_company_id() -> None:
    with pytest.raises(TypeError, match="TenantContext"):
        scope_to_company(select(Role), Role, uuid.uuid4())  # type: ignore[arg-type]


def test_scope_to_company_rejects_global_model(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    membership(db, a, alice)
    with pytest.raises(TypeError, match="not a tenant-owned"):
        scope_to_company(select(User), User, ctx(db, alice, a))


# --------------------- scope_to_company: model/statement mismatch (ChatGPT finding)


def two_company_users(db: Session):
    a, b = company(db, "a-towing"), company(db, "b-towing")
    alice, bob = user(db, "alice@a.test"), user(db, "bob@b.test")
    membership(db, a, alice)
    membership(db, b, bob)
    return a, b, alice, bob


def test_naive_unjoined_predicate_is_a_real_cartesian_leak(db: Session) -> None:
    """Documents the threat: filtering on an unjoined table returns other tenants' rows."""
    a, _b, alice, bob = two_company_users(db)
    with pytest.warns(SAWarning, match="cartesian product"):
        leaked = db.scalars(
            select(User.email).where(CompanyMembership.company_id == a.id)
        ).all()
    # B's user leaks into A's "scoped" query. (Subset check: committed rows from the
    # concurrency test can also appear, which only strengthens the point.)
    assert {alice.email, bob.email} <= set(leaked)


def test_scope_rejects_model_not_in_statement(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    t = ctx(db, alice, a)
    with pytest.raises(TenantScopeError, match="not part of the statement"):
        scope_to_company(select(User), CompanyMembership, t)


def test_scope_rejects_multiple_from_elements(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    t = ctx(db, alice, a)
    with pytest.raises(TenantScopeError, match="exactly one FROM"):
        scope_to_company(select(User, CompanyMembership), CompanyMembership, t)


def test_scope_rejects_plain_model_when_statement_uses_alias(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    t = ctx(db, alice, a)
    m = aliased(CompanyMembership)
    stmt = select(User).join(m, m.user_id == User.id)
    with pytest.raises(TenantScopeError):
        scope_to_company(stmt, CompanyMembership, t)  # would add an unjoined FROM


def test_scope_rejects_alias_not_in_statement(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    t = ctx(db, alice, a)
    stmt = select(User).join(CompanyMembership, CompanyMembership.user_id == User.id)
    with pytest.raises(TenantScopeError):
        scope_to_company(stmt, aliased(CompanyMembership), t)


def test_scope_works_through_explicit_join(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    stmt = select(User.email).join(CompanyMembership, CompanyMembership.user_id == User.id)
    rows = db.scalars(scope_to_company(stmt, CompanyMembership, ctx(db, alice, a))).all()
    assert rows == [alice.email]


def test_scope_works_through_aliased_join(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    m = aliased(CompanyMembership)
    stmt = select(User.email).join(m, m.user_id == User.id)
    rows = db.scalars(scope_to_company(stmt, m, ctx(db, alice, a))).all()
    assert rows == [alice.email]


def test_scope_works_for_aliased_root_entity(db: Session) -> None:
    a, _b, alice, _bob = two_company_users(db)
    m = aliased(CompanyMembership)
    rows = db.scalars(scope_to_company(select(m), m, ctx(db, alice, a))).all()
    assert [r.user_id for r in rows] == [alice.id]


def test_scope_works_on_multi_join_chain(db: Session) -> None:
    a, b, alice, bob = two_company_users(db)
    ra, rb = role(db, a, "dispatcher"), role(db, b, "dispatcher")
    ma = db.scalar(select(CompanyMembership).where(CompanyMembership.user_id == alice.id))
    mb = db.scalar(select(CompanyMembership).where(CompanyMembership.user_id == bob.id))
    db.add_all([
        MembershipRole(company_id=a.id, membership_id=ma.id, role_id=ra.id),
        MembershipRole(company_id=b.id, membership_id=mb.id, role_id=rb.id),
    ])
    db.flush()
    stmt = (
        select(User.email)
        .join(CompanyMembership, CompanyMembership.user_id == User.id)
        .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
        .join(Role, Role.id == MembershipRole.role_id)
        .where(Role.key == "dispatcher")
    )
    rows = db.scalars(scope_to_company(stmt, Role, ctx(db, alice, a))).all()
    assert rows == [alice.email]


# ------------------------------------------- B3: cross-tenant role links


def test_membership_can_hold_own_company_role(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    m, admin = membership(db, a, alice), role(db, a, "admin")
    db.add(MembershipRole(company_id=a.id, membership_id=m.id, role_id=admin.id))
    db.flush()
    db.refresh(m)
    assert [r.key for r in m.roles] == ["admin"]


def test_cannot_link_membership_to_other_companys_role(db: Session) -> None:
    a, b, alice = company(db, "a-towing"), company(db, "b-towing"), user(db, "alice@a.test")
    m, b_admin = membership(db, a, alice), role(db, b, "admin")

    for claimed_company in (a.id, b.id):  # either company_id value must be rejected
        with rejected_by_db(), db.begin_nested():
            db.add(
                MembershipRole(company_id=claimed_company, membership_id=m.id, role_id=b_admin.id)
            )
            db.flush()


def test_cross_tenant_role_link_rejected_by_raw_sql(db: Session) -> None:
    """Defense holds even if application code is bypassed entirely."""
    a, b, alice = company(db, "a-towing"), company(db, "b-towing"), user(db, "alice@a.test")
    m, b_admin = membership(db, a, alice), role(db, b, "admin")
    with rejected_by_db(), db.begin_nested():
        db.execute(
            text(
                "INSERT INTO membership_roles (company_id, membership_id, role_id) "
                "VALUES (:c, :m, :r)"
            ),
            {"c": b.id, "m": m.id, "r": b_admin.id},
        )


def test_user_in_two_companies_gets_only_each_companys_roles(db: Session) -> None:
    a, b, alice = company(db, "a-towing"), company(db, "b-towing"), user(db, "alice@x.test")
    ma, mb = membership(db, a, alice), membership(db, b, alice)
    a_disp, b_admin = role(db, a, "dispatcher"), role(db, b, "admin")
    db.add_all([
        MembershipRole(company_id=a.id, membership_id=ma.id, role_id=a_disp.id),
        MembershipRole(company_id=b.id, membership_id=mb.id, role_id=b_admin.id),
    ])
    db.flush()

    def role_keys(t: TenantContext) -> list[str]:
        stmt = (
            select(Role.key)
            .join(MembershipRole, MembershipRole.role_id == Role.id)
            .where(MembershipRole.membership_id == t.membership_id)
        )
        return db.scalars(scope_to_company(stmt, Role, t)).all()

    assert role_keys(ctx(db, alice, a)) == ["dispatcher"]
    assert role_keys(ctx(db, alice, b)) == ["admin"]


def test_removed_membership_loses_access_even_with_role_links(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    m, admin = membership(db, a, alice), role(db, a, "admin")
    db.add(MembershipRole(company_id=a.id, membership_id=m.id, role_id=admin.id))
    m.status = MembershipStatus.REMOVED.value
    db.flush()
    with pytest.raises(TenantAccessDenied):
        ctx(db, alice, a)


# ------------------------------------------- B4: role ownership / uniqueness


def test_role_must_belong_to_a_company(db: Session) -> None:
    with rejected_by_db(), db.begin_nested():
        db.add(Role(company_id=None, key="owner", name="Owner"))  # type: ignore[arg-type]
        db.flush()


def test_role_key_unique_per_company_but_reusable_across_companies(db: Session) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    role(db, a, "owner")
    role(db, b, "owner")  # same key, different company: allowed
    with rejected_by_db(), db.begin_nested():
        role(db, a, "owner")


def test_role_template_keys_are_unique(db: Session) -> None:
    db.add(RoleTemplate(key="owner", name="Owner"))
    db.flush()
    with rejected_by_db(), db.begin_nested():
        db.add(RoleTemplate(key="owner", name="Owner again"))
        db.flush()


# ------------------------------------------- permission scope (platform vs company)


def test_company_role_can_hold_company_permission(db: Session) -> None:
    a = company(db, "a-towing")
    r = role(db, a, "dispatcher")
    p = permission(db, "jobs.create", PermissionScope.COMPANY)
    r.permissions.append(p)
    db.flush()
    db.refresh(r)
    assert [x.key for x in r.permissions] == ["jobs.create"]


def test_company_role_cannot_hold_platform_permission(db: Session) -> None:
    a = company(db, "a-towing")
    r = role(db, a, "admin")
    p = permission(db, "platform.tenants.manage", PermissionScope.PLATFORM)
    with rejected_by_db(), db.begin_nested():
        r.permissions.append(p)
        db.flush()
    with rejected_by_db(), db.begin_nested():  # forging the scope column is rejected too
        db.execute(
            role_permissions.insert().values(
                role_id=r.id, permission_id=p.id, permission_scope="platform"
            )
        )


def test_role_template_cannot_hold_platform_permission(db: Session) -> None:
    t = RoleTemplate(key="owner", name="Owner")
    db.add(t)
    p = permission(db, "platform.tenants.manage", PermissionScope.PLATFORM)
    with rejected_by_db(), db.begin_nested():
        db.execute(
            role_template_permissions.insert().values(role_template_id=t.id, permission_id=p.id)
        )


def test_permission_scope_is_constrained(db: Session) -> None:
    with rejected_by_db(), db.begin_nested():
        permission(db, "x.y", "superuser")


# ------------------------------------------- S2: membership status


def test_membership_status_is_constrained(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    m = membership(db, a, alice)
    with rejected_by_db(), db.begin_nested():
        db.execute(
            text("UPDATE company_memberships SET status = 'superadmin' WHERE id = :id"),
            {"id": m.id},
        )


def test_company_membership_is_unique_per_user_and_company(db: Session) -> None:
    a, alice = company(db, "a-towing"), user(db, "alice@a.test")
    membership(db, a, alice)
    with rejected_by_db(), db.begin_nested():
        membership(db, a, alice)


# ------------------------------------------- S3: email normalization


def test_email_is_normalized_and_case_insensitively_unique(db: Session) -> None:
    u = user(db, "  Alice@Example.TEST ")
    assert u.email == "alice@example.test"
    with rejected_by_db(), db.begin_nested():
        user(db, "ALICE@example.test")


def test_non_normalized_email_rejected_by_raw_sql(db: Session) -> None:
    with rejected_by_db(), db.begin_nested():
        db.execute(
            text("INSERT INTO users (id, email, display_name) VALUES (:id, :e, 'X')"),
            {"id": uuid.uuid4(), "e": "Mixed@Case.test"},
        )


# ------------------------------------------- S5: server-side defaults


def test_server_defaults_apply_to_raw_inserts(db: Session) -> None:
    uid = uuid.uuid4()
    db.execute(
        text("INSERT INTO users (id, email, display_name) VALUES (:id, 'raw@x.test', 'Raw')"),
        {"id": uid},
    )
    created_at, is_active = db.execute(
        text("SELECT created_at, is_active FROM users WHERE id = :id"), {"id": uid}
    ).one()
    assert created_at is not None and is_active is True


# ------------------------------------------- S4: append-only audit


def test_audit_events_are_append_only(db: Session) -> None:
    a = company(db, "a-towing")
    event = AuditEvent(
        company_id=a.id, action="role.assigned", target_type="membership",
        target_id="m1", details={"role": "admin"},
    )
    db.add(event)
    db.flush()
    db.refresh(event)
    assert event.details == {"role": "admin"}

    for stmt in (
        "UPDATE audit_events SET action = 'tampered'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
    ):
        with rejected_by_db(DBAPIError, match="append-only|permission denied"), db.begin_nested():
            db.execute(text(stmt))

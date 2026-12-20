"""Authorization service tests against the migrated PostgreSQL schema."""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authz import (
    AuthorizationConflict,
    PermissionDenied,
    UnknownPermission,
    assign_role,
    effective_permissions,
    provision_company_roles,
    remove_role,
    require_permission,
    require_platform_admin,
    sync_permission_catalog,
)
from app.models import (
    AuditEvent,
    Company,
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Permission,
    PlatformAdminAssignment,
    Role,
    RoleTemplate,
    User,
    role_permissions,
)
from app.permission_catalog import COMPANY_PERMISSION_KEYS, PERMISSIONS, ROLE_TEMPLATES
from app.tenant import TenantContext, load_active_membership

# ---------------------------------------------------------------- fixtures


@pytest.fixture
def catalog(db: Session) -> None:
    sync_permission_catalog(db)


def company(db: Session, slug: str, *, provision: bool = True) -> Company:
    c = Company(name=slug.title(), slug=slug)
    db.add(c)
    db.flush()
    if provision:
        provision_company_roles(db, company_id=c.id, actor_user_id=None)
    return c


def member(
    db: Session, c: Company, email: str, *roles: str,
    status: MembershipStatus = MembershipStatus.ACTIVE, active_user: bool = True,
) -> CompanyMembership:
    u = db.scalar(select(User).where(User.email == email))
    if u is None:
        u = User(email=email, display_name=email.split("@")[0], is_active=active_user)
        db.add(u)
        db.flush()
    m = CompanyMembership(company_id=c.id, user_id=u.id, status=status.value)
    db.add(m)
    db.flush()
    for key in roles:
        role = db.scalar(select(Role).where(Role.company_id == c.id, Role.key == key))
        db.add(MembershipRole(company_id=c.id, membership_id=m.id, role_id=role.id))
    db.flush()
    return m


def ctx(db: Session, m: CompanyMembership) -> TenantContext:
    return load_active_membership(db, user_id=m.user_id, company_id=m.company_id)


def audit_actions(db: Session, company_id) -> list[str]:
    return db.scalars(
        select(AuditEvent.action).where(AuditEvent.company_id == company_id)
        .order_by(AuditEvent.created_at)
    ).all()


def template_perms(key: str) -> frozenset[str]:
    return next(t.permissions for t in ROLE_TEMPLATES if t.key == key)


# ---------------------------------------------------------------- catalog / provisioning


def test_sync_catalog_is_idempotent(db: Session) -> None:
    sync_permission_catalog(db)
    sync_permission_catalog(db)
    assert db.scalar(select(func.count()).select_from(Permission)) == len(PERMISSIONS)
    assert db.scalar(select(func.count()).select_from(RoleTemplate)) == len(ROLE_TEMPLATES)


def test_sync_catalog_refuses_to_change_permission_scope(db: Session) -> None:
    db.add(Permission(key="jobs.view", scope="platform", description="wrong"))
    db.flush()
    with pytest.raises(AuthorizationConflict, match="refusing to change scope"):
        sync_permission_catalog(db)


def test_provisioning_copies_templates_with_permissions_and_is_audited(
    db: Session, catalog
) -> None:
    c = company(db, "a-towing", provision=False)
    created = provision_company_roles(db, company_id=c.id, actor_user_id=None)
    assert sorted(r.key for r in created) == sorted(t.key for t in ROLE_TEMPLATES)
    driver = next(r for r in created if r.key == "driver")
    keys = set(db.scalars(
        select(Permission.key).join(role_permissions)
        .where(role_permissions.c.role_id == driver.id)
    ))
    assert keys == template_perms("driver")
    assert provision_company_roles(db, company_id=c.id, actor_user_id=None) == []  # idempotent
    assert audit_actions(db, c.id) == ["company.roles_provisioned"]


def test_template_changes_do_not_alter_already_provisioned_company_roles(
    db: Session, catalog
) -> None:
    c = company(db, "a-towing")
    driver_tpl = db.scalar(select(RoleTemplate).where(RoleTemplate.key == "driver"))
    driver_tpl.permissions.append(
        db.scalar(select(Permission).where(Permission.key == "pricing.invoice.issue"))
    )
    db.flush()
    m = member(db, c, "d@a.test", "driver")
    assert "pricing.invoice.issue" not in effective_permissions(db, ctx(db, m))


# ---------------------------------------------------------------- resolution


def test_owner_has_all_company_permissions_and_driver_only_driver_permissions(
    db: Session, catalog
) -> None:
    c = company(db, "a-towing")
    owner, driver = member(db, c, "o@a.test", "owner"), member(db, c, "d@a.test", "driver")
    assert effective_permissions(db, ctx(db, owner)) == COMPANY_PERMISSION_KEYS
    assert effective_permissions(db, ctx(db, driver)) == template_perms("driver")


def test_member_without_roles_has_no_permissions(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    assert effective_permissions(db, ctx(db, member(db, c, "x@a.test"))) == frozenset()


def test_permissions_never_leak_across_companies_for_the_same_user(db: Session, catalog) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    ma = member(db, a, "pat@x.test", "owner")
    mb = member(db, b, "pat@x.test", "driver")
    assert effective_permissions(db, ctx(db, ma)) == COMPANY_PERMISSION_KEYS
    assert effective_permissions(db, ctx(db, mb)) == template_perms("driver")


@pytest.mark.parametrize("change", ["suspend_membership", "disable_user", "deactivate_company"])
def test_stale_tenant_context_loses_permissions_immediately(
    db: Session, catalog, change: str
) -> None:
    c = company(db, "a-towing")
    m = member(db, c, "o@a.test", "owner")
    t = ctx(db, m)  # validated while active
    if change == "suspend_membership":
        m.status = MembershipStatus.SUSPENDED.value
    elif change == "disable_user":
        db.get(User, m.user_id).is_active = False
    else:
        c.is_active = False
    db.flush()
    assert effective_permissions(db, t) == frozenset()
    with pytest.raises(PermissionDenied):
        require_permission(db, t, "jobs.view")


def test_require_permission_allows_denies_and_rejects_unknown_or_platform_keys(
    db: Session, catalog
) -> None:
    c = company(db, "a-towing")
    t = ctx(db, member(db, c, "d@a.test", "driver"))
    require_permission(db, t, "jobs.view")
    with pytest.raises(PermissionDenied):
        require_permission(db, t, "pricing.invoice.issue")
    with pytest.raises(UnknownPermission, match="Unknown"):
        require_permission(db, t, "jobs.veiw")  # typo fails loudly
    with pytest.raises(UnknownPermission, match="platform-scoped"):
        require_permission(db, t, "platform.tenants.manage")


def test_require_permission_requires_tenant_context(db: Session, catalog) -> None:
    with pytest.raises(TypeError):
        effective_permissions(db, object())  # type: ignore[arg-type]


# ---------------------------------------------------------------- platform admin


def test_platform_admin_comes_only_from_assignment(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    owner = member(db, c, "o@a.test", "owner")
    with pytest.raises(PermissionDenied):  # company owner is not a platform admin
        require_platform_admin(db, owner.user_id)
    db.add(PlatformAdminAssignment(user_id=owner.user_id, role_key="super_admin"))
    db.flush()
    assert require_platform_admin(db, owner.user_id).role_key == "super_admin"
    db.get(User, owner.user_id).is_active = False
    db.flush()
    with pytest.raises(PermissionDenied):  # disabled user loses platform authority
        require_platform_admin(db, owner.user_id)


# ---------------------------------------------------------------- assignment


def test_owner_assigns_role_idempotently_with_audit(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    owner, staff = member(db, c, "o@a.test", "owner"), member(db, c, "s@a.test")
    assert assign_role(db, ctx(db, owner), membership_id=staff.id, role_key="dispatcher")
    assert not assign_role(db, ctx(db, owner), membership_id=staff.id, role_key="dispatcher")
    assert effective_permissions(db, ctx(db, staff)) == template_perms("dispatcher")
    assert audit_actions(db, c.id).count("company.role_assigned") == 1


def test_actor_without_role_assign_permission_is_denied(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    dispatcher = member(db, c, "d@a.test", "dispatcher")
    staff = member(db, c, "s@a.test")
    with pytest.raises(PermissionDenied, match="company.roles.assign"):
        assign_role(db, ctx(db, dispatcher), membership_id=staff.id, role_key="driver")


def test_no_privilege_escalation_through_role_assignment(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    # Custom role: may assign roles, but holds only driver-level job permissions.
    manager = Role(company_id=c.id, key="crew_lead", name="Crew lead")
    db.add(manager)
    db.flush()
    perms = {p.key: p.id for p in db.scalars(select(Permission))}
    db.execute(role_permissions.insert(), [
        {"role_id": manager.id, "permission_id": perms[k]}
        for k in ("company.roles.assign", "jobs.view", "jobs.update_status")
    ])
    lead = member(db, c, "lead@a.test", "crew_lead")
    staff = member(db, c, "s@a.test")
    t = ctx(db, lead)

    assert assign_role(db, t, membership_id=staff.id, role_key="driver")  # subset: allowed
    with pytest.raises(PermissionDenied, match="does not hold"):
        assign_role(db, t, membership_id=staff.id, role_key="billing")
    # Owner (like Manager) can assign roles, so only an owner may grant it (2026-12-20).
    with pytest.raises(PermissionDenied, match="Only an owner"):
        assign_role(db, t, membership_id=staff.id, role_key="owner")
    with pytest.raises(PermissionDenied):  # cannot self-promote either
        assign_role(db, t, membership_id=lead.id, role_key="owner")


def test_cannot_assign_to_membership_in_another_company(db: Session, catalog) -> None:
    a, b = company(db, "a-towing"), company(db, "b-towing")
    owner_a = member(db, a, "o@a.test", "owner")
    staff_b = member(db, b, "s@b.test")
    with pytest.raises(AuthorizationConflict, match="not found in this company"):
        assign_role(db, ctx(db, owner_a), membership_id=staff_b.id, role_key="driver")
    assert db.scalar(
        select(func.count()).select_from(MembershipRole)
        .where(MembershipRole.membership_id == staff_b.id)
    ) == 0


def test_unknown_role_key_is_rejected(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    owner, staff = member(db, c, "o@a.test", "owner"), member(db, c, "s@a.test")
    with pytest.raises(AuthorizationConflict, match="does not exist"):
        assign_role(db, ctx(db, owner), membership_id=staff.id, role_key="superuser")


# ---------------------------------------------------------------- removal / last owner


def test_cannot_remove_last_active_owner(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    owner = member(db, c, "o@a.test", "owner")
    with pytest.raises(AuthorizationConflict, match="last active owner"):
        remove_role(db, ctx(db, owner), membership_id=owner.id, role_key="owner")


def test_disabled_second_owner_does_not_count_toward_last_owner(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    owner = member(db, c, "o@a.test", "owner")
    member(db, c, "gone@a.test", "owner", active_user=False)
    with pytest.raises(AuthorizationConflict, match="last active owner"):
        remove_role(db, ctx(db, owner), membership_id=owner.id, role_key="owner")


def test_owner_can_be_removed_when_another_active_owner_exists(db: Session, catalog) -> None:
    c = company(db, "a-towing")
    first, second = member(db, c, "o1@a.test", "owner"), member(db, c, "o2@a.test", "owner")
    assert remove_role(db, ctx(db, first), membership_id=second.id, role_key="owner")
    assert not remove_role(db, ctx(db, first), membership_id=second.id, role_key="owner")
    assert "company.role_removed" in audit_actions(db, c.id)

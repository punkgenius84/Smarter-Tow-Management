"""Authorization service: permission resolution, enforcement, role provisioning/assignment.

All functions are tenant-safe by construction:
- they take a ``TenantContext`` (proof of an active membership) for company operations;
- every query is pinned to ``tenant.company_id``;
- the database independently rejects cross-company role links and platform-scoped
  permissions on company roles (ADR-0004).

Functions flush but never commit; the caller owns the transaction so the change and its
audit event commit atomically. HTTP wiring (FastAPI dependencies) is intentionally out
of scope until browser authentication (PR #4) is merged.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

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
    role_template_permissions,
)
from app.permission_catalog import (
    COMPANY_PERMISSION_KEYS,
    PERMISSIONS,
    PLATFORM_PERMISSION_KEYS,
    ROLE_TEMPLATES,
)
from app.tenant import TenantAccessDenied, TenantContext

ROLE_ASSIGN = "company.roles.assign"
OWNER_ROLE_KEY = "owner"


class PermissionDenied(TenantAccessDenied):
    """The actor lacks a required permission (or would escalate privileges)."""


class UnknownPermission(ValueError):
    """A permission key is not in the catalog or has the wrong scope (programming error)."""


class AuthorizationConflict(ValueError):
    """The requested change is invalid (unknown role, last owner, catalog mismatch)."""


# ----------------------------------------------------------------- resolution


def effective_permissions(db: Session, tenant: TenantContext) -> frozenset[str]:
    """Company-scoped permission keys granted to the tenant's membership.

    Re-checks that the membership, user, and company are still active in the same query,
    so a long-held TenantContext cannot outlive a suspension.
    """
    if not isinstance(tenant, TenantContext):
        raise TypeError("effective_permissions requires a TenantContext.")
    rows = db.scalars(
        select(Permission.key)
        .join(role_permissions, role_permissions.c.permission_id == Permission.id)
        .join(Role, Role.id == role_permissions.c.role_id)
        .join(
            MembershipRole,
            (MembershipRole.role_id == Role.id) & (MembershipRole.company_id == Role.company_id),
        )
        .join(CompanyMembership, CompanyMembership.id == MembershipRole.membership_id)
        .join(User, User.id == CompanyMembership.user_id)
        .join(Company, Company.id == CompanyMembership.company_id)
        .where(
            MembershipRole.membership_id == tenant.membership_id,
            MembershipRole.company_id == tenant.company_id,
            Role.company_id == tenant.company_id,
            CompanyMembership.user_id == tenant.user_id,
            CompanyMembership.status == MembershipStatus.ACTIVE.value,
            User.is_active.is_(True),
            Company.is_active.is_(True),
            Permission.scope == "company",
        )
        .distinct()
    ).all()
    return frozenset(rows)


def _check_company_key(key: str) -> None:
    if key in PLATFORM_PERMISSION_KEYS:
        raise UnknownPermission(f"{key} is platform-scoped; use require_platform_admin().")
    if key not in COMPANY_PERMISSION_KEYS:
        raise UnknownPermission(f"Unknown permission key {key!r}.")


def has_permission(db: Session, tenant: TenantContext, key: str) -> bool:
    _check_company_key(key)
    return key in effective_permissions(db, tenant)


def require_permission(db: Session, tenant: TenantContext, key: str) -> None:
    """Fail closed unless the tenant's membership currently holds ``key``."""
    if not has_permission(db, tenant, key):
        raise PermissionDenied(f"Missing permission {key}.")


def require_platform_admin(db: Session, user_id: UUID) -> PlatformAdminAssignment:
    """Platform authority comes only from platform_admin_assignments (never company roles)."""
    assignment = db.scalar(
        select(PlatformAdminAssignment)
        .join(User, User.id == PlatformAdminAssignment.user_id)
        .where(PlatformAdminAssignment.user_id == user_id, User.is_active.is_(True))
    )
    if assignment is None:
        raise PermissionDenied("Platform administrator authority is required.")
    return assignment


# ----------------------------------------------------------------- catalog / provisioning


def sync_permission_catalog(db: Session) -> None:
    """Upsert permissions and role templates from ``permission_catalog``.

    Never changes an existing permission's scope (raises instead). Template permission
    sets are replaced to match the catalog; roles already copied into companies are not
    touched (ADR-0004).
    """
    existing = {p.key: p for p in db.scalars(select(Permission))}
    for pdef in PERMISSIONS:
        current = existing.get(pdef.key)
        if current is None:
            db.add(Permission(key=pdef.key, scope=pdef.scope.value, description=pdef.description))
        elif current.scope != pdef.scope.value:
            raise AuthorizationConflict(
                f"Permission {pdef.key} is {current.scope} in the database but "
                f"{pdef.scope.value} in the catalog; refusing to change scope."
            )
        else:
            current.description = pdef.description
    db.flush()

    perm_ids = {p.key: p.id for p in db.scalars(select(Permission))}
    templates = {t.key: t for t in db.scalars(select(RoleTemplate))}
    for tdef in ROLE_TEMPLATES:
        template = templates.get(tdef.key)
        if template is None:
            template = RoleTemplate(key=tdef.key, name=tdef.name, description=tdef.description)
            db.add(template)
            db.flush()
        else:
            template.name, template.description = tdef.name, tdef.description
        db.execute(
            delete(role_template_permissions).where(
                role_template_permissions.c.role_template_id == template.id
            )
        )
        if tdef.permissions:
            db.execute(
                role_template_permissions.insert(),
                [
                    {"role_template_id": template.id, "permission_id": perm_ids[k]}
                    for k in sorted(tdef.permissions)
                ],
            )
    db.flush()


def provision_company_roles(
    db: Session, *, company_id: UUID, actor_user_id: UUID | None
) -> list[Role]:
    """Copy every role template (and its permissions) into a company. Idempotent.

    Callers must already hold platform or onboarding authority; this function does not
    decide who may provision a company.
    """
    company = db.get(Company, company_id)
    if company is None:
        raise AuthorizationConflict("Company not found.")
    existing = set(db.scalars(select(Role.key).where(Role.company_id == company_id)))
    created: list[Role] = []
    for template in db.scalars(select(RoleTemplate).order_by(RoleTemplate.key)):
        if template.key in existing:
            continue
        role = Role(
            company_id=company_id, template_id=template.id, key=template.key, name=template.name
        )
        db.add(role)
        db.flush()
        perm_ids = db.scalars(
            select(role_template_permissions.c.permission_id).where(
                role_template_permissions.c.role_template_id == template.id
            )
        ).all()
        if perm_ids:
            db.execute(
                role_permissions.insert(),
                [{"role_id": role.id, "permission_id": pid} for pid in perm_ids],
            )
        created.append(role)
    if created:
        db.add(
            AuditEvent(
                company_id=company_id,
                actor_user_id=actor_user_id,
                action="company.roles_provisioned",
                target_type="company",
                target_id=str(company_id),
                details={"roles": [r.key for r in created]},
            )
        )
    db.flush()
    return created


# ----------------------------------------------------------------- assignment


def lock_company_for_owner_change(db: Session, company_id: UUID) -> None:
    """Take the per-company lock that serializes changes able to reduce active owners."""
    locked = db.scalar(select(Company.id).where(Company.id == company_id).with_for_update())
    if locked is None:
        raise AuthorizationConflict("Company not found.")


def _role_permission_keys(db: Session, role: Role) -> frozenset[str]:
    return frozenset(
        db.scalars(
            select(Permission.key)
            .join(role_permissions, role_permissions.c.permission_id == Permission.id)
            .where(role_permissions.c.role_id == role.id)
        )
    )


def _company_role(db: Session, tenant: TenantContext, role_key: str) -> Role:
    role = db.scalar(
        select(Role).where(Role.company_id == tenant.company_id, Role.key == role_key)
    )
    if role is None:
        raise AuthorizationConflict(f"Role {role_key!r} does not exist in this company.")
    return role


def _company_membership(
    db: Session, tenant: TenantContext, membership_id: UUID
) -> CompanyMembership:
    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.id == membership_id,
            CompanyMembership.company_id == tenant.company_id,
        )
    )
    if membership is None:
        # Same error whether it doesn't exist or belongs to another company (no oracle).
        raise AuthorizationConflict("Membership not found in this company.")
    return membership


def _holds_owner_role(db: Session, actor: TenantContext) -> bool:
    """True when the acting membership itself holds this company's built-in owner role."""
    return db.scalar(
        select(MembershipRole.membership_id)
        .join(Role, Role.id == MembershipRole.role_id)
        .where(
            MembershipRole.membership_id == actor.membership_id,
            Role.company_id == actor.company_id,
            Role.key == OWNER_ROLE_KEY,
        )
    ) is not None


def _authorize_role_change(db: Session, actor: TenantContext, role: Role) -> None:
    actor_perms = effective_permissions(db, actor)
    if ROLE_ASSIGN not in actor_perms:
        raise PermissionDenied(f"Missing permission {ROLE_ASSIGN}.")
    granting = _role_permission_keys(db, role)
    # A role that can itself hand out roles (like Manager) is the owner's to give or take:
    # otherwise a manager could make more managers. This checks the owner role itself, not
    # a permission another (stacked or custom) role could also carry.
    if ROLE_ASSIGN in granting and not _holds_owner_role(db, actor):
        raise PermissionDenied(
            f"Only an owner can grant or remove role {role.key!r}, because it can assign roles."
        )
    beyond = granting - actor_perms
    if beyond:
        raise PermissionDenied(
            f"Cannot grant or remove role {role.key!r}: it includes permissions the actor "
            f"does not hold ({sorted(beyond)})."
        )


def assign_role(
    db: Session, actor: TenantContext, *, membership_id: UUID, role_key: str
) -> bool:
    """Grant a company role. Returns False if already assigned. Audited.

    Requires ``company.roles.assign`` and that the role's permissions are a subset of the
    actor's own (no privilege escalation).
    """
    role = _company_role(db, actor, role_key)
    membership = _company_membership(db, actor, membership_id)
    _authorize_role_change(db, actor, role)
    already = db.get(MembershipRole, {"membership_id": membership.id, "role_id": role.id})
    if already is not None:
        return False
    db.add(
        MembershipRole(company_id=actor.company_id, membership_id=membership.id, role_id=role.id)
    )
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action="company.role_assigned",
            target_type="membership",
            target_id=str(membership.id),
            details={"role": role.key},
        )
    )
    db.flush()
    return True


def remove_role(
    db: Session, actor: TenantContext, *, membership_id: UUID, role_key: str
) -> bool:
    """Remove a company role. Returns False if not assigned. Audited.

    Same authorization as ``assign_role``. Refuses to remove the owner role from the last
    active owner, so a company cannot lock itself out.
    """
    role = _company_role(db, actor, role_key)
    membership = _company_membership(db, actor, membership_id)
    _authorize_role_change(db, actor, role)
    link = db.get(MembershipRole, {"membership_id": membership.id, "role_id": role.id})
    if link is None:
        return False
    if role.key == OWNER_ROLE_KEY:
        # Serialize every owner-reducing change per company on the company row. Any
        # future path that can reduce active owners (suspending a membership, disabling a
        # user) must take this same lock before checking. The count below runs after the
        # lock is granted, so under READ COMMITTED it sees any removal committed by a
        # transaction that held the lock before us.
        lock_company_for_owner_change(db, actor.company_id)
        active_owners = db.scalars(
            select(CompanyMembership.id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(User, User.id == CompanyMembership.user_id)
            .where(
                MembershipRole.role_id == role.id,
                CompanyMembership.company_id == actor.company_id,
                CompanyMembership.status == MembershipStatus.ACTIVE.value,
                User.is_active.is_(True),
            )
        ).all()
        if set(active_owners) <= {membership.id}:
            raise AuthorizationConflict("Cannot remove the last active owner.")
    db.delete(link)
    db.add(
        AuditEvent(
            company_id=actor.company_id,
            actor_user_id=actor.user_id,
            action="company.role_removed",
            target_type="membership",
            target_id=str(membership.id),
            details={"role": role.key},
        )
    )
    db.flush()
    return True

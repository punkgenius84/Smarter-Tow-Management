"""Company staff directory: who belongs to the actor's company, with roles and driver status.

Invitations live in ``app.invites``. Role grants go through ``app.authz`` (no escalation).
Every query is scoped to the actor's company through ``scope_to_company``. Reading needs
``company.members.view``; suspending or reactivating needs ``company.members.manage``.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import authz
from app.authz import PermissionDenied, effective_permissions, require_permission
from app.fleet_models import Driver
from app.job_models import AssignmentState, JobAssignment
from app.jobs import JobError, JobNotFound, _audit, _text
from app.models import (
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Permission,
    Role,
    RoleTemplate,
    User,
    role_permissions,
)
from app.tenant import TenantContext, scope_to_company

MEMBERS_VIEW = "company.members.view"


@dataclass(frozen=True)
class MemberRow:
    membership_id: UUID
    user_id: UUID
    display_name: str
    email: str
    status: str
    roles: list[str]
    driver_id: UUID | None


def list_members(db: Session, actor: TenantContext) -> list[MemberRow]:
    """Active, invited and suspended members of the actor's company (removed ones hidden)."""
    require_permission(db, actor, MEMBERS_VIEW)
    memberships = db.execute(
        scope_to_company(
            select(CompanyMembership, User)
            .join(User, User.id == CompanyMembership.user_id)
            .where(CompanyMembership.status != "removed")
            .order_by(User.display_name, User.email),
            CompanyMembership,
            actor,
        )
    ).all()
    ids = [m.id for m, _ in memberships]
    roles: dict[UUID, list[str]] = {i: [] for i in ids}
    if ids:
        for membership_id, key in db.execute(
            scope_to_company(
                select(MembershipRole.membership_id, Role.key)
                .join(Role, Role.id == MembershipRole.role_id)
                .where(MembershipRole.membership_id.in_(ids))
                .order_by(Role.key),
                MembershipRole,
                actor,
            )
        ):
            roles[membership_id].append(key)
    drivers = {
        d.membership_id: d.id
        for d in db.scalars(
            scope_to_company(select(Driver).where(Driver.membership_id.in_(ids)), Driver, actor)
        )
    } if ids else {}
    return [
        MemberRow(
            membership_id=m.id,
            user_id=u.id,
            display_name=u.display_name,
            email=u.email,
            status=m.status,
            roles=roles[m.id],
            driver_id=drivers.get(m.id),
        )
        for m, u in memberships
    ]


# ------------------------------------------------------------------ roles and status

MEMBERS_MANAGE = "company.members.manage"
STATUS_CHOICES = frozenset({MembershipStatus.ACTIVE.value, MembershipStatus.SUSPENDED.value})


class MemberChangeRejected(JobError):
    """The member change isn't allowed as asked (HTTP 422)."""


@dataclass(frozen=True)
class RoleRow:
    key: str
    name: str
    description: str | None


def list_roles(db: Session, actor: TenantContext) -> list[RoleRow]:
    """The company's roles, for the role picker. Needs ``company.members.view``."""
    require_permission(db, actor, MEMBERS_VIEW)
    rows = db.execute(
        scope_to_company(
            select(Role.key, Role.name, RoleTemplate.description)
            .outerjoin(RoleTemplate, RoleTemplate.id == Role.template_id)
            .order_by(Role.key),
            Role,
            actor,
        )
    ).all()
    return [RoleRow(key=k, name=n, description=d or None) for k, n, d in rows]


def _member_permissions(db: Session, company_id: UUID, membership_id: UUID) -> frozenset[str]:
    return frozenset(
        db.scalars(
            select(Permission.key)
            .join(role_permissions, role_permissions.c.permission_id == Permission.id)
            .join(MembershipRole, MembershipRole.role_id == role_permissions.c.role_id)
            .where(
                MembershipRole.membership_id == membership_id,
                MembershipRole.company_id == company_id,
            )
        )
    )


def _load_member(db: Session, actor: TenantContext, membership_id: UUID) -> CompanyMembership:
    membership = db.scalar(
        scope_to_company(
            select(CompanyMembership).where(
                CompanyMembership.id == membership_id,
                CompanyMembership.status != MembershipStatus.REMOVED.value,
            ),
            CompanyMembership,
            actor,
        ).with_for_update()
    )
    if membership is None:
        # Same answer for another company's member, a removed one, or a made-up id.
        raise JobNotFound("Member not found.")
    return membership


def change_role(
    db: Session, actor: TenantContext, *, membership_id: UUID, role_key: str, grant: bool
) -> bool:
    """Grant or remove one role through ``authz`` (no escalation, last-owner protected).

    Returns False when nothing changed. Changing your own roles is refused, so nobody can
    lock themselves out by accident or widen their own access.
    """
    membership = _load_member(db, actor, membership_id)
    if membership.id == actor.membership_id:
        raise MemberChangeRejected("You can't change your own roles. Ask another owner.")
    try:
        if grant:
            return authz.assign_role(db, actor, membership_id=membership.id, role_key=role_key)
        return authz.remove_role(db, actor, membership_id=membership.id, role_key=role_key)
    except authz.AuthorizationConflict as exc:
        raise MemberChangeRejected(str(exc)) from exc


def set_member_status(
    db: Session, actor: TenantContext, *, membership_id: UUID, status: str, reason: str
) -> CompanyMembership:
    """Suspend an active member or reactivate a suspended one. Audited with the reason.

    - Needs ``company.members.manage``, and the actor must already hold every permission the
      member holds, so a dispatcher can't suspend an owner.
    - You can't change your own status.
    - Suspending the last active owner is refused, under the same per-company lock that
      ``authz.remove_role`` takes.
    - A driver with an active or queued job is refused until dispatch moves those jobs.
    - Takes effect on the member's next request: every request re-checks for an active
      membership.
    """
    require_permission(db, actor, MEMBERS_MANAGE)
    if status not in STATUS_CHOICES:
        raise MemberChangeRejected("status must be 'active' or 'suspended'.")
    cleaned = _text(reason, "reason", max_len=500, required=True)
    if status == MembershipStatus.SUSPENDED.value:
        # Serialize every owner-reducing change before anything is read (see authz.remove_role).
        authz.lock_company_for_owner_change(db, actor.company_id)
    membership = _load_member(db, actor, membership_id)
    if membership.id == actor.membership_id:
        raise MemberChangeRejected("You can't change your own status.")
    beyond = _member_permissions(db, actor.company_id, membership.id) - effective_permissions(
        db, actor
    )
    if beyond:
        raise PermissionDenied("This member has access you don't have, so you can't change them.")
    current = membership.status
    if current == status:
        return membership
    if current not in STATUS_CHOICES:
        raise MemberChangeRejected(f"A member who is {current} can't be changed here.")
    if status == MembershipStatus.SUSPENDED.value:
        _refuse_last_owner(db, actor, membership)
        _refuse_open_driver_work(db, actor, membership)
    membership.status = status
    action = (
        "company.member_suspended"
        if status == MembershipStatus.SUSPENDED.value
        else "company.member_reactivated"
    )
    _audit(db, actor, action, "membership", membership.id, reason=cleaned, previous=current)
    db.flush()
    return membership


def _refuse_last_owner(db: Session, actor: TenantContext, membership: CompanyMembership) -> None:
    owner_role = db.scalar(
        select(Role.id).where(
            Role.company_id == actor.company_id, Role.key == authz.OWNER_ROLE_KEY
        )
    )
    if owner_role is None:
        return
    active_owners = set(
        db.scalars(
            select(CompanyMembership.id)
            .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
            .join(User, User.id == CompanyMembership.user_id)
            .where(
                MembershipRole.role_id == owner_role,
                CompanyMembership.company_id == actor.company_id,
                CompanyMembership.status == MembershipStatus.ACTIVE.value,
                User.is_active.is_(True),
            )
        )
    )
    if membership.id in active_owners and active_owners <= {membership.id}:
        raise MemberChangeRejected("You can't suspend the last active owner.")


def _refuse_open_driver_work(
    db: Session, actor: TenantContext, membership: CompanyMembership
) -> None:
    open_jobs = db.scalar(
        select(func.count())
        .select_from(JobAssignment)
        .join(Driver, Driver.id == JobAssignment.driver_id)
        .where(
            Driver.membership_id == membership.id,
            Driver.company_id == actor.company_id,
            JobAssignment.company_id == actor.company_id,
            JobAssignment.state.in_(
                [AssignmentState.ACTIVE.value, AssignmentState.QUEUED.value]
            ),
        )
    )
    if open_jobs:
        raise MemberChangeRejected(
            f"This driver still has {open_jobs} assigned or queued job(s). "
            "Reassign or return them first."
        )

"""Company staff directory: who belongs to the actor's company, with roles and driver status.

Read-only here; invitations and role changes have their own services. Every query is scoped
to the actor's company through ``scope_to_company`` and needs ``company.members.view``.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.fleet_models import Driver
from app.models import CompanyMembership, MembershipRole, Role, User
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

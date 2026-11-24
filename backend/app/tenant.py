from uuid import UUID

from sqlalchemy import Select

from app.models import CompanyMembership, MembershipStatus


class TenantAccessDenied(Exception):
    """Raised when an actor has no active membership in the requested tenant."""


def require_active_membership(
    membership: CompanyMembership | None,
    *,
    user_id: UUID,
    company_id: UUID,
) -> CompanyMembership:
    """Validate a membership already loaded using both trusted actor and tenant IDs."""
    if (
        membership is None
        or membership.user_id != user_id
        or membership.company_id != company_id
        or membership.status != MembershipStatus.ACTIVE.value
    ):
        raise TenantAccessDenied("Active company membership is required.")
    return membership


def scope_to_company(statement: Select, model: type, company_id: UUID) -> Select:
    """Apply an explicit company predicate to a tenant-owned ORM select."""
    if not hasattr(model, "company_id"):
        raise TypeError(f"{model.__name__} is not a tenant-owned model.")
    return statement.where(model.company_id == company_id)

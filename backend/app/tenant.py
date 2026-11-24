"""Server-side tenant context and company-scoped query helpers.

These are building blocks, not a complete authorization layer. ``user_id`` passed to
``load_active_membership`` must come from a verified server-side identity (a future
authenticated session), never from a request body, query string, or header.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Select, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import FromClause, Join

from app.models import Company, CompanyMembership, MembershipStatus, User


class TenantAccessDenied(Exception):
    """Raised when an actor has no usable active membership in the requested company."""


class TenantScopeError(ValueError):
    """Raised when a statement cannot be safely scoped to a tenant (programming error)."""


_CONSTRUCTION_TOKEN = object()


class TenantContext:
    """Proof that ``user_id`` holds an active membership in an active ``company_id``.

    Only ``load_active_membership`` can create one, so code that receives a
    TenantContext never handles an unvalidated company ID. Deliberately not a
    dataclass: ``dataclasses.replace`` would copy the construction token and allow
    forging a context for another company.
    """

    __slots__ = ("user_id", "company_id", "membership_id")

    user_id: UUID
    company_id: UUID
    membership_id: UUID

    def __init__(
        self, *, user_id: UUID, company_id: UUID, membership_id: UUID, _token: object = None
    ) -> None:
        if _token is not _CONSTRUCTION_TOKEN:
            raise TypeError("TenantContext can only be created by load_active_membership().")
        object.__setattr__(self, "user_id", user_id)
        object.__setattr__(self, "company_id", company_id)
        object.__setattr__(self, "membership_id", membership_id)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("TenantContext is immutable.")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("TenantContext is immutable.")

    def __copy__(self) -> TenantContext:
        return self

    def __deepcopy__(self, memo: dict) -> TenantContext:
        return self

    def __reduce__(self):  # pragma: no cover - explicit refusal
        raise TypeError("TenantContext cannot be pickled or reconstructed.")

    def __repr__(self) -> str:
        return (
            f"TenantContext(user_id={self.user_id}, company_id={self.company_id}, "
            f"membership_id={self.membership_id})"
        )


def load_active_membership(db: Session, *, user_id: UUID, company_id: UUID) -> TenantContext:
    """Resolve and validate membership in one query; fail closed on any mismatch.

    Requires: membership for exactly (user_id, company_id), membership status ``active``,
    user ``is_active``, and company ``is_active``.
    """
    row = db.execute(
        select(CompanyMembership.id)
        .join(User, User.id == CompanyMembership.user_id)
        .join(Company, Company.id == CompanyMembership.company_id)
        .where(
            CompanyMembership.user_id == user_id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == MembershipStatus.ACTIVE.value,
            User.is_active.is_(True),
            Company.is_active.is_(True),
        )
    ).first()
    if row is None:
        raise TenantAccessDenied("Active company membership is required.")
    return TenantContext(
        user_id=user_id,
        company_id=company_id,
        membership_id=row.id,
        _token=_CONSTRUCTION_TOKEN,
    )


def require_active_membership(
    membership: CompanyMembership | None,
    *,
    user_id: UUID,
    company_id: UUID,
) -> CompanyMembership:
    """Validate an already-loaded membership (and its user/company) against trusted IDs.

    Prefer ``load_active_membership``; this exists for callers that already hold the
    ORM object. It loads ``membership.user`` and ``membership.company`` if needed.
    """
    if (
        membership is None
        or membership.user_id != user_id
        or membership.company_id != company_id
        or membership.status != MembershipStatus.ACTIVE.value
        or membership.user is None
        or not membership.user.is_active
        or membership.company is None
        or not membership.company.is_active
    ):
        raise TenantAccessDenied("Active company membership is required.")
    return membership


def _from_leaves(from_clause: FromClause) -> list[FromClause]:
    """Flatten a (possibly nested) JOIN into its table/alias/subquery leaves."""
    if isinstance(from_clause, Join):
        return _from_leaves(from_clause.left) + _from_leaves(from_clause.right)
    return [from_clause]


def scope_to_company(statement: Select, model: Any, tenant: TenantContext) -> Select:
    """Apply the validated tenant's company predicate to a tenant-owned entity in ``statement``.

    ``model`` may be a mapped class or an ``aliased()`` entity, and must be one of the
    tables/aliases the statement already selects FROM (directly or via JOIN). Fails closed
    with ``TenantScopeError`` instead of letting SQLAlchemy add an unjoined FROM element,
    which would yield a cartesian product that leaves the selected rows unscoped.
    """
    if not isinstance(tenant, TenantContext):
        raise TypeError("scope_to_company requires a TenantContext, not a raw company ID.")
    if not hasattr(model, "company_id"):
        name = getattr(model, "__name__", repr(model))
        raise TypeError(f"{name} is not a tenant-owned model.")

    froms = statement.get_final_froms()
    if len(froms) != 1:
        raise TenantScopeError(
            "scope_to_company requires a statement with exactly one FROM element "
            f"(join related tables explicitly); found {len(froms)}."
        )
    target = inspect(model).selectable._deannotate()
    leaves = [leaf._deannotate() for leaf in _from_leaves(froms[0])]
    if not any(leaf is target for leaf in leaves):
        raise TenantScopeError(
            "The scoped model/alias is not part of the statement's FROM/JOIN clause."
        )

    scoped = statement.where(model.company_id == tenant.company_id)
    after = scoped.get_final_froms()
    after_leaves = (
        [leaf._deannotate() for leaf in _from_leaves(after[0])] if len(after) == 1 else []
    )
    if len(after_leaves) != len(leaves) or any(
        x is not y for x, y in zip(after_leaves, leaves, strict=True)
    ):
        raise TenantScopeError("Tenant predicate would change the statement's FROM clause.")
    return scoped

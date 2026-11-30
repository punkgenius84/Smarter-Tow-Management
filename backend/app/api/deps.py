"""Request dependencies: the authenticated session plus a verified tenant context."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app import mfa, rate_limits
from app.auth import AuthenticatedSession, get_authenticated_session, require_csrf
from app.db import get_db
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

DB = Annotated[Session, Depends(get_db)]

# Per-user request budgets for the company API, shared by every worker (PostgreSQL), per
# fixed one-minute window. Generous for a busy dispatch desk; they stop a stolen session or
# a runaway client from scraping or hammering the API. Reads and writes have separate
# budgets, so heavy board polling never blocks a status change.
API_WINDOW_SECONDS = 60
API_READS_PER_WINDOW = 300
API_WRITES_PER_WINDOW = 120


def _spend(db: Session, auth: AuthenticatedSession, kind: str, limit: int) -> None:
    rate_limits.hit(
        db,
        rate_limits.limit_key("api", kind, auth.user.id),
        limit=limit,
        window_seconds=API_WINDOW_SECONDS,
        detail="Too many requests. Slow down and try again shortly.",
    )


def _resolve(db: Session, auth: AuthenticatedSession, company_id: UUID) -> TenantContext:
    try:
        tenant = load_active_membership(db, user_id=auth.user.id, company_id=company_id)
    except TenantAccessDenied as exc:
        # Same answer for an unknown company and one the user isn't an active member of.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Company access denied."
        ) from exc
    # ADR-0006 §9: company administrators need a verified second factor, on every request
    # for a company they administer (any route, read or write). Others are unaffected.
    if mfa.requires_mfa(db, tenant) and not mfa.session_satisfies_mfa(db, auth.session):
        raise mfa.MfaRequired(enrolled=mfa.is_enrolled(db, auth.user.id))
    return tenant


def tenant_reader(
    company_id: Annotated[UUID, Path()],
    db: DB,
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
) -> TenantContext:
    """Read access: a valid session, the user's read budget, and an active membership."""
    _spend(db, auth, "read", API_READS_PER_WINDOW)
    return _resolve(db, auth, company_id)


def tenant_writer(
    company_id: Annotated[UUID, Path()],
    db: DB,
    auth: Annotated[AuthenticatedSession, Depends(require_csrf)],
) -> TenantContext:
    """Write access: a valid session with its CSRF token and a trusted Origin, the user's
    write budget, and an active membership."""
    _spend(db, auth, "write", API_WRITES_PER_WINDOW)
    return _resolve(db, auth, company_id)


Reader = Annotated[TenantContext, Depends(tenant_reader)]
Writer = Annotated[TenantContext, Depends(tenant_writer)]

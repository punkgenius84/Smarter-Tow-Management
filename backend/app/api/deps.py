"""Request dependencies: the authenticated session plus a verified tenant context."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.auth import AuthenticatedSession, get_authenticated_session, require_csrf
from app.db import get_db
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

DB = Annotated[Session, Depends(get_db)]


def _resolve(db: Session, auth: AuthenticatedSession, company_id: UUID) -> TenantContext:
    try:
        return load_active_membership(db, user_id=auth.user.id, company_id=company_id)
    except TenantAccessDenied as exc:
        # Same answer for an unknown company and one the user isn't an active member of.
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Company access denied."
        ) from exc


def tenant_reader(
    company_id: Annotated[UUID, Path()],
    db: DB,
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
) -> TenantContext:
    """Read access: a valid session and an active membership in the path's company."""
    return _resolve(db, auth, company_id)


def tenant_writer(
    company_id: Annotated[UUID, Path()],
    db: DB,
    auth: Annotated[AuthenticatedSession, Depends(require_csrf)],
) -> TenantContext:
    """Write access: as for reads, plus the session's CSRF token and a trusted Origin."""
    return _resolve(db, auth, company_id)


Reader = Annotated[TenantContext, Depends(tenant_reader)]
Writer = Annotated[TenantContext, Depends(tenant_writer)]

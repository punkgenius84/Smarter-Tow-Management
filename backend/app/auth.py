"""First-party browser authentication and opaque server-side sessions.

No endpoint trusts a client-supplied user identity. Tenant selection is validated
against an active membership after the session has authenticated the user.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import AuditEvent, User, UserSession
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
password_hash = PasswordHash.recommended()

IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
ABSOLUTE_HOURS = int(os.getenv("SESSION_ABSOLUTE_HOURS", "12"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
COOKIE_NAME = "__Host-stm_session" if COOKIE_SECURE else "stm_session"
COOKIE_MAX_AGE = ABSOLUTE_HOURS * 60 * 60
TRUSTED_ORIGINS = {
    origin.strip().rstrip("/")
    for origin in os.getenv("TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
}


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class TenantSelection(BaseModel):
    company_id: UUID


class AuthenticatedSession:
    __slots__ = ("user", "session")

    def __init__(self, user: User, session: UserSession) -> None:
        self.user = user
        self.session = session


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if not origin or origin.rstrip("/") not in TRUSTED_ORIGINS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted request origin.")


def _check_csrf(request: Request, session: UserSession, csrf_token: str | None) -> None:
    _check_origin(request)
    if not csrf_token or not hmac.compare_digest(_digest(csrf_token), session.csrf_hash):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")


def get_authenticated_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AuthenticatedSession:
    raw_secret = request.cookies.get(COOKIE_NAME)
    if not raw_secret:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    now = _now()
    record = db.scalar(
        select(UserSession)
        .where(
            UserSession.secret_hash == _digest(raw_secret),
            UserSession.revoked_at.is_(None),
            UserSession.idle_expires_at > now,
            UserSession.absolute_expires_at > now,
        )
        .with_for_update()
    )
    if record is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")
    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        record.revoked_at = now
        record.revoke_reason = "user_inactive"
        db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required.")

    absolute_expiry = record.absolute_expires_at
    record.last_seen_at = now
    record.idle_expires_at = min(now + timedelta(minutes=IDLE_MINUTES), absolute_expiry)
    db.flush()
    return AuthenticatedSession(user, record)


def require_csrf(
    request: Request,
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthenticatedSession:
    _check_csrf(request, auth.session, csrf_token)
    return auth


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, str]:
    _check_origin(request)
    user = db.scalar(select(User).where(User.email == str(payload.email).strip().lower()))
    # Keep the response identical for unknown users and users without a password.
    if user is None or not user.is_active or not user.password_hash:
        password_hash.verify(payload.password, "$argon2id$v=19$m=65536,t=3,p=4$ZHVtbXk$ZHVtbXk")
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")
    verified, replacement_hash = password_hash.verify_and_update(payload.password, user.password_hash)
    if not verified:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")
    if replacement_hash:
        user.password_hash = replacement_hash

    now = _now()
    raw_secret = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    expires = now + timedelta(hours=ABSOLUTE_HOURS)
    session = UserSession(
        user_id=user.id,
        secret_hash=_digest(raw_secret),
        csrf_hash=_digest(csrf_token),
        last_seen_at=now,
        idle_expires_at=min(now + timedelta(minutes=IDLE_MINUTES), expires),
        absolute_expires_at=expires,
    )
    db.add(session)
    db.add(AuditEvent(
        company_id=None,
        actor_user_id=user.id,
        action="auth.login",
        target_type="user",
        target_id=str(user.id),
        details={"session_id": str(session.id)},
    ))
    db.commit()
    response.set_cookie(
        key=COOKIE_NAME,
        value=raw_secret,
        max_age=COOKIE_MAX_AGE,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return {"csrf_token": csrf_token, "user_id": str(user.id), "email": user.email}


@router.get("/me")
def me(auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)]) -> dict[str, str]:
    return {"user_id": str(auth.user.id), "email": auth.user.email}


@router.post("/tenant")
def select_tenant(
    payload: TenantSelection,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[AuthenticatedSession, Depends(require_csrf)],
) -> dict[str, str]:
    try:
        context: TenantContext = load_active_membership(
            db, user_id=auth.user.id, company_id=payload.company_id
        )
    except TenantAccessDenied as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Company access denied.") from exc
    db.add(AuditEvent(
        company_id=context.company_id,
        actor_user_id=auth.user.id,
        action="auth.tenant_selected",
        target_type="company",
        target_id=str(context.company_id),
        details={"membership_id": str(context.membership_id)},
    ))
    db.commit()
    return {"company_id": str(context.company_id), "membership_id": str(context.membership_id)}


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    auth: Annotated[AuthenticatedSession, Depends(require_csrf)],
) -> Response:
    auth.session.revoked_at = _now()
    auth.session.revoke_reason = "logout"
    db.add(AuditEvent(
        company_id=None,
        actor_user_id=auth.user.id,
        action="auth.logout",
        target_type="user",
        target_id=str(auth.user.id),
        details={"session_id": str(auth.session.id)},
    ))
    db.commit()
    response.delete_cookie(key=COOKIE_NAME, path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response

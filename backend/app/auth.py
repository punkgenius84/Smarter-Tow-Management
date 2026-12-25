"""First-party browser authentication and opaque server-side sessions.

No endpoint trusts a client-supplied user identity. Tenant selection is validated
against an active membership after the session has authenticated the user.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config_check import STRICT_ENVIRONMENTS, app_env
from app.db import get_db
from app.models import (
    AuditEvent,
    AuthRateLimit,
    Company,
    CompanyMembership,
    MembershipStatus,
    User,
    UserSession,
)
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
password_hash = PasswordHash.recommended()
DUMMY_PASSWORD_HASH = password_hash.hash("constant-invalid-login-verification-secret")

IDLE_MINUTES = int(os.getenv("SESSION_IDLE_MINUTES", "30"))
ABSOLUTE_HOURS = int(os.getenv("SESSION_ABSOLUTE_HOURS", "12"))
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"
COOKIE_NAME = "__Host-stm_session" if COOKIE_SECURE else "stm_session"
COOKIE_MAX_AGE = ABSOLUTE_HOURS * 60 * 60
APP_ENV = app_env()  # strict: an unrecognized value fails at import
RATE_LIMIT_KEY = os.getenv("AUTH_RATE_LIMIT_KEY", "local-development-rate-limit-key")
CSRF_KEY = os.getenv("AUTH_CSRF_KEY", "local-development-csrf-signing-key")
# Encrypts authenticator-app secrets and keys recovery-code hashes (app.mfa).
MFA_KEY = os.getenv("AUTH_MFA_KEY", "local-development-mfa-encryption-key")
# A pending (password-only) session must complete two-factor within this time.
MFA_PENDING_MINUTES = 5
PREAUTH_COOKIE_NAME = "__Host-stm_pre_auth_csrf" if COOKIE_SECURE else "stm_pre_auth_csrf"
TRUSTED_DEVICE_COOKIE_NAME = "__Host-stm_trusted_device" if COOKIE_SECURE else "stm_trusted_device"
TRUSTED_DEVICE_MAX_AGE = 30 * 24 * 60 * 60
HASH_SEMAPHORE = threading.BoundedSemaphore(4)
TRUSTED_ORIGINS = {
    origin.strip().rstrip("/")
    for origin in os.getenv("TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
}
if APP_ENV in STRICT_ENVIRONMENTS and (
    not COOKIE_SECURE
    or not TRUSTED_ORIGINS
    or len(os.getenv("AUTH_RATE_LIMIT_KEY", "")) < 32
    or len(os.getenv("AUTH_CSRF_KEY", "")) < 32
    or len(os.getenv("AUTH_MFA_KEY", "")) < 32
    or hmac.compare_digest(RATE_LIMIT_KEY, CSRF_KEY)
    or hmac.compare_digest(MFA_KEY, RATE_LIMIT_KEY)
    or hmac.compare_digest(MFA_KEY, CSRF_KEY)
):
    raise RuntimeError(
        "Staging and production require Secure cookies, explicit TRUSTED_ORIGINS, and separate "
        "32+ character AUTH_RATE_LIMIT_KEY, AUTH_CSRF_KEY and AUTH_MFA_KEY values."
    )


def reject_control_characters(value: str) -> str:
    """Refuse text with control characters (including NUL), which no email address has and
    which the database can't store, so bad input gets a 422 rather than a server error.
    Surrounding whitespace (a pasted newline) is left for the caller's usual trim."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value.strip()):
        raise ValueError("Email addresses can't contain control characters.")
    return value


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("email")
    @classmethod
    def email_characters(cls, value: str) -> str:
        return reject_control_characters(value)

    @field_validator("password")
    @classmethod
    def password_byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 1024:
            raise ValueError("Password must be at most 1024 UTF-8 bytes.")
        return value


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
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Untrusted request origin."
        )


def _check_csrf(request: Request, session: UserSession, csrf_token: str | None) -> None:
    _check_origin(request)
    if not csrf_token or not hmac.compare_digest(_digest(csrf_token), session.csrf_hash):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed.")


def check_pre_auth_csrf(request: Request, header_token: str | None) -> None:
    """Origin plus the double-submit pre-auth token, for calls made before a session."""
    _check_origin(request)
    preauth_cookie = request.cookies.get(PREAUTH_COOKIE_NAME)
    if (
        not header_token
        or not preauth_cookie
        or not hmac.compare_digest(header_token, preauth_cookie)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Pre-auth CSRF validation failed."
        )


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _rate_limit_key(value: str) -> str:
    return hmac.new(RATE_LIMIT_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def _csrf_token_for_session(session_id: UUID) -> str:
    """Derive a recoverable, session-bound CSRF token with its own signing key."""
    return hmac.new(CSRF_KEY.encode(), f"csrf:{session_id}".encode(), hashlib.sha256).hexdigest()


def _throttle_error(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many login attempts. Try again later.",
        headers={"Retry-After": str(max(1, retry_after))},
    )


def _login_rate_limit_keys(email: str, client_ip: str) -> dict[str, str]:
    return {
        "account_ip": _rate_limit_key(f"account-ip:{email}:{client_ip}"),
        "ip": _rate_limit_key(f"ip:{client_ip}"),
        "account": _rate_limit_key(f"account:{email}"),
    }


def _reserve_login_attempt(
    db: Session, *, email: str, client_ip: str, trusted_device: bool
) -> dict[str, str]:
    """Atomically reserve all throttle budgets before expensive password hashing.

    The admit/reject decision is made **inside** the transaction that upserted the rows,
    while PostgreSQL still holds their row locks, and every admission stamps the
    account row's ``last_attempt_at``. Concurrent logins for one account therefore queue
    on that row and each sees the previous admission, so a parallel burst (even spread
    across source IPs) can't all pass the account-wide progressive delay together.
    A rejected request rolls back its own increments and consumes no budget.
    """
    keys = _login_rate_limit_keys(email, client_ip)
    db.execute(
        delete(AuthRateLimit).where(
            AuthRateLimit.window_started_at < func.now() - text("interval '1 day'")
        )
    )
    rows = {}
    # Fixed key order (dict insertion order) keeps lock acquisition order consistent.
    for label, key_hash in keys.items():
        expired = AuthRateLimit.window_started_at < func.now() - text("interval '15 minutes'")
        statement = (
            pg_insert(AuthRateLimit)
            .values(
                key_hash=key_hash,
                window_started_at=func.now(),
                last_attempt_at=func.now(),
                attempts=0,
                pending_attempts=1,
            )
            .on_conflict_do_update(
                index_elements=[AuthRateLimit.key_hash],
                set_={
                    "window_started_at": case(
                        (expired, func.now()), else_=AuthRateLimit.window_started_at
                    ),
                    "attempts": case((expired, 0), else_=AuthRateLimit.attempts),
                    "pending_attempts": case(
                        (expired, 1), else_=AuthRateLimit.pending_attempts + 1
                    ),
                },
            )
            .returning(
                AuthRateLimit.attempts,
                AuthRateLimit.pending_attempts,
                AuthRateLimit.window_started_at,
                AuthRateLimit.last_attempt_at,
            )
        )
        rows[label] = db.execute(statement).one()
    now = db.scalar(select(func.clock_timestamp()))
    for label, limit in (("account_ip", 10), ("ip", 30)):
        attempts, pending, window_started, _ = rows[label]
        if attempts + pending > limit:
            db.rollback()
            remaining = int((window_started + timedelta(minutes=15) - now).total_seconds())
            raise _throttle_error(max(1, remaining))
    attempts, pending, _window_started, last_attempt = rows["account"]
    # ``pending`` includes this request; earlier in-flight attempts count too.
    if not trusted_device and attempts + pending > 5:
        delay = min(2 ** min(max(attempts + pending - 5, 1), 8), 300)
        retry_at = last_attempt + timedelta(seconds=delay)
        if retry_at > now:
            db.rollback()
            raise _throttle_error(int((retry_at - now).total_seconds() + 0.999))
    db.execute(
        update(AuthRateLimit)
        .where(AuthRateLimit.key_hash == keys["account"])
        .values(last_attempt_at=func.clock_timestamp())
    )
    db.commit()
    return keys


def _release_login_reservation(db: Session, keys: dict[str, str]) -> None:
    db.execute(
        update(AuthRateLimit)
        .where(AuthRateLimit.key_hash.in_(keys.values()))
        .values(pending_attempts=func.greatest(AuthRateLimit.pending_attempts - 1, 0))
    )
    db.execute(
        delete(AuthRateLimit).where(
            AuthRateLimit.key_hash.in_(keys.values()),
            AuthRateLimit.attempts == 0,
            AuthRateLimit.pending_attempts == 0,
        )
    )
    db.commit()


def _finalize_failed_login(db: Session, keys: dict[str, str]) -> None:
    db.execute(
        update(AuthRateLimit)
        .where(AuthRateLimit.key_hash.in_(keys.values()))
        .values(
            pending_attempts=func.greatest(AuthRateLimit.pending_attempts - 1, 0),
            attempts=AuthRateLimit.attempts + 1,
            last_attempt_at=func.now(),
        )
    )
    db.commit()


def _finalize_successful_login(db: Session, keys: dict[str, str]) -> None:
    account_keys = (keys["account_ip"], keys["account"])
    db.execute(
        update(AuthRateLimit)
        .where(AuthRateLimit.key_hash.in_(keys.values()))
        .values(
            pending_attempts=func.greatest(AuthRateLimit.pending_attempts - 1, 0),
            attempts=case(
                (AuthRateLimit.key_hash.in_(account_keys), 0), else_=AuthRateLimit.attempts
            ),
        )
    )
    db.execute(
        delete(AuthRateLimit).where(
            AuthRateLimit.key_hash.in_(keys.values()),
            AuthRateLimit.attempts == 0,
            AuthRateLimit.pending_attempts == 0,
        )
    )
    db.commit()


def _credential_binding(user: User) -> str:
    """Changes whenever the password (hash) changes, revoking every trusted device."""
    return hashlib.sha256((user.password_hash or "").encode()).hexdigest()


def _trusted_device_signature(payload: str, binding: str) -> str:
    return hmac.new(
        CSRF_KEY.encode(), f"trusted-device:{payload}:{binding}".encode(), hashlib.sha256
    ).hexdigest()


def _trusted_device_token(user: User, *, issued_at: int | None = None) -> str:
    issued = int(datetime.now(UTC).timestamp()) if issued_at is None else issued_at
    payload = f"{user.id}.{issued}.{secrets.token_urlsafe(32)}"
    return f"{payload}.{_trusted_device_signature(payload, _credential_binding(user))}"


def _has_trusted_device(cookie: str | None, user: User) -> bool:
    """Valid only if signed for this user, for the current password, and < 30 days old.

    ``max_age`` on the cookie is only a browser hint; the age is enforced here.
    """
    if not cookie:
        return False
    try:
        token_user_id, issued_raw, nonce, signature = cookie.split(".", 3)
        UUID(token_user_id)
        issued = int(issued_raw)
    except (ValueError, TypeError):
        return False
    if token_user_id != str(user.id) or not nonce:
        return False
    expected = _trusted_device_signature(
        f"{token_user_id}.{issued_raw}.{nonce}", _credential_binding(user)
    )
    if not hmac.compare_digest(signature, expected):
        return False
    age = int(datetime.now(UTC).timestamp()) - issued
    return 0 <= age <= TRUSTED_DEVICE_MAX_AGE


def get_authenticated_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
) -> AuthenticatedSession:
    raw_secret = request.cookies.get(COOKIE_NAME)
    if not raw_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required."
        )

    pair = db.execute(
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(
            UserSession.secret_hash == _digest(raw_secret),
            UserSession.revoked_at.is_(None),
            UserSession.idle_expires_at > func.now(),
            UserSession.absolute_expires_at > func.now(),
            User.is_active.is_(True),
        )
    ).one_or_none()
    if pair is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required."
        )
    record, user = pair
    if record.mfa_pending:
        # Password step only: nothing but the verification endpoint accepts this session.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Two-factor verification required.",
        )

    # Refresh at most once per minute. The conditional UPDATE prevents parallel requests
    # from moving the idle deadline backwards or contending on every SPA request.
    refreshed = db.execute(
        update(UserSession)
        .where(
            UserSession.id == record.id,
            UserSession.last_seen_at < func.now() - text("interval '60 seconds'"),
        )
        .values(
            last_seen_at=func.now(),
            idle_expires_at=func.least(
                func.now() + timedelta(minutes=IDLE_MINUTES),
                UserSession.absolute_expires_at,
            ),
        )
        .returning(UserSession.id)
    ).scalar_one_or_none()
    if refreshed is not None:
        db.commit()
    return AuthenticatedSession(user, record)


def require_csrf(
    request: Request,
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthenticatedSession:
    _check_csrf(request, auth.session, csrf_token)
    return auth


def get_pending_session(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> AuthenticatedSession:
    """A live *pending* session (password passed, second factor not yet), with CSRF."""
    raw_secret = request.cookies.get(COOKIE_NAME)
    pair = None
    if raw_secret:
        pair = db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(
                UserSession.secret_hash == _digest(raw_secret),
                UserSession.mfa_pending.is_(True),
                UserSession.revoked_at.is_(None),
                UserSession.idle_expires_at > func.now(),
                UserSession.absolute_expires_at > func.now(),
                User.is_active.is_(True),
            )
        ).one_or_none()
    if pair is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in again; the two-factor step expired or was already used.",
        )
    _check_csrf(request, pair[0], csrf_token)
    return AuthenticatedSession(pair[1], pair[0])


def issue_session(
    db: Session, response: Response, user: User, *, pending: bool, mfa_verified: bool
) -> UserSession:
    """Create a session, set its cookie, audit it, and commit. Returns the session row;
    the caller returns its CSRF token. Pending sessions live ``MFA_PENDING_MINUTES``."""
    # Use PostgreSQL time for both persisted expiry timestamps and later validation.
    now = db.scalar(select(func.now()))
    raw_secret = secrets.token_urlsafe(32)
    session_id = UUID(bytes=secrets.token_bytes(16), version=4)
    if pending:
        expires = now + timedelta(minutes=MFA_PENDING_MINUTES)
        idle = expires
    else:
        expires = now + timedelta(hours=ABSOLUTE_HOURS)
        idle = min(now + timedelta(minutes=IDLE_MINUTES), expires)
    session = UserSession(
        id=session_id,
        user_id=user.id,
        secret_hash=_digest(raw_secret),
        csrf_hash=_digest(_csrf_token_for_session(session_id)),
        last_seen_at=now,
        idle_expires_at=idle,
        absolute_expires_at=expires,
        mfa_pending=pending,
        # Wall-clock, so it orders correctly against the enrollment it satisfies.
        mfa_verified_at=db.scalar(select(func.clock_timestamp())) if mfa_verified else None,
    )
    db.add(session)
    db.flush()
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=user.id,
            action="auth.login_pending_mfa" if pending else "auth.login",
            target_type="user",
            target_id=str(user.id),
            details={"session_id": str(session.id), "mfa_verified": mfa_verified},
        )
    )
    db.commit()
    response.set_cookie(
        key=COOKIE_NAME,
        value=raw_secret,
        max_age=MFA_PENDING_MINUTES * 60 if pending else COOKIE_MAX_AGE,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
    )
    return session


@router.get("/csrf")
def pre_auth_csrf(response: Response) -> dict[str, str]:
    """Issue a short-lived pre-session token to protect login from CSRF."""
    token = secrets.token_urlsafe(32)
    response.set_cookie(
        key=PREAUTH_COOKIE_NAME,
        value=token,
        max_age=300,
        httponly=False,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return {"csrf_token": token}


def _verify_login_password(user: User | None, password: str) -> tuple[bool, str | None]:
    """Hash under the capacity semaphore; identical work for unknown users."""
    if not HASH_SEMAPHORE.acquire(timeout=2):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication capacity is busy.",
        )
    try:
        if user is None or not user.is_active or not user.password_hash:
            password_hash.verify(password, DUMMY_PASSWORD_HASH)
            return False, None
        return password_hash.verify_and_update(password, user.password_hash)
    finally:
        HASH_SEMAPHORE.release()


@router.post("/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
) -> dict[str, object]:
    check_pre_auth_csrf(request, pre_auth_csrf)
    normalized_email = str(payload.email).strip().lower()
    client_ip = request.client.host if request.client else "unknown"
    user = db.scalar(select(User).where(User.email == normalized_email))
    trusted_device = bool(
        user is not None
        and user.is_active
        and _has_trusted_device(request.cookies.get(TRUSTED_DEVICE_COOKIE_NAME), user)
    )
    reservation_keys = _reserve_login_attempt(
        db, email=normalized_email, client_ip=client_ip, trusted_device=trusted_device
    )
    try:
        verified, replacement_hash = _verify_login_password(user, payload.password)
    except BaseException:
        # Busy capacity or any unexpected error: never leave a reservation stuck.
        db.rollback()
        _release_login_reservation(db, reservation_keys)
        raise
    if not verified:
        _finalize_failed_login(db, reservation_keys)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if replacement_hash:
        user.password_hash = replacement_hash
    _finalize_successful_login(db, reservation_keys)

    from app.mfa import is_enrolled  # local import: app.mfa imports this module

    two_factor = is_enrolled(db, user.id)
    response.delete_cookie(
        key=PREAUTH_COOKIE_NAME, path="/", secure=COOKIE_SECURE, samesite="strict"
    )
    session = issue_session(db, response, user, pending=two_factor, mfa_verified=False)
    csrf_token = _csrf_token_for_session(session.id)
    response.set_cookie(
        key=TRUSTED_DEVICE_COOKIE_NAME,
        value=_trusted_device_token(user),
        max_age=TRUSTED_DEVICE_MAX_AGE,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
        path="/",
    )
    return {
        "csrf_token": csrf_token,
        "user_id": str(user.id),
        "email": user.email,
        # When true, the next call must be POST /auth/mfa/verify with an authenticator or
        # recovery code; until then this session is accepted nowhere else.
        "mfa_required": two_factor,
    }


@router.get("/me")
def me(
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, str | bool]:
    # Refresh the stored CSRF verifier from the current key. This makes key rotation
    # independent of session validity while invalidating previously cached CSRF tokens.
    csrf_token = _csrf_token_for_session(auth.session.id)
    csrf_hash = _digest(csrf_token)
    if not hmac.compare_digest(auth.session.csrf_hash, csrf_hash):
        auth.session.csrf_hash = csrf_hash
        db.commit()
    return {
        "user_id": str(auth.user.id),
        "email": auth.user.email,
        "email_verified": auth.user.email_verified_at is not None,
        "csrf_token": csrf_token,
    }


@router.get("/companies")
def list_my_companies(
    auth: Annotated[AuthenticatedSession, Depends(get_authenticated_session)],
    db: Annotated[Session, Depends(get_db)],
) -> list[dict[str, str]]:
    """List only active companies to which the authenticated user belongs."""
    rows = db.execute(
        select(CompanyMembership, Company)
        .join(Company, Company.id == CompanyMembership.company_id)
        .where(
            CompanyMembership.user_id == auth.user.id,
            CompanyMembership.status == MembershipStatus.ACTIVE.value,
            Company.is_active.is_(True),
        )
        .order_by(Company.name, Company.id)
    ).all()
    return [
        {
            "company_id": str(membership.company_id),
            "membership_id": str(membership.id),
            "name": company.name,
            "timezone": company.timezone,
        }
        for membership, company in rows
    ]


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
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Company access denied."
        ) from exc
    db.add(
        AuditEvent(
            company_id=context.company_id,
            actor_user_id=auth.user.id,
            action="auth.tenant_selected",
            target_type="company",
            target_id=str(context.company_id),
            details={"membership_id": str(context.membership_id)},
        )
    )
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
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=auth.user.id,
            action="auth.logout",
            target_type="user",
            target_id=str(auth.user.id),
            details={"session_id": str(auth.session.id)},
        )
    )
    db.commit()
    response.delete_cookie(
        key=COOKIE_NAME, path="/", secure=COOKIE_SECURE, httponly=True, samesite="lax"
    )
    response.delete_cookie(
        key=TRUSTED_DEVICE_COOKIE_NAME,
        path="/",
        secure=COOKIE_SECURE,
        httponly=True,
        samesite="strict",
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    return response

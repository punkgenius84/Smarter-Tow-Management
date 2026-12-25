"""Password reset by emailed link (docs/EMAIL_RECOVERY_PLAN.md §2, Phase A).

``POST /api/v1/auth/password-reset/request {email}`` always answers 202 with the same body.
The response path only checks the origin and pre-auth CSRF token and charges the per-email
and per-IP budgets; looking up the account, creating the token and sending happen in a
background task after the response, so neither the answer nor its timing shows whether an
account exists (M1). Over a budget, the answer is the same and nothing is sent.

``POST /api/v1/auth/password-reset/complete {token, new_password}`` consumes the token in one
conditional UPDATE (H1), sets the new password, signs the account out everywhere, clears
its login throttle, marks the email verified (the link proved the inbox), audits
``auth.password_reset`` and queues a "password changed" notice. Two-factor is untouched:
an enrolled user still needs the authenticator at the next sign-in.

The link is ``APP_BASE_URL/reset-password#token=...``: after ``#``, so the token never
reaches a server log or a ``Referer`` header, and built only from configuration, never from
the request's Host header (M2).
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import auth
from app.account_models import TokenPurpose
from app.account_tokens import consume_link, issue, new_link_token
from app.db import SessionLocal, get_db
from app.mail import MailDeliveryError, Message, app_base_url, get_mailer
from app.models import AuditEvent, AuthRateLimit, User, UserSession
from app.notifications import deliver_due, queue_notice
from app.rate_limits import RateLimited, hit, limit_key

logger = logging.getLogger("stm.auth")
router = APIRouter(prefix="/api/v1/auth/password-reset", tags=["authentication"])

TOKEN_TTL = timedelta(minutes=30)
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_BYTES = 1024
REQUESTS_PER_EMAIL_PER_HOUR = 3
REQUESTS_PER_IP_PER_HOUR = 20
COMPLETIONS_PER_IP_PER_15_MIN = 10
ACCEPTED = "If that address has an account, we've sent a link to reset the password."
INVALID_LINK = "This reset link is invalid or has expired. Ask for a new one."

# Background work opens its own session after the response; tests point this elsewhere.
session_factory = SessionLocal


class ResetRequest(BaseModel):
    model_config = {"extra": "forbid"}
    email: str = Field(min_length=3, max_length=254)

    @field_validator("email")
    @classmethod
    def email_characters(cls, value: str) -> str:
        return auth.reject_control_characters(value)


class ResetCompletion(BaseModel):
    model_config = {"extra": "forbid"}
    token: str = Field(min_length=10, max_length=200)
    new_password: str = Field(min_length=1, max_length=1024)

    @field_validator("new_password")
    @classmethod
    def byte_limit(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError(f"Password must be at most {MAX_PASSWORD_BYTES} UTF-8 bytes.")
        return value


def _normalize(email: str) -> str:
    return email.strip().lower()


def send_reset_link(email: str, ip_hash: str) -> None:
    """Background task: look up the account, issue a link, send it. Never raises."""
    mailer = get_mailer()
    db = session_factory()
    try:
        user = db.scalar(select(User).where(User.email == email))
        raw, token_hash = new_link_token()  # same work whether or not the account exists
        if user is None or not user.is_active or not mailer.enabled:
            db.rollback()
            return
        issue(
            db,
            user_id=user.id,
            purpose=TokenPurpose.PASSWORD_RESET,
            token_hash=token_hash,
            ttl=TOKEN_TTL,
            requested_ip_hash=ip_hash,
        )
        db.add(
            AuditEvent(
                company_id=None,
                actor_user_id=None,
                action="auth.password_reset_requested",
                target_type="user",
                target_id=str(user.id),
                details={},
            )
        )
        db.commit()
        link = f"{app_base_url()}/reset-password#token={raw}"
        try:
            mailer.send(
                Message(
                    to=user.email,
                    subject="Reset your Smarter Tow password",
                    text=(
                        "Someone asked to reset the password for your Smarter Tow account. "
                        "To choose a new password, open this link within 30 minutes:\n\n"
                        f"{link}\n\n"
                        "If you didn't ask for this, you can ignore this email; your password "
                        "stays the same. Nobody from Smarter Tow will ever ask for your "
                        "password."
                    ),
                    idempotency_key=f"password-reset/{token_hash[:32]}",
                )
            )
        except MailDeliveryError as exc:
            db.add(
                AuditEvent(
                    company_id=None,
                    actor_user_id=None,
                    action="mail.delivery_failed",
                    target_type="user",
                    target_id=str(user.id),
                    details={"message": "password_reset", "error": exc.kind[:80]},
                )
            )
            db.commit()
            logger.warning("Password reset mail not delivered", extra={"error_type": exc.kind})
    except Exception:
        db.rollback()
        logger.exception("Password reset request failed")
    finally:
        db.close()


def deliver_notices() -> None:
    try:
        deliver_due(session_factory, get_mailer())
    except Exception:
        logger.exception("Notice delivery failed")


@router.post("/request", status_code=status.HTTP_202_ACCEPTED)
def request_reset(
    payload: ResetRequest,
    request: Request,
    background: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
) -> dict[str, str]:
    auth.check_pre_auth_csrf(request, pre_auth_csrf)
    email = _normalize(payload.email)
    ip = auth.client_ip(request)
    try:
        # The per-email budget is charged before anything looks at the account (M1).
        hit(
            db,
            limit_key("pwreset-email", email),
            limit=REQUESTS_PER_EMAIL_PER_HOUR,
            window_seconds=3600,
        )
        hit(db, limit_key("pwreset-ip", ip), limit=REQUESTS_PER_IP_PER_HOUR, window_seconds=3600)
    except RateLimited:
        return {"detail": ACCEPTED}  # same answer; simply nothing is sent
    background.add_task(send_reset_link, email, limit_key("pwreset-requester", ip))
    return {"detail": ACCEPTED}


@router.post("/complete")
def complete_reset(
    payload: ResetCompletion,
    request: Request,
    background: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
) -> dict[str, str]:
    auth.check_pre_auth_csrf(request, pre_auth_csrf)
    ip = auth.client_ip(request)
    try:
        hit(
            db,
            limit_key("pwreset-complete-ip", ip),
            limit=COMPLETIONS_PER_IP_PER_15_MIN,
            window_seconds=900,
            detail="Too many attempts. Try again later.",
        )
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.detail,
            headers={"Retry-After": str(exc.retry_after)},
        ) from None

    # The UPDATE holds the token row until this transaction ends, so a parallel use waits
    # and then finds it used. A refusal below rolls back to the savepoint, which leaves
    # the link usable (and touches nothing else in the session).
    attempt = db.begin_nested()
    user_id = consume_link(db, payload.token, TokenPurpose.PASSWORD_RESET)
    user = db.get(User, user_id) if user_id else None
    refusal: tuple[int, str] | None = None
    password = payload.new_password
    if user is None or not user.is_active:
        refusal = (status.HTTP_400_BAD_REQUEST, INVALID_LINK)
    elif len(password) < MIN_PASSWORD_CHARS:
        refusal = (
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"Choose a password of at least {MIN_PASSWORD_CHARS} characters.",
        )
    elif password.strip().lower() == user.email:
        refusal = (
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "The password can't be your email address.",
        )
    if refusal is not None or user is None:
        attempt.rollback()
        code, detail = refusal or (status.HTTP_400_BAD_REQUEST, INVALID_LINK)
        raise HTTPException(status_code=code, detail=detail)

    user.password_hash = auth.password_hash.hash(password)
    user.email_verified_at = func.coalesce(User.email_verified_at, func.now())
    revoked = (
        db.execute(
            update(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .values(revoked_at=func.now(), revoke_reason="password_reset")
            .returning(UserSession.id)
        )
        .scalars()
        .all()
    )
    # As a successful sign-in does: clear this account's throttles (M4). The per-IP
    # counter stays, so resets can't be used to wash away an IP's failed attempts.
    keys = auth._login_rate_limit_keys(user.email, ip)
    db.execute(
        update(AuthRateLimit)
        .where(AuthRateLimit.key_hash.in_((keys["account"], keys["account_ip"])))
        .values(attempts=0)
    )
    now = db.scalar(select(func.now()))
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=user.id,
            action="auth.password_reset",
            target_type="user",
            target_id=str(user.id),
            details={"sessions_revoked": len(revoked)},
        )
    )
    queue_notice(db, user_id=user.id, kind="password_changed", payload={"at": now.isoformat()})
    attempt.commit()
    db.commit()
    background.add_task(deliver_notices)
    return {"detail": "Your password was changed. Sign in with your new password."}

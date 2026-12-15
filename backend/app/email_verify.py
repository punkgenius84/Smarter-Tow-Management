"""Verifying an account's email address (docs/EMAIL_RECOVERY_PLAN.md §4, Phase B).

``POST /api/v1/auth/email/verify-request`` (signed in, CSRF) emails a one-time link to the
signed-in account's own address. It's limited to 3 per hour per account, and a new request
replaces an older unused link. The link is ``APP_BASE_URL/verify-email#token=...`` (after
``#``, so the token never reaches a server log or ``Referer``; built only from
configuration, never from the request's Host header).

``POST /api/v1/auth/email/verify {token}`` (pre-auth CSRF, like a password reset) consumes
the link in one conditional UPDATE and sets ``users.email_verified_at``. It needs no
session: the link itself proves control of the inbox. A verified email is what PIN
recovery codes are sent to (``app.pin_recovery``).

Nothing here sends when mail is off: the request answers 409 so the screen can say so.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.orm import Session

from app import auth
from app.account_models import TokenPurpose
from app.account_tokens import consume_link, issue, new_link_token
from app.db import SessionLocal, get_db
from app.mail import MailDeliveryError, Message, app_base_url, get_mailer
from app.models import AuditEvent, User
from app.rate_limits import RateLimited, hit, limit_key

logger = logging.getLogger("stm.auth")
router = APIRouter(prefix="/api/v1/auth/email", tags=["authentication"])

TOKEN_TTL = timedelta(hours=24)
REQUESTS_PER_ACCOUNT_PER_HOUR = 3
COMPLETIONS_PER_IP_PER_15_MIN = 10
SENT = "We've sent a link to your email address. Open it within 24 hours to verify it."
ALREADY = "Your email address is already verified."
MAIL_OFF = "Email isn't set up on this server yet, so it can't send a verification link."
INVALID_LINK = "This verification link is invalid or has expired. Ask for a new one."

# Background tasks open their own session (the request's is closed by then).
session_factory = SessionLocal

DB = Annotated[Session, Depends(get_db)]
Writer = Annotated[auth.AuthenticatedSession, Depends(auth.require_csrf)]


class VerifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=1, max_length=200, repr=False)


def _audit(db: Session, user_id: UUID, action: str, **details) -> None:
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=user_id,
            action=action,
            target_type="user",
            target_id=str(user_id),
            details=details,
        )
    )


def send_verify_link(user_id: UUID) -> None:
    """Background task: issue a link and send it to the account's own address. Never raises."""
    mailer = get_mailer()
    db = session_factory()
    try:
        user = db.get(User, user_id)
        if user is None or not user.is_active or user.email_verified_at or not mailer.enabled:
            db.rollback()
            return
        raw, token_hash = new_link_token()
        issue(
            db,
            user_id=user.id,
            purpose=TokenPurpose.EMAIL_VERIFY,
            token_hash=token_hash,
            ttl=TOKEN_TTL,
        )
        _audit(db, user.id, "auth.email_verify_requested")
        db.commit()
        link = f"{app_base_url()}/verify-email#token={raw}"
        try:
            mailer.send(
                Message(
                    to=user.email,
                    subject="Verify your Smarter Tow email address",
                    text=(
                        "To confirm this is your email address for Smarter Tow, open this "
                        f"link within 24 hours:\n\n{link}\n\n"
                        "If you didn't ask for this, you can ignore this email. Nobody from "
                        "Smarter Tow will ever ask for your password or PIN."
                    ),
                    idempotency_key=f"email-verify/{token_hash[:32]}",
                )
            )
        except MailDeliveryError as exc:
            _audit(db, user.id, "mail.delivery_failed", message="email_verify", error=exc.kind[:80])
            db.commit()
            logger.warning("Verification mail not delivered", extra={"error_type": exc.kind})
    except Exception:
        db.rollback()
        logger.exception("Email verification request failed")
    finally:
        db.close()


@router.post("/verify-request", status_code=status.HTTP_202_ACCEPTED)
def request_verification(signed: Writer, background: BackgroundTasks, db: DB) -> dict[str, str]:
    if signed.user.email_verified_at is not None:
        return {"detail": ALREADY}
    if not get_mailer().enabled:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=MAIL_OFF)
    try:
        hit(
            db,
            limit_key("email-verify-account", str(signed.user.id)),
            limit=REQUESTS_PER_ACCOUNT_PER_HOUR,
            window_seconds=3600,
            detail="Too many verification emails. Try again later.",
        )
    except RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=exc.detail,
            headers={"Retry-After": str(exc.retry_after)},
        ) from None
    background.add_task(send_verify_link, signed.user.id)
    return {"detail": SENT}


@router.post("/verify")
def complete_verification(
    payload: VerifyIn,
    request: Request,
    db: DB,
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
) -> dict[str, str]:
    auth.check_pre_auth_csrf(request, pre_auth_csrf)
    try:
        hit(
            db,
            limit_key("email-verify-complete-ip", auth.client_ip(request)),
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
    attempt = db.begin_nested()
    user_id = consume_link(db, payload.token, TokenPurpose.EMAIL_VERIFY)
    user = db.get(User, user_id) if user_id else None
    if user is None or not user.is_active:
        attempt.rollback()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=INVALID_LINK)
    user.email_verified_at = func.coalesce(User.email_verified_at, func.now())
    _audit(db, user.id, "auth.email_verified")
    attempt.commit()
    db.commit()
    return {"detail": "Your email address is verified."}

"""Two-factor (authenticator app) routes under ``/api/v1/auth/mfa``. Rules live in
``app.mfa``; these handlers authenticate, validate, call one service, commit, respond."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import mfa
from app.auth import (
    AuthenticatedSession,
    _csrf_token_for_session,
    get_authenticated_session,
    get_pending_session,
    issue_session,
    require_csrf,
)
from app.db import get_db

router = APIRouter(prefix="/api/v1/auth/mfa", tags=["authentication"])

DB = Annotated[Session, Depends(get_db)]
Signed = Annotated[AuthenticatedSession, Depends(get_authenticated_session)]
Writer = Annotated[AuthenticatedSession, Depends(require_csrf)]
Pending = Annotated[AuthenticatedSession, Depends(get_pending_session)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PasswordIn(_In):
    current_password: str = Field(max_length=1024)


class CodeIn(_In):
    code: str = Field(min_length=6, max_length=6)


class VerifyIn(_In):
    code: str | None = Field(default=None, min_length=6, max_length=6)
    recovery_code: str | None = Field(default=None, max_length=64)


class DisableIn(_In):
    current_password: str = Field(max_length=1024)
    code: str = Field(min_length=6, max_length=6)


@router.get("")
def mfa_status(auth: Signed, db: DB) -> dict:
    return {
        **mfa.status(db, auth.user.id),
        "session_verified": auth.session.mfa_verified_at is not None,
    }


@router.post("/totp/setup")
def begin_setup(body: PasswordIn, auth: Writer, db: DB) -> dict:
    """A new secret for the authenticator app (show ``otpauth_uri`` as a QR code)."""
    result = mfa.begin_enrollment(db, auth.user, current_password=body.current_password)
    db.commit()
    return result


@router.post("/totp/confirm")
def confirm_setup(body: CodeIn, auth: Writer, db: DB) -> dict:
    """Turn two-factor on with a code from the app. Recovery codes are shown only now."""
    codes = mfa.confirm_enrollment(db, auth.user, auth.session, code=body.code)
    db.commit()
    return {"recovery_codes": codes}


@router.post("/verify")
def verify(body: VerifyIn, auth: Pending, response: Response, db: DB) -> dict:
    """Second sign-in step. Swaps the pending session for a new, verified one."""
    method = mfa.verify_second_factor(
        db, auth.user, code=body.code, recovery_code=body.recovery_code
    )
    auth.session.revoked_at = db.scalar(select(func.now()))
    auth.session.revoke_reason = "mfa_completed"
    session = issue_session(db, response, auth.user, pending=False, mfa_verified=True)
    left = mfa.status(db, auth.user.id)["recovery_codes_left"]
    return {
        "csrf_token": _csrf_token_for_session(session.id),
        "user_id": str(auth.user.id),
        "email": auth.user.email,
        "method": method,
        "recovery_codes_left": left,
    }


@router.post("/recovery-codes")
def regenerate(body: CodeIn, auth: Writer, db: DB) -> dict:
    codes = mfa.regenerate_recovery_codes(db, auth.user, code=body.code)
    db.commit()
    return {"recovery_codes": codes}


@router.post("/totp/disable", status_code=status.HTTP_204_NO_CONTENT)
def disable(body: DisableIn, auth: Writer, db: DB) -> Response:
    mfa.disable(db, auth.user, current_password=body.current_password, code=body.code)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)

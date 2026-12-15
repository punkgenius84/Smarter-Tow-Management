"""Authenticator-app two-factor authentication (TOTP), required for company admins.

ADR-0006 §9 requires MFA for company administrators before production. Here:

- **Who must use it:** anyone whose membership grants ``company.members.manage`` in the
  company a request is for (owners, and any custom role given that permission). The API
  refuses those requests unless the user is enrolled *and* this session passed the second
  factor (``app.api.deps``). Anyone else may turn it on voluntarily.
- **Enrolling:** re-enter the account password (shared ``app.reauth`` budget), scan the
  secret into an authenticator app, confirm with a code. Confirming returns ten one-time
  recovery codes, shown once.
- **Signing in:** an enrolled user's password login yields a short-lived *pending* session
  that only ``verify`` accepts. A correct authenticator or recovery code replaces it with a
  new, fully verified session (a new cookie: no session fixation).
- **Abuse limits:** every code check has a 5-failures-per-15-minutes budget per user,
  reserved before checking. A TOTP code is accepted at most once (``last_used_step``,
  updated under a row lock), so an intercepted code can't be replayed.
- **Storage:** the secret is encrypted with AES-GCM (key derived from ``AUTH_MFA_KEY``,
  bound to the user id); recovery codes are kept only as keyed hashes.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import rate_limits, reauth, totp
from app.auth import MFA_KEY
from app.authz import PermissionDenied, effective_permissions
from app.models import AuditEvent, MfaRecoveryCode, User, UserSession, UserTotp
from app.tenant import TenantContext

ADMIN_PERMISSION = "company.members.manage"
ISSUER = "Smarter Tow Management"
RECOVERY_CODE_COUNT = 10
CODE_MAX_FAILURES = 5
CODE_WINDOW_SECONDS = 15 * 60
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i lookalikes
_CIPHER_VERSION = b"\x01"

__all__ = [
    "MfaError",
    "MfaCodeRejected",
    "MfaRequired",
    "begin_enrollment",
    "confirm_enrollment",
    "disable",
    "is_enrolled",
    "regenerate_recovery_codes",
    "requires_mfa",
    "session_satisfies_mfa",
    "status",
    "verify_second_factor",
]


class MfaError(ValueError):
    """The request can't be done in the current two-factor state (422)."""


class MfaCodeRejected(PermissionDenied):
    """Wrong, expired or already-used code (403). Deliberately says no more than that."""

    def __init__(self) -> None:
        super().__init__("That code didn't work. Check your authenticator app and try again.")


class MfaRequired(Exception):  # noqa: N818 - reads as "MFA is required"
    """A company-admin request without a verified second factor (403 with a ``code``)."""

    def __init__(self, *, enrolled: bool) -> None:
        if enrolled:
            self.code = "mfa_verification_required"
            message = "Sign in again and enter your authenticator code to manage this company."
        else:
            self.code = "mfa_enrollment_required"
            message = (
                "Company administrators must turn on two-factor authentication "
                "(an authenticator app) before managing this company."
            )
        super().__init__(message)


# ------------------------------------------------------------------ crypto helpers


def _derive(label: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=label).derive(
        MFA_KEY.encode()
    )


def _cipher() -> AESGCM:
    return AESGCM(_derive(b"stm/totp-secret/v1"))


def _encrypt(user_id: UUID, secret: bytes) -> bytes:
    nonce = os.urandom(12)
    return _CIPHER_VERSION + nonce + _cipher().encrypt(nonce, secret, user_id.bytes)


def _decrypt(user_id: UUID, blob: bytes) -> bytes:
    if blob[:1] != _CIPHER_VERSION:
        raise MfaError("Unsupported two-factor secret format.")
    return _cipher().decrypt(blob[1:13], blob[13:], user_id.bytes)


def _normalize_recovery(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def _recovery_hash(code: str) -> str:
    return hmac.new(
        _derive(b"stm/recovery-code/v1"), _normalize_recovery(code).encode(), hashlib.sha256
    ).hexdigest()


def _new_recovery_codes(db: Session, user_id: UUID) -> list[str]:
    db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user_id))
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(10))  # ~49.5 bits
        code = f"{raw[:5]}-{raw[5:]}"
        db.add(MfaRecoveryCode(user_id=user_id, code_hash=_recovery_hash(code)))
        codes.append(code)
    db.flush()
    return codes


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


def _notice(db: Session, user_id: UUID, kind: str) -> None:
    """Queue a security notice in this transaction (sent after commit, best-effort)."""
    from app.notifications import queue_notice

    at = db.scalar(select(func.now())).isoformat()
    queue_notice(db, user_id=user_id, kind=kind, payload={"at": at})


def _code_key(user_id: UUID) -> str:
    return rate_limits.limit_key("mfa-code", user_id)


def _reserve_code_attempt(db: Session, user_id: UUID) -> str:
    key = _code_key(user_id)
    rate_limits.reserve_failure(
        db,
        key,
        max_failures=CODE_MAX_FAILURES,
        window_seconds=CODE_WINDOW_SECONDS,
        detail="Too many code attempts. Wait a few minutes and try again.",
    )
    return key


def _row(db: Session, user_id: UUID, *, lock: bool = False) -> UserTotp | None:
    statement = select(UserTotp).where(UserTotp.user_id == user_id)
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _accept_totp(db: Session, row: UserTotp, code: str) -> bool:
    """Check ``code`` against a row locked by the caller; record its step if accepted."""
    step = totp.matching_step(
        _decrypt(row.user_id, row.secret_ciphertext), code, after_step=row.last_used_step
    )
    if step is None:
        return False
    row.last_used_step = step
    return True


# ------------------------------------------------------------------ queries


def is_enrolled(db: Session, user_id: UUID) -> bool:
    return (
        db.scalar(
            select(UserTotp.user_id).where(
                UserTotp.user_id == user_id, UserTotp.confirmed_at.is_not(None)
            )
        )
        is not None
    )


def status(db: Session, user_id: UUID) -> dict:
    left = db.scalar(
        select(func.count())
        .select_from(MfaRecoveryCode)
        .where(MfaRecoveryCode.user_id == user_id, MfaRecoveryCode.used_at.is_(None))
    )
    return {"enrolled": is_enrolled(db, user_id), "recovery_codes_left": int(left or 0)}


def requires_mfa(db: Session, tenant: TenantContext) -> bool:
    """Does this membership administer the company (and so need two-factor)?"""
    return ADMIN_PERMISSION in effective_permissions(db, tenant)


def session_satisfies_mfa(db: Session, session: UserSession) -> bool:
    """Enrolled now, and this session passed the second factor **for this enrollment**.

    Each enrollment is a generation: a session counts only if it was verified at or after
    the current enrollment was confirmed. A session verified under an earlier enrollment
    (since disabled and re-enrolled) never satisfies the new one, even if something kept
    its old ``mfa_verified_at``. One query against the stored rows, so a stale in-memory
    session object can't decide it.
    """
    return (
        db.scalar(
            select(UserTotp.user_id)
            .join(UserSession, UserSession.user_id == UserTotp.user_id)
            .where(
                UserSession.id == session.id,
                UserTotp.confirmed_at.is_not(None),
                UserSession.mfa_verified_at.is_not(None),
                UserSession.mfa_verified_at >= UserTotp.confirmed_at,
            )
        )
        is not None
    )


# ------------------------------------------------------------------ enrolling


def begin_enrollment(db: Session, user: User, *, current_password: object) -> dict:
    """Start (or restart) setup: a new secret for the authenticator app.

    Returns the base32 secret and the ``otpauth://`` URI (for a QR code). Nothing is
    enforced until ``confirm_enrollment`` proves the app produces matching codes.
    """
    if is_enrolled(db, user.id):
        raise MfaError("Two-factor is already on. Turn it off first to move it to a new phone.")
    if not reauth.password_ok(db, user.id, current_password):
        raise PermissionDenied("Your account password is required to set up two-factor.")
    secret = totp.new_secret()
    row = _row(db, user.id, lock=True)
    if row is None:
        db.add(UserTotp(user_id=user.id, secret_ciphertext=_encrypt(user.id, secret)))
    else:
        row.secret_ciphertext, row.last_used_step = _encrypt(user.id, secret), None
        row.created_at = func.now()
    _audit(db, user.id, "auth.mfa_enrollment_started")
    db.flush()
    return {
        "secret": totp.b32_secret(secret),
        "otpauth_uri": totp.provisioning_uri(secret, account=user.email, issuer=ISSUER),
    }


def confirm_enrollment(db: Session, user: User, session: UserSession, *, code: object) -> list[str]:
    """Finish setup with a code from the app; returns the recovery codes (shown once).

    The current session counts as having passed the second factor: the user just proved
    they hold both the password (this session) and the authenticator.
    """
    row = _row(db, user.id, lock=True)
    if row is None or row.confirmed_at is not None:
        raise MfaError("Start two-factor setup first.")
    key = _reserve_code_attempt(db, user.id)
    ok = False
    try:
        ok = isinstance(code, str) and _accept_totp(db, row, code)
    finally:
        rate_limits.finish_failure(db, key, ok=ok)
    if not ok:
        raise MfaCodeRejected()
    # One wall-clock instant for both: the confirming session is verified exactly at the
    # enrollment's start (clock_timestamp, not transaction-start now(), so generations stay
    # ordered even within one transaction).
    instant = db.scalar(select(func.clock_timestamp()))
    row.confirmed_at = instant
    codes = _new_recovery_codes(db, user.id)
    session.mfa_verified_at = instant
    _audit(db, user.id, "auth.mfa_enabled", session_id=str(session.id))
    _notice(db, user.id, "mfa_enabled")
    db.flush()
    return codes


# ------------------------------------------------------------------ signing in


def verify_second_factor(
    db: Session, user: User, *, code: object = None, recovery_code: object = None
) -> str:
    """Check an authenticator code *or* a recovery code; returns which one worked.

    Raises ``MfaCodeRejected`` (counted) or ``rate_limits.RateLimited``.
    """
    if (code is None) == (recovery_code is None):
        raise MfaError("Send either an authenticator code or a recovery code.")
    row = _row(db, user.id, lock=True)
    if row is None or row.confirmed_at is None:
        raise MfaError("Two-factor isn't set up for this account.")
    key = _reserve_code_attempt(db, user.id)
    method = None
    try:
        if code is not None:
            if isinstance(code, str) and _accept_totp(db, row, code):
                method = "totp"
        elif isinstance(recovery_code, str) and len(recovery_code) <= 64:
            used = db.execute(
                update(MfaRecoveryCode)
                .where(
                    MfaRecoveryCode.user_id == user.id,
                    MfaRecoveryCode.code_hash == _recovery_hash(recovery_code),
                    MfaRecoveryCode.used_at.is_(None),
                )
                .values(used_at=func.now())
                .returning(MfaRecoveryCode.id)
            ).scalar_one_or_none()
            if used is not None:
                method = "recovery_code"
    finally:
        rate_limits.finish_failure(db, key, ok=method is not None)
    if method is None:
        _audit(db, user.id, "auth.mfa_failed")
        db.commit()  # keep the failure on record even though the request fails
        raise MfaCodeRejected()
    _audit(db, user.id, "auth.mfa_verified", method=method)
    db.flush()
    return method


# ------------------------------------------------------------------ managing


def regenerate_recovery_codes(db: Session, user: User, *, code: object) -> list[str]:
    """Replace all recovery codes (the old ones stop working). Needs a current app code."""
    row = _row(db, user.id, lock=True)
    if row is None or row.confirmed_at is None:
        raise MfaError("Two-factor isn't set up for this account.")
    key = _reserve_code_attempt(db, user.id)
    ok = False
    try:
        ok = isinstance(code, str) and _accept_totp(db, row, code)
    finally:
        rate_limits.finish_failure(db, key, ok=ok)
    if not ok:
        raise MfaCodeRejected()
    codes = _new_recovery_codes(db, user.id)
    _audit(db, user.id, "auth.mfa_recovery_codes_regenerated")
    _notice(db, user.id, "mfa_recovery_codes_regenerated")
    db.flush()
    return codes


def disable(db: Session, user: User, *, current_password: object, code: object) -> None:
    """Turn two-factor off: needs the password and a current app code.

    Company-admin access stops at once (admins must be enrolled), until they enroll again.
    """
    row = _row(db, user.id, lock=True)
    if row is None or row.confirmed_at is None:
        raise MfaError("Two-factor isn't on for this account.")
    if not reauth.password_ok(db, user.id, current_password):
        raise PermissionDenied("Your account password is required to turn off two-factor.")
    key = _reserve_code_attempt(db, user.id)
    ok = False
    try:
        ok = isinstance(code, str) and _accept_totp(db, row, code)
    finally:
        rate_limits.finish_failure(db, key, ok=ok)
    if not ok:
        raise MfaCodeRejected()
    db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user.id))
    db.delete(row)
    # No session keeps second-factor status across an enrollment: clear it everywhere.
    # (The enrollment row stays locked until commit, so a verification racing this one
    # waits for it; and ``session_satisfies_mfa`` also checks the enrollment generation.)
    cleared = db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.mfa_verified_at.is_not(None))
        .values(mfa_verified_at=None)
    ).rowcount
    _audit(db, user.id, "auth.mfa_disabled", sessions_cleared=cleared)
    _notice(db, user.id, "mfa_disabled")
    db.flush()

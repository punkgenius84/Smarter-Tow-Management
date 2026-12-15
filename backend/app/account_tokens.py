"""One-time account tokens: password-reset and email-verification links, PIN codes.

Raw values exist only in the email that carries them. The table stores a SHA-256 of each
256-bit link token, or an HMAC (server key, HKDF label ``stm/pin-reset-code/v1``) of each
short numeric code, because a plain hash of an 8-digit code could be reversed by trying
all 10^8 values (docs/EMAIL_RECOVERY_PLAN.md H2). Every use is one conditional UPDATE,
so a token can't be used twice even by parallel requests (H1).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import timedelta
from uuid import UUID

from sqlalchemy import delete, func, update
from sqlalchemy.orm import Session

from app.account_models import AccountToken, TokenPurpose

PIN_CODE_DIGITS = 8


def link_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def code_hash(code: str) -> str:
    from app.mfa import _derive  # the shared HKDF over AUTH_MFA_KEY

    normalized = "".join(ch for ch in code if ch.isdigit())
    return hmac.new(
        _derive(b"stm/pin-reset-code/v1"), normalized.encode(), hashlib.sha256
    ).hexdigest()


def new_link_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, link_hash(raw)


def new_pin_code() -> tuple[str, str]:
    code = f"{secrets.randbelow(10**PIN_CODE_DIGITS):0{PIN_CODE_DIGITS}d}"
    return code, code_hash(code)


def revoke_unused(
    db: Session, *, user_id: UUID, purpose: TokenPurpose, membership_id: UUID | None = None
) -> None:
    """Burn older unused tokens of this kind (a new request replaces them)."""
    condition = [
        AccountToken.user_id == user_id,
        AccountToken.purpose == purpose.value,
        AccountToken.used_at.is_(None),
    ]
    if membership_id is not None:
        condition.append(AccountToken.membership_id == membership_id)
    db.execute(update(AccountToken).where(*condition).values(used_at=func.now()))


def issue(
    db: Session,
    *,
    user_id: UUID,
    purpose: TokenPurpose,
    token_hash: str,
    ttl: timedelta,
    max_attempts: int = 1,
    membership_id: UUID | None = None,
    requested_ip_hash: str | None = None,
) -> AccountToken:
    revoke_unused(db, user_id=user_id, purpose=purpose, membership_id=membership_id)
    purge_expired(db)
    token = AccountToken(
        user_id=user_id,
        membership_id=membership_id,
        purpose=purpose.value,
        token_hash=token_hash,
        expires_at=func.now() + ttl,
        max_attempts=max_attempts,
        requested_ip_hash=requested_ip_hash,
    )
    db.add(token)
    db.flush()
    return token


def consume_link(db: Session, raw: str, purpose: TokenPurpose) -> UUID | None:
    """Mark a live link token used and return its user, or ``None``. Atomic (H1)."""
    if not raw or len(raw) > 200:
        return None
    return db.execute(
        update(AccountToken)
        .where(
            AccountToken.token_hash == link_hash(raw),
            AccountToken.purpose == purpose.value,
            AccountToken.used_at.is_(None),
            AccountToken.expires_at > func.now(),
        )
        .values(used_at=func.now(), attempts=AccountToken.attempts + 1)
        .returning(AccountToken.user_id)
    ).scalar_one_or_none()


def purge_expired(db: Session) -> None:
    db.execute(delete(AccountToken).where(AccountToken.expires_at < func.now() - timedelta(days=1)))

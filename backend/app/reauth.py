"""Re-entering your account password for a sensitive change (approval PIN, two-factor).

One budget per user, shared by every caller, so the checks can't be played against each
other to multiply guesses: 5 failures per 15 minutes, reserved before the Argon2 check.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from app import rate_limits
from app.auth import DUMMY_PASSWORD_HASH, HASH_SEMAPHORE, password_hash
from app.models import User

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
MAX_PASSWORD_BYTES = 1024
LOCKED_DETAIL = "Too many password attempts. Try again later."

__all__ = ["LOCKED_DETAIL", "MAX_FAILURES", "key_for", "password_ok"]


def key_for(user_id: UUID) -> str:
    return rate_limits.limit_key("password-reauth", user_id)


def password_ok(db: Session, user_id: UUID, password: object) -> bool:
    """True if ``password`` is the user's current password.

    Raises ``rate_limits.RateLimited`` when the user's budget is spent (even for the right
    password). Oversized or non-string input is refused before it reaches the counter.
    """
    if not isinstance(password, str) or len(password.encode()) > MAX_PASSWORD_BYTES:
        return False
    key = key_for(user_id)
    rate_limits.reserve_failure(
        db, key, max_failures=MAX_FAILURES, window_seconds=WINDOW_SECONDS, detail=LOCKED_DETAIL
    )
    ok = False
    try:
        user = db.get(User, user_id)
        stored = user.password_hash if user is not None and user.is_active else None
        if not HASH_SEMAPHORE.acquire(timeout=5):
            raise rate_limits.RateLimited(5, "Authentication capacity is busy. Try again.")
        try:
            ok = password_hash.verify(password, stored or DUMMY_PASSWORD_HASH) and bool(stored)
        finally:
            HASH_SEMAPHORE.release()
    finally:
        rate_limits.finish_failure(db, key, ok=ok)
    return ok

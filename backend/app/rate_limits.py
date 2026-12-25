"""Shared PostgreSQL rate limits for sensitive operations (the ``auth_rate_limits`` table).

Counters are keyed by an HMAC of the key material (``auth._rate_limit_key``), so the table
never holds emails, IPs or user ids in the clear. Every update runs on **its own committed
connection**: a request that fails or rolls back still leaves its attempt counted, so an
attacker can't escape a limit by making requests error out.

Those connections come from a **separate, small pool** (``limiter_engine``), not the pool
that request sessions use. A request already holds one request-pool connection when it
counts itself; if the limiter drew from the same pool, a burst of parallel requests could
take every connection and then all wait for one more, stalling the whole app.

Two shapes:

- ``hit``: count every request in a fixed window (request budgets). A rejected request is
  not counted, so a client that backs off recovers when the window ends.
- ``reserve_failure`` / ``finish_failure``: credential checks. One attempt is reserved
  *before* the expensive hash, so a parallel burst can't all slip through; a success clears
  the failure count, a failure adds to it.

Login has its own richer throttle in ``app.auth`` (account/IP pairs, progressive delay).
"""

from __future__ import annotations

import os
import threading
import weakref
from datetime import timedelta

from sqlalchemy import case, create_engine, func, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.auth import _rate_limit_key
from app.models import AuthRateLimit

__all__ = ["RateLimited", "finish_failure", "hit", "limit_key", "reserve_failure"]


class RateLimited(Exception):  # noqa: N818 - reads as "the request was rate limited"
    """Too many requests or failed attempts; maps to HTTP 429 with ``Retry-After``."""

    def __init__(
        self, retry_after: int, detail: str = "Too many requests. Try again later."
    ) -> None:
        super().__init__(detail)
        self.retry_after = max(1, int(retry_after))
        self.detail = detail


def limit_key(*parts: object) -> str:
    """The stored key for a limit: an HMAC, never the raw material."""
    return _rate_limit_key(":".join(str(p) for p in parts))


# Limiter connections are held for one short statement or two, so a few go a long way.
LIMITER_POOL_SIZE = 4
LIMITER_MAX_OVERFLOW = 4
LIMITER_POOL_TIMEOUT = 10

_limiter_engines: weakref.WeakKeyDictionary[Engine, Engine] = weakref.WeakKeyDictionary()
_limiter_lock = threading.Lock()


def limiter_engine(base: Engine) -> Engine:
    """The limiter's own engine for ``base``'s database: same URL, a separate pool.
    Built once per base engine, reused, and disposed when ``base`` goes away."""
    with _limiter_lock:
        dedicated = _limiter_engines.get(base)
        if dedicated is None:
            dedicated = create_engine(
                base.url,
                pool_size=LIMITER_POOL_SIZE,
                max_overflow=LIMITER_MAX_OVERFLOW,
                pool_timeout=LIMITER_POOL_TIMEOUT,
                pool_pre_ping=True,
                connect_args={"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "5"))},
            )
            _limiter_engines[base] = dedicated
            weakref.finalize(base, dedicated.dispose)
        return dedicated


def _engine(db: Session) -> Engine:
    bind = db.get_bind()
    return limiter_engine(getattr(bind, "engine", bind))


def _seconds_left(window_started, window_seconds: int, now) -> int:
    return int((window_started + timedelta(seconds=window_seconds) - now).total_seconds() + 0.999)


def _upsert(key: str, window_seconds: int, *, attempts_inc: int, pending_inc: int):
    expired = AuthRateLimit.window_started_at < func.now() - text(
        f"make_interval(secs => {int(window_seconds)})"
    )
    return (
        pg_insert(AuthRateLimit)
        .values(
            key_hash=key,
            window_started_at=func.now(),
            last_attempt_at=func.now(),
            attempts=attempts_inc,
            pending_attempts=pending_inc,
        )
        .on_conflict_do_update(
            index_elements=[AuthRateLimit.key_hash],
            set_={
                "window_started_at": case(
                    (expired, func.now()), else_=AuthRateLimit.window_started_at
                ),
                "attempts": case(
                    (expired, attempts_inc), else_=AuthRateLimit.attempts + attempts_inc
                ),
                "pending_attempts": case(
                    (expired, pending_inc), else_=AuthRateLimit.pending_attempts + pending_inc
                ),
                "last_attempt_at": func.now(),
            },
        )
        .returning(
            AuthRateLimit.attempts,
            AuthRateLimit.pending_attempts,
            AuthRateLimit.window_started_at,
            func.now(),
        )
    )


def hit(
    db: Session, key: str, *, limit: int, window_seconds: int, detail: str | None = None
) -> None:
    """Count one request against ``key``; raise ``RateLimited`` once over ``limit``."""
    with _engine(db).begin() as conn:
        attempts, _, started, now = conn.execute(
            _upsert(key, window_seconds, attempts_inc=1, pending_inc=0)
        ).one()
        if attempts <= limit:
            return
        conn.execute(
            update(AuthRateLimit)
            .where(AuthRateLimit.key_hash == key)
            .values(attempts=AuthRateLimit.attempts - 1)  # rejected requests don't count
        )
    raise RateLimited(_seconds_left(started, window_seconds, now), detail or RateLimited(1).detail)


def reserve_failure(
    db: Session, key: str, *, max_failures: int, window_seconds: int, detail: str | None = None
) -> None:
    """Reserve one credential attempt before hashing; raise ``RateLimited`` if locked out.

    Failures already recorded plus attempts still in flight (including this one) must not
    exceed ``max_failures``. Always pair a successful reservation with ``finish_failure``.
    """
    with _engine(db).begin() as conn:
        attempts, pending, started, now = conn.execute(
            _upsert(key, window_seconds, attempts_inc=0, pending_inc=1)
        ).one()
        if attempts + pending <= max_failures:
            return
        conn.execute(
            update(AuthRateLimit)
            .where(AuthRateLimit.key_hash == key)
            .values(pending_attempts=func.greatest(AuthRateLimit.pending_attempts - 1, 0))
        )
    raise RateLimited(_seconds_left(started, window_seconds, now), detail or RateLimited(1).detail)


def finish_failure(db: Session, key: str, *, ok: bool) -> None:
    """Settle a reservation: success clears the failure count, failure adds one."""
    with _engine(db).begin() as conn:
        conn.execute(
            update(AuthRateLimit)
            .where(AuthRateLimit.key_hash == key)
            .values(
                pending_attempts=func.greatest(AuthRateLimit.pending_attempts - 1, 0),
                attempts=0 if ok else AuthRateLimit.attempts + 1,
            )
        )

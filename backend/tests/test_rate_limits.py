# ruff: noqa: F811 - pytest fixtures imported from test_api are redefined as parameters
"""Shared rate limits for sensitive operations (``app.rate_limits``), through the services
and over HTTP. Limiter rows are committed on their own connection (that's the point: a
failing request can't roll its attempt back), so these tests reset windows directly."""

from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.orm import Session

from app import rate_limits
from app.api import deps
from app.authz import PermissionDenied
from app.models import AuthRateLimit
from app.price_approval import PASSWORD_MAX_FAILURES, set_approval_pin
from tests.test_api import ORIGIN, PASSWORD, http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import catalog  # noqa: F401 - fixture


def _engine(db: Session):
    return db.get_bind().engine


def _row(db: Session, key: str):
    with _engine(db).connect() as conn:
        return conn.execute(
            select(AuthRateLimit.attempts, AuthRateLimit.pending_attempts).where(
                AuthRateLimit.key_hash == key
            )
        ).one_or_none()


def _expire(db: Session, key: str) -> None:
    with _engine(db).begin() as conn:
        conn.execute(
            update(AuthRateLimit)
            .where(AuthRateLimit.key_hash == key)
            .values(window_started_at=text("now() - interval '1 day'"))
        )


def _fresh_key() -> str:
    return rate_limits.limit_key("test", uuid.uuid4())


# ------------------------------------------------------------------ the limiter itself


def test_hit_allows_the_budget_then_429s_without_counting_rejections(db) -> None:
    key = _fresh_key()
    for _ in range(3):
        rate_limits.hit(db, key, limit=3, window_seconds=60)
    for _ in range(2):
        with pytest.raises(rate_limits.RateLimited) as exc:
            rate_limits.hit(db, key, limit=3, window_seconds=60)
        assert 1 <= exc.value.retry_after <= 60
    assert _row(db, key).attempts == 3  # the rejected requests weren't counted
    _expire(db, key)
    rate_limits.hit(db, key, limit=3, window_seconds=60)  # a new window starts over
    assert _row(db, key).attempts == 1


def test_hit_survives_the_requests_own_rollback(db) -> None:
    key = _fresh_key()
    rate_limits.hit(db, key, limit=5, window_seconds=60)
    db.rollback()
    assert _row(db, key).attempts == 1


def test_failure_reservations_lock_out_and_success_clears(db) -> None:
    key = _fresh_key()
    for _ in range(4):
        rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)
        rate_limits.finish_failure(db, key, ok=False)
    rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)
    rate_limits.finish_failure(db, key, ok=True)  # a success wipes the failures
    assert _row(db, key) == (0, 0)
    for _ in range(5):
        rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)
        rate_limits.finish_failure(db, key, ok=False)
    with pytest.raises(rate_limits.RateLimited) as exc:
        rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)
    assert 1 <= exc.value.retry_after <= 900
    assert _row(db, key) == (5, 0)  # the refused attempt left nothing pending


def test_in_flight_reservations_count_so_a_burst_cant_slip_through(db) -> None:
    key = _fresh_key()
    for _ in range(5):  # five parallel attempts, none finished yet
        rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)
    with pytest.raises(rate_limits.RateLimited):
        rate_limits.reserve_failure(db, key, max_failures=5, window_seconds=900)


# ------------------------------------------------------------------ password re-auth (PIN setup)


def test_password_reauth_is_budgeted(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)  # gives the owner a real password
    for _ in range(PASSWORD_MAX_FAILURES):
        with pytest.raises(PermissionDenied):
            set_approval_pin(db, shop.owner, pin="482916", current_password="wrong guess")
    # Locked out: even the right password is refused until the window ends.
    with pytest.raises(rate_limits.RateLimited):
        set_approval_pin(db, shop.owner, pin="482916", current_password=PASSWORD)
    _expire(db, rate_limits.limit_key("password-reauth", shop.owner.user_id))
    set_approval_pin(db, shop.owner, pin="482916", current_password=PASSWORD)
    assert owner  # the HTTP sign-in itself was unaffected


def test_password_reauth_lockout_over_http(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    for _ in range(PASSWORD_MAX_FAILURES):
        response = owner.put("/me/approval-pin", {"pin": "482916", "current_password": "nope"})
        assert response.status_code == 403
    locked = owner.put("/me/approval-pin", {"pin": "482916", "current_password": PASSWORD})
    assert locked.status_code == 429
    assert int(locked.headers["Retry-After"]) >= 1
    assert locked.json() == {"detail": "Too many password attempts. Try again later."}
    assert PASSWORD not in locked.text


def test_password_reauth_success_resets_the_count(http, db, shop) -> None:
    sign_in(db, shop.owner)
    for _ in range(PASSWORD_MAX_FAILURES - 1):
        with pytest.raises(PermissionDenied):
            set_approval_pin(db, shop.owner, pin="482916", current_password="wrong guess")
    set_approval_pin(db, shop.owner, pin="482916", current_password=PASSWORD)
    for _ in range(PASSWORD_MAX_FAILURES - 1):  # a fresh budget, not one try left
        with pytest.raises(PermissionDenied):
            set_approval_pin(db, shop.owner, pin="482916", current_password="wrong guess")
    set_approval_pin(db, shop.owner, pin="572913", current_password=PASSWORD)


def test_oversized_password_is_refused_before_hashing(http, db, shop) -> None:
    sign_in(db, shop.owner)
    with pytest.raises(PermissionDenied):
        set_approval_pin(db, shop.owner, pin="482916", current_password="x" * 1025)
    assert _row(db, rate_limits.limit_key("password-reauth", shop.owner.user_id)) is None


# ------------------------------------------------------------------ per-user API budgets


def test_api_read_budget_429s_with_retry_after(http, db, shop, monkeypatch) -> None:
    monkeypatch.setattr(deps, "API_READS_PER_WINDOW", 3)
    disp = sign_in(db, shop.disp)
    for _ in range(3):
        assert disp.get("/jobs").status_code == 200
    response = disp.get("/jobs")
    assert response.status_code == 429
    assert 1 <= int(response.headers["Retry-After"]) <= deps.API_WINDOW_SECONDS
    assert response.json() == {"detail": "Too many requests. Slow down and try again shortly."}
    # Writes have their own budget, and other users have theirs.
    created = disp.post(
        "/jobs", {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
    )
    assert created.status_code == 201
    assert sign_in(db, shop.owner).get("/jobs").status_code == 200


def test_api_write_budget(http, db, shop, monkeypatch) -> None:
    monkeypatch.setattr(deps, "API_WRITES_PER_WINDOW", 2)
    disp = sign_in(db, shop.disp)
    body = {"source": "phone", "service_type": "lockout", "pickup_address": "1 Main"}
    assert disp.post("/jobs", body).status_code == 201
    assert disp.post("/jobs", body).status_code == 201
    assert disp.post("/jobs", body).status_code == 429
    assert disp.get("/jobs").status_code == 200  # reads still work


def test_failed_requests_still_spend_budget(http, db, shop, monkeypatch) -> None:
    monkeypatch.setattr(deps, "API_READS_PER_WINDOW", 2)
    disp = sign_in(db, shop.disp)
    missing = f"/jobs/{uuid.uuid4()}"
    assert disp.get(missing).status_code == 404
    assert disp.get(missing).status_code == 404
    assert disp.get(missing).status_code == 429  # probing for IDs isn't free


def test_budget_applies_before_tenant_checks(http, db, shop, monkeypatch) -> None:
    monkeypatch.setattr(deps, "API_READS_PER_WINDOW", 1)
    disp = sign_in(db, shop.disp)
    stranger = disp.other_company(uuid.uuid4())
    assert stranger.get("/jobs").status_code == 403
    assert stranger.get("/jobs").status_code == 429  # can't enumerate companies for free


def test_no_session_is_401_not_429(http, db, shop) -> None:
    from fastapi.testclient import TestClient

    from app.main import app

    anonymous = TestClient(app, base_url=ORIGIN)
    for _ in range(3):
        assert anonymous.get(f"/api/v1/companies/{shop.company.id}/jobs").status_code == 401


# ------------------------------------------------------------------ hardening (handoff on #23)


def _parallel(db: Session, n: int, fn) -> list:
    """Run ``fn(session)`` ``n`` times truly at once. Each worker gets its **own** Session on
    the test's Engine (Sessions aren't thread-safe), then waits on a barrier so the database
    operations race."""
    import threading

    engine = _engine(db)
    barrier = threading.Barrier(n)
    results: list = [None] * n

    def run(i: int) -> None:
        with Session(bind=engine) as own:
            barrier.wait()
            try:
                fn(own)
                results[i] = "ok"
            except rate_limits.RateLimited:
                results[i] = "limited"

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    return results


def test_parallel_burst_cannot_exceed_a_request_budget(db) -> None:
    key = _fresh_key()
    results = _parallel(db, 20, lambda own: rate_limits.hit(own, key, limit=5, window_seconds=60))
    assert results.count("ok") == 5 and results.count("limited") == 15
    assert _row(db, key).attempts == 5


def test_parallel_burst_cannot_exceed_a_failure_budget(db) -> None:
    """Twenty simultaneous credential attempts: exactly five get to check a credential."""
    key = _fresh_key()
    results = _parallel(
        db,
        20,
        lambda own: rate_limits.reserve_failure(own, key, max_failures=5, window_seconds=900),
    )
    assert results.count("ok") == 5 and results.count("limited") == 15
    assert _row(db, key) == (0, 5)  # five in flight, none of the refused left anything behind


def test_one_users_lockout_never_touches_another(http, db, shop) -> None:
    sign_in(db, shop.owner)
    sign_in(db, shop.billing)  # gives billing a real password too
    for _ in range(PASSWORD_MAX_FAILURES):
        with pytest.raises(PermissionDenied):
            set_approval_pin(db, shop.owner, pin="482916", current_password="wrong guess")
    with pytest.raises(rate_limits.RateLimited):
        set_approval_pin(db, shop.owner, pin="482916", current_password=PASSWORD)
    from app.reauth import password_ok

    assert password_ok(db, shop.billing.user_id, PASSWORD) is True  # their own fresh budget


def test_spoofed_forwarded_headers_dont_change_the_client_address(http, db) -> None:
    """The app never reads X-Forwarded-For / Forwarded / X-Real-IP itself. A peer rotating
    them can't spread guesses across fake addresses: every attempt here uses a different
    email (so only the per-IP budget, 30 per 15 minutes, can trigger) and a different
    forged address, yet the 31st is refused as coming from one client."""
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, base_url=ORIGIN, client=(f"10.9.{uuid.uuid4().int % 250}.7", 5000))
    statuses = []
    for i in range(31):
        preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        response = client.post(
            "/api/v1/auth/login",
            headers={
                "Origin": ORIGIN,
                "X-Pre-Auth-CSRF": preauth,
                "X-Forwarded-For": f"203.0.113.{i}",
                "Forwarded": f"for=198.51.100.{i}",
                "X-Real-IP": f"192.0.2.{i}",
            },
            json={"email": f"spray{i}-{uuid.uuid4().hex[:6]}@example.test", "password": "x"},
        )
        statuses.append(response.status_code)
    assert statuses[:30] == [401] * 30
    assert statuses[30] == 429


def test_every_limiter_window_is_shorter_than_the_shared_cleanup_horizon() -> None:
    """Stale rows are purged after a day (``auth._reserve_login_attempt``), so no live
    window may be longer than that, or the purge could reset an active lockout."""
    from app import mfa, price_approval, reauth

    windows = [
        deps.API_WINDOW_SECONDS,
        reauth.WINDOW_SECONDS,
        price_approval.WINDOW_SECONDS,
        mfa.CODE_WINDOW_SECONDS,
        15 * 60,  # login
    ]
    assert max(windows) < 24 * 60 * 60


def test_stale_limiter_rows_are_purged(http, db, shop) -> None:
    key = _fresh_key()
    rate_limits.hit(db, key, limit=5, window_seconds=60)
    with _engine(db).begin() as conn:
        conn.execute(
            update(AuthRateLimit)
            .where(AuthRateLimit.key_hash == key)
            .values(window_started_at=text("now() - interval '2 days'"))
        )
    # Any login attempt runs the shared purge, in its own committed transaction.
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, base_url=ORIGIN)
    preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": preauth},
        json={"email": "nobody@example.test", "password": "x"},
    )
    # The purge ran inside the test's own (outer, rolled-back) transaction: look there.
    assert db.scalar(select(AuthRateLimit.key_hash).where(AuthRateLimit.key_hash == key)) is None


# ------------------------------------------------------------------ the limiter's own pool


def test_the_limiter_uses_its_own_pool_not_the_request_pool(db) -> None:
    base = _engine(db)
    dedicated = rate_limits.limiter_engine(base)
    assert dedicated is not base
    assert dedicated.pool is not base.pool
    assert rate_limits.limiter_engine(base) is dedicated  # built once, then reused
    assert dedicated.url == base.url


def test_a_full_request_pool_does_not_block_the_limiter() -> None:
    """Every request-pool connection is checked out (as in a burst of parallel requests,
    each holding its own); the limiter still answers at once from its own pool."""
    small = create_engine(os.environ["DATABASE_URL"], pool_size=2, max_overflow=0, pool_timeout=1)
    sessions = [Session(bind=small) for _ in range(2)]
    try:
        for s in sessions:
            s.execute(text("select 1"))  # each session now holds a pool connection
        key = _fresh_key()
        rate_limits.hit(sessions[0], key, limit=5, window_seconds=60)
        rate_limits.hit(sessions[1], key, limit=5, window_seconds=60)
        with rate_limits.limiter_engine(small).connect() as conn:
            attempts = conn.execute(
                select(AuthRateLimit.attempts).where(AuthRateLimit.key_hash == key)
            ).scalar_one()
        assert attempts == 2
    finally:
        for s in sessions:
            s.close()
        small.dispose()

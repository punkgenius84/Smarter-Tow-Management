# ruff: noqa: F811 - pytest fixtures imported from test_api are redefined as parameters
"""Shared rate limits for sensitive operations (``app.rate_limits``), through the services
and over HTTP. Limiter rows are committed on their own connection (that's the point: a
failing request can't roll its attempt back), so these tests reset windows directly."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text, update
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

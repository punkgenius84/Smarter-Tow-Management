# ruff: noqa: F811 - pytest fixtures imported from test_api are redefined as parameters
"""Company-admin two-factor authentication (authenticator-app TOTP), ADR-0006 §9."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app import totp
from app.main import app
from app.mfa import _decrypt, _encrypt
from app.models import AuditEvent, MfaRecoveryCode, User, UserSession, UserTotp
from tests.test_api import _HASH, ORIGIN, PASSWORD, Api, http, shop, sign_in  # noqa: F401
from tests.test_assignments import catalog  # noqa: F401 - fixture

RFC_SECRET = b"12345678901234567890"


# ------------------------------------------------------------------ RFC 4226 / 6238


def test_hotp_matches_rfc_4226_vectors() -> None:
    expected = [
        "755224",
        "287082",
        "359152",
        "969429",
        "338314",
        "254676",
        "287922",
        "162583",
        "399871",
        "520489",
    ]
    assert [totp.hotp(RFC_SECRET, i) for i in range(10)] == expected


@pytest.mark.parametrize(
    ("unix_time", "code"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_matches_rfc_6238_sha1_vectors(unix_time: int, code: str) -> None:
    assert totp.hotp(RFC_SECRET, totp.current_step(unix_time), digits=8) == code


def test_drift_window_and_replay() -> None:
    now = 1_700_000_000.0
    step = totp.current_step(now)
    for offset in (-1, 0, 1):
        assert totp.matching_step(RFC_SECRET, totp.hotp(RFC_SECRET, step + offset), now=now) == (
            step + offset
        )
    for offset in (-2, 2):
        assert totp.matching_step(RFC_SECRET, totp.hotp(RFC_SECRET, step + offset), now=now) is None
    code = totp.hotp(RFC_SECRET, step)
    assert totp.matching_step(RFC_SECRET, code, now=now, after_step=step) is None  # replay
    assert totp.matching_step(RFC_SECRET, code, now=now, after_step=step - 1) == step
    for junk in ("12345", "1234567", "abcdef", "", None):
        assert totp.matching_step(RFC_SECRET, junk, now=now) is None


def test_secret_encoding_and_uri() -> None:
    secret = totp.new_secret()
    assert len(secret) == 20 and totp.secret_from_b32(totp.b32_secret(secret)) == secret
    uri = totp.provisioning_uri(secret, account="owner@a.test", issuer="Smarter Tow Management")
    assert uri.startswith("otpauth://totp/Smarter%20Tow%20Management:owner@a.test?")
    assert f"secret={totp.b32_secret(secret)}" in uri and "period=30" in uri


# ------------------------------------------------------------------ helpers


def password_login(db: Session, actor) -> tuple[TestClient, dict]:
    user = db.get(User, actor.user_id)
    user.password_hash = _HASH
    db.flush()
    client = TestClient(app, base_url=ORIGIN)
    preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": preauth},
        json={"email": user.email, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return client, response.json()


def post(client: TestClient, path: str, csrf: str, body: dict):
    return client.post(path, headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}, json=body)


def enroll_over_http(client: TestClient, csrf: str) -> tuple[bytes, list[str]]:
    setup = post(client, "/api/v1/auth/mfa/totp/setup", csrf, {"current_password": PASSWORD})
    assert setup.status_code == 200, setup.text
    secret = totp.secret_from_b32(setup.json()["secret"])
    code = totp.hotp(secret, totp.current_step())
    confirm = post(client, "/api/v1/auth/mfa/totp/confirm", csrf, {"code": code})
    assert confirm.status_code == 200, confirm.text
    return secret, confirm.json()["recovery_codes"]


def secret_of(db: Session, user_id) -> bytes:
    row = db.get(UserTotp, user_id)
    db.refresh(row)
    return _decrypt(user_id, row.secret_ciphertext)


def allow_reuse_of_step(db: Session, user_id) -> None:
    db.execute(update(UserTotp).where(UserTotp.user_id == user_id).values(last_used_step=None))
    db.commit()  # survives a later failed request's rollback (the test's outer txn still ends)


def base(shop) -> str:
    return f"/api/v1/companies/{shop.company.id}"


# ------------------------------------------------------------------ enforcement


def test_admins_must_enroll_and_others_are_unaffected(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    assert login["mfa_required"] is False
    for response in (
        client.get(base(shop) + "/jobs"),
        post(
            client,
            base(shop) + "/trucks",
            login["csrf_token"],
            {"unit_number": "T9", "truck_class": "light", "body_type": "rollback"},
        ),
    ):
        assert response.status_code == 403
        assert response.json()["code"] == "mfa_enrollment_required"
    disp = sign_in(db, shop.disp)  # not an admin: no second factor needed
    assert disp.get("/jobs").status_code == 200


def test_enrollment_over_http_turns_admin_access_on(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    csrf = login["csrf_token"]
    wrong_pw = post(client, "/api/v1/auth/mfa/totp/setup", csrf, {"current_password": "nope"})
    assert wrong_pw.status_code == 403
    setup = post(client, "/api/v1/auth/mfa/totp/setup", csrf, {"current_password": PASSWORD})
    assert setup.status_code == 200
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
    assert client.get(base(shop) + "/jobs").status_code == 403  # not on until confirmed
    secret = totp.secret_from_b32(setup.json()["secret"])
    bad = post(client, "/api/v1/auth/mfa/totp/confirm", csrf, {"code": "000000"})
    assert bad.status_code == 403
    good = post(
        client,
        "/api/v1/auth/mfa/totp/confirm",
        csrf,
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert good.status_code == 200
    codes = good.json()["recovery_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10
    # This session proved both factors, so it can manage the company straight away.
    assert client.get(base(shop) + "/jobs").status_code == 200
    status = client.get("/api/v1/auth/mfa").json()
    assert status == {"enrolled": True, "recovery_codes_left": 10, "session_verified": True}
    again = post(client, "/api/v1/auth/mfa/totp/setup", csrf, {"current_password": PASSWORD})
    assert again.status_code == 422  # turn it off first


def test_sessions_from_before_enrollment_must_sign_in_again(http, db, shop) -> None:
    other_browser, other_login = password_login(db, shop.owner)
    client, login = password_login(db, shop.owner)
    enroll_over_http(client, login["csrf_token"])
    response = other_browser.get(base(shop) + "/jobs")
    assert response.status_code == 403
    assert response.json()["code"] == "mfa_verification_required"


# ------------------------------------------------------------------ signing in


def test_enrolled_login_is_two_steps_with_a_fresh_session(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)

    client2, login2 = password_login(db, shop.owner)
    assert login2["mfa_required"] is True
    pending_cookie = client2.cookies.get("__Host-stm_session")
    # The pending session is accepted nowhere but /verify.
    me = client2.get("/api/v1/auth/me")
    assert me.status_code == 401 and me.json()["detail"] == "Two-factor verification required."
    assert client2.get(base(shop) + "/jobs").status_code == 401
    # CSRF still applies to the verify step.
    no_csrf = client2.post(
        "/api/v1/auth/mfa/verify",
        headers={"Origin": ORIGIN},
        json={"code": totp.hotp(secret, totp.current_step())},
    )
    assert no_csrf.status_code == 403
    wrong = post(client2, "/api/v1/auth/mfa/verify", login2["csrf_token"], {"code": "000000"})
    assert wrong.status_code == 403
    ok = post(
        client2,
        "/api/v1/auth/mfa/verify",
        login2["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert ok.status_code == 200 and ok.json()["method"] == "totp"
    assert client2.cookies.get("__Host-stm_session") != pending_cookie  # rotated
    api = Api(client2, ok.json()["csrf_token"], shop.company.id)
    assert api.get("/jobs").status_code == 200
    # The pending session is spent.
    stale = TestClient(app, base_url=ORIGIN, cookies={"__Host-stm_session": pending_cookie})
    reuse = post(
        stale,
        "/api/v1/auth/mfa/verify",
        login2["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step() + 1)},
    )
    assert reuse.status_code == 401


def test_a_code_works_only_once(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    code = totp.hotp(secret, totp.current_step())
    first_client, first = password_login(db, shop.owner)
    assert (
        post(
            first_client, "/api/v1/auth/mfa/verify", first["csrf_token"], {"code": code}
        ).status_code
        == 200
    )
    second_client, second = password_login(db, shop.owner)
    replay = post(second_client, "/api/v1/auth/mfa/verify", second["csrf_token"], {"code": code})
    assert replay.status_code == 403  # an intercepted code can't be replayed


def test_recovery_codes_are_single_use(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    _, codes = enroll_over_http(client, login["csrf_token"])
    c2, l2 = password_login(db, shop.owner)
    typed = codes[0].upper().replace("-", " ")  # forgiving about case and separators
    ok = post(c2, "/api/v1/auth/mfa/verify", l2["csrf_token"], {"recovery_code": typed})
    assert ok.status_code == 200
    assert ok.json()["method"] == "recovery_code" and ok.json()["recovery_codes_left"] == 9
    c3, l3 = password_login(db, shop.owner)
    again = post(c3, "/api/v1/auth/mfa/verify", l3["csrf_token"], {"recovery_code": codes[0]})
    assert again.status_code == 403
    both = post(
        c3,
        "/api/v1/auth/mfa/verify",
        l3["csrf_token"],
        {"recovery_code": codes[1], "code": "123456"},
    )
    assert both.status_code == 422


def test_code_guessing_is_budgeted(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    c2, l2 = password_login(db, shop.owner)
    for _ in range(5):
        assert (
            post(c2, "/api/v1/auth/mfa/verify", l2["csrf_token"], {"code": "000000"}).status_code
            == 403
        )
    locked = post(
        c2,
        "/api/v1/auth/mfa/verify",
        l2["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) >= 1


def test_pending_step_expires(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    c2, l2 = password_login(db, shop.owner)
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == shop.owner.user_id, UserSession.mfa_pending.is_(True))
        .values(
            absolute_expires_at=text("now() - interval '1 second'"),
            idle_expires_at=text("now() - interval '1 second'"),
        )
    )
    db.flush()
    late = post(
        c2,
        "/api/v1/auth/mfa/verify",
        l2["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert late.status_code == 401


def test_pending_sessions_are_short_lived(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    enroll_over_http(client, login["csrf_token"])
    password_login(db, shop.owner)
    lifetime = db.execute(
        select(UserSession.absolute_expires_at - UserSession.created_at).where(
            UserSession.user_id == shop.owner.user_id, UserSession.mfa_pending.is_(True)
        )
    ).scalar_one()
    assert lifetime.total_seconds() <= 5 * 60 + 5


# ------------------------------------------------------------------ managing


def test_regenerating_recovery_codes_retires_the_old_ones(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, old = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    fresh = post(
        client,
        "/api/v1/auth/mfa/recovery-codes",
        login["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert fresh.status_code == 200
    new = fresh.json()["recovery_codes"]
    assert set(new).isdisjoint(old)
    c2, l2 = password_login(db, shop.owner)
    assert (
        post(c2, "/api/v1/auth/mfa/verify", l2["csrf_token"], {"recovery_code": old[0]}).status_code
        == 403
    )
    assert (
        post(c2, "/api/v1/auth/mfa/verify", l2["csrf_token"], {"recovery_code": new[0]}).status_code
        == 200
    )


def test_turning_it_off_needs_password_and_code_and_ends_admin_access(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    csrf = login["csrf_token"]
    secret, _ = enroll_over_http(client, csrf)
    allow_reuse_of_step(db, shop.owner.user_id)
    code = totp.hotp(secret, totp.current_step())
    assert (
        post(
            client,
            "/api/v1/auth/mfa/totp/disable",
            csrf,
            {"current_password": "nope", "code": code},
        ).status_code
        == 403
    )
    assert (
        post(
            client,
            "/api/v1/auth/mfa/totp/disable",
            csrf,
            {"current_password": PASSWORD, "code": "000000"},
        ).status_code
        == 403
    )
    off = post(
        client, "/api/v1/auth/mfa/totp/disable", csrf, {"current_password": PASSWORD, "code": code}
    )
    assert off.status_code == 204
    response = client.get(base(shop) + "/jobs")
    assert response.status_code == 403 and response.json()["code"] == "mfa_enrollment_required"
    _, login_again = password_login(db, shop.owner)
    assert login_again["mfa_required"] is False
    assert (
        db.scalar(select(MfaRecoveryCode).where(MfaRecoveryCode.user_id == shop.owner.user_id))
        is None
    )


def test_old_verified_sessions_dont_survive_disable_and_reenroll(http, db, shop) -> None:
    """Review finding on #30: a session verified under one enrollment must not satisfy the
    next one."""
    a_client, a_login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(a_client, a_login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    # A second, independently verified session (another browser).
    b_client, b_login = password_login(db, shop.owner)
    verified = post(
        b_client,
        "/api/v1/auth/mfa/verify",
        b_login["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    assert verified.status_code == 200
    b = Api(b_client, verified.json()["csrf_token"], shop.company.id)
    assert b.get("/jobs").status_code == 200
    # Disable from session A, then enroll again from A.
    allow_reuse_of_step(db, shop.owner.user_id)
    off = post(
        a_client,
        "/api/v1/auth/mfa/totp/disable",
        a_login["csrf_token"],
        {"current_password": PASSWORD, "code": totp.hotp(secret, totp.current_step())},
    )
    assert off.status_code == 204
    assert b.get("/jobs").json()["code"] == "mfa_enrollment_required"
    enroll_over_http(a_client, a_login["csrf_token"])
    assert a_client.get(base(shop) + "/jobs").status_code == 200  # A confirmed the new one
    blocked = b.get("/jobs")
    assert blocked.status_code == 403
    assert blocked.json()["code"] == "mfa_verification_required"  # B must sign in again


def test_verification_counts_only_for_the_current_enrollment(http, db, shop) -> None:
    """Even if a session kept an old ``mfa_verified_at``, it predates the current
    enrollment, so it doesn't count (the generation check, independent of disable)."""
    client, login = password_login(db, shop.owner)
    enroll_over_http(client, login["csrf_token"])
    assert client.get(base(shop) + "/jobs").status_code == 200
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == shop.owner.user_id, UserSession.mfa_verified_at.is_not(None))
        .values(mfa_verified_at=text("mfa_verified_at - interval '1 second'"))
    )
    db.commit()
    blocked = client.get(base(shop) + "/jobs")
    assert blocked.status_code == 403 and blocked.json()["code"] == "mfa_verification_required"


def test_disable_clears_verification_on_every_session(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    other, other_login = password_login(db, shop.owner)
    post(
        other,
        "/api/v1/auth/mfa/verify",
        other_login["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    allow_reuse_of_step(db, shop.owner.user_id)
    post(
        client,
        "/api/v1/auth/mfa/totp/disable",
        login["csrf_token"],
        {"current_password": PASSWORD, "code": totp.hotp(secret, totp.current_step())},
    )
    still = db.scalar(
        select(UserSession.id).where(
            UserSession.user_id == shop.owner.user_id, UserSession.mfa_verified_at.is_not(None)
        )
    )
    assert still is None


# ------------------------------------------------------------------ storage and audit


def test_secrets_are_encrypted_and_bound_to_the_user(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, codes = enroll_over_http(client, login["csrf_token"])
    row = db.get(UserTotp, shop.owner.user_id)
    db.refresh(row)
    assert secret not in row.secret_ciphertext
    assert totp.b32_secret(secret).encode() not in row.secret_ciphertext
    assert secret_of(db, shop.owner.user_id) == secret
    with pytest.raises(Exception):  # noqa: B017 - any decryption failure
        _decrypt(shop.disp.user_id, row.secret_ciphertext)  # moved to another user: fails
    assert _encrypt(shop.owner.user_id, secret) != _encrypt(shop.owner.user_id, secret)
    stored = set(
        db.scalars(
            select(MfaRecoveryCode.code_hash).where(MfaRecoveryCode.user_id == shop.owner.user_id)
        )
    )
    assert len(stored) == 10 and not stored & set(codes)
    assert all(len(h) == 64 for h in stored)


def test_two_factor_events_are_audited(http, db, shop) -> None:
    client, login = password_login(db, shop.owner)
    secret, _ = enroll_over_http(client, login["csrf_token"])
    allow_reuse_of_step(db, shop.owner.user_id)
    c2, l2 = password_login(db, shop.owner)
    post(c2, "/api/v1/auth/mfa/verify", l2["csrf_token"], {"code": "000000"})
    post(
        c2,
        "/api/v1/auth/mfa/verify",
        l2["csrf_token"],
        {"code": totp.hotp(secret, totp.current_step())},
    )
    actions = list(
        db.scalars(
            select(AuditEvent.action)
            .where(AuditEvent.actor_user_id == shop.owner.user_id)
            .order_by(AuditEvent.created_at, AuditEvent.id)
        )
    )
    for expected in (
        "auth.mfa_enrollment_started",
        "auth.mfa_enabled",
        "auth.mfa_failed",
        "auth.mfa_verified",
        "auth.login_pending_mfa",
        "auth.login",
    ):
        assert expected in actions, expected
    assert not any(secret.hex() in str(a) for a in actions)


# ------------------------------------------------------------------ production configuration


def _import_auth_in_production(**overrides: str) -> int:
    import os
    import subprocess
    import sys

    env = {
        **os.environ,
        "APP_ENV": "production",
        "COOKIE_SECURE": "true",
        "TRUSTED_ORIGINS": "https://app.example",
        "AUTH_RATE_LIMIT_KEY": "r" * 40,
        "AUTH_CSRF_KEY": "c" * 40,
        "AUTH_MFA_KEY": "m" * 40,
        **overrides,
    }
    return subprocess.run(
        [sys.executable, "-c", "import app.auth"], env=env, capture_output=True
    ).returncode


def test_production_requires_a_separate_mfa_key() -> None:
    assert _import_auth_in_production() == 0
    assert _import_auth_in_production(AUTH_MFA_KEY="") != 0  # missing
    assert _import_auth_in_production(AUTH_MFA_KEY="short") != 0  # too short
    assert _import_auth_in_production(AUTH_MFA_KEY="c" * 40) != 0  # same as the CSRF key
    assert _import_auth_in_production(AUTH_MFA_KEY="r" * 40) != 0  # same as the rate-limit key

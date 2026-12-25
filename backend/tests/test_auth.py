"""Browser authentication integration tests against migrated PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app import auth
from app.auth import password_hash
from app.db import get_db
from app.main import app
from app.models import Company, CompanyMembership, MembershipStatus, User, UserSession


def client_for(db: Session) -> TestClient:
    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS = {"https://testserver"}
    auth.COOKIE_SECURE = True
    auth.COOKIE_NAME = "__Host-stm_session"
    return TestClient(app, base_url="https://testserver")


def seed_user(db: Session) -> tuple[User, Company]:
    user = User(
        email="driver@example.test",
        display_name="Test Driver",
        password_hash=password_hash.hash("correct horse battery staple"),
    )
    company = Company(name="Test Towing", slug="test-towing")
    db.add_all([user, company])
    db.flush()
    db.add(
        CompanyMembership(
            company_id=company.id,
            user_id=user.id,
            status=MembershipStatus.ACTIVE.value,
        )
    )
    db.flush()
    return user, company


def login(client: TestClient, email: str, password: str = "correct horse battery staple"):
    preauth = client.get("/api/v1/auth/csrf")
    return client.post(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://testserver",
            "X-Pre-Auth-CSRF": preauth.json()["csrf_token"],
        },
        json={"email": email, "password": password},
    )


def test_login_issues_secure_opaque_session_and_csrf_token(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    response = login(client, user.email)
    assert response.status_code == 200
    assert response.json()["user_id"] == str(user.id)
    assert response.json()["csrf_token"]
    cookie = response.cookies.get("__Host-stm_session")
    assert cookie
    set_cookie = response.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie
    assert "SameSite=lax" in set_cookie
    session = db.query(UserSession).one()
    assert session.secret_hash != cookie
    assert len(session.secret_hash) == 64
    assert session.csrf_hash != response.json()["csrf_token"]
    app.dependency_overrides.clear()


def test_login_rejects_bad_credentials_and_untrusted_or_missing_origin(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    bad = login(client, user.email, "wrong password")
    assert bad.status_code == 401

    preauth = client.get("/api/v1/auth/csrf")
    origin = client.post(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://attacker.example",
            "X-Pre-Auth-CSRF": preauth.json()["csrf_token"],
        },
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    assert origin.status_code == 403

    preauth = client.get("/api/v1/auth/csrf")
    missing_origin = client.post(
        "/api/v1/auth/login",
        headers={"X-Pre-Auth-CSRF": preauth.json()["csrf_token"]},
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    assert missing_origin.status_code == 403
    app.dependency_overrides.clear()


def test_session_requires_csrf_for_tenant_selection_and_revokes_on_logout(db: Session) -> None:
    user, company = seed_user(db)
    client = client_for(db)
    login_response = login(client, user.email)
    csrf = login_response.json()["csrf_token"]
    me_response = client.get("/api/v1/auth/me")
    assert me_response.status_code == 200
    assert me_response.json()["csrf_token"] == csrf

    denied = client.post(
        "/api/v1/auth/tenant",
        headers={"Origin": "https://testserver"},
        json={"company_id": str(company.id)},
    )
    assert denied.status_code == 403

    selected = client.post(
        "/api/v1/auth/tenant",
        headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
        json={"company_id": str(company.id)},
    )
    assert selected.status_code == 200
    assert selected.json()["company_id"] == str(company.id)

    logout = client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
    )
    assert logout.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401
    app.dependency_overrides.clear()


def test_tenant_selection_rejects_company_without_membership(db: Session) -> None:
    user, _company = seed_user(db)
    other = Company(name="Other Towing", slug="other-towing")
    db.add(other)
    db.flush()
    client = client_for(db)
    login_response = login(client, user.email)
    denied = client.post(
        "/api/v1/auth/tenant",
        headers={
            "Origin": "https://testserver",
            "X-CSRF-Token": login_response.json()["csrf_token"],
        },
        json={"company_id": str(other.id)},
    )
    assert denied.status_code == 403
    app.dependency_overrides.clear()


def test_login_rate_limit_is_shared_in_postgres_and_applies_before_hashing(db: Session) -> None:
    client = client_for(db)
    for _ in range(5):
        response = login(client, "missing-user@example.test", "not-the-password")
        assert response.status_code == 401
    # The sixth cross-IP-capable account attempt is delayed progressively.
    limited = login(client, "missing-user@example.test", "not-the-password")
    assert limited.status_code == 429
    app.dependency_overrides.clear()


def test_successful_login_does_not_increment_shared_ip_failure_count(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    # Failed attempts against different accounts increment the same source-IP row.
    for index in range(3):
        response = login(client, f"unknown-{index}@example.test", "bad-password")
        assert response.status_code == 401
    ip_hash = auth._rate_limit_key("ip:testclient")
    before = db.scalar(
        select(auth.AuthRateLimit.attempts).where(auth.AuthRateLimit.key_hash == ip_hash)
    )
    assert before == 3
    assert login(client, user.email).status_code == 200
    after = db.scalar(
        select(auth.AuthRateLimit.attempts).where(auth.AuthRateLimit.key_hash == ip_hash)
    )
    assert after == 3
    app.dependency_overrides.clear()


def test_trusted_device_cookie_is_signed_user_bound_and_http_only(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    response = login(client, user.email)
    assert response.status_code == 200
    cookie = response.cookies.get(auth.TRUSTED_DEVICE_COOKIE_NAME)
    assert cookie
    set_cookie = response.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie
    assert "SameSite=strict" in set_cookie
    assert auth._has_trusted_device(cookie, user)
    assert not auth._has_trusted_device(cookie + "tampered", user)
    other = User(id=uuid4(), email="other@example.test", password_hash=user.password_hash)
    assert not auth._has_trusted_device(cookie, other)
    app.dependency_overrides.clear()


def test_trusted_device_skips_only_account_wide_delay(db: Session) -> None:
    user, _company = seed_user(db)
    trusted_client = client_for(db)
    first_login = login(trusted_client, user.email)
    assert first_login.status_code == 200
    trusted_cookie = first_login.cookies.get(auth.TRUSTED_DEVICE_COOKIE_NAME)
    assert trusted_cookie

    for index in range(5):
        client = TestClient(
            app, base_url="https://testserver", client=(f"198.51.100.{index + 10}", 1234)
        )
        client.cookies.set(auth.TRUSTED_DEVICE_COOKIE_NAME, trusted_cookie)
        auth.TRUSTED_ORIGINS = {"https://testserver"}
        assert login(client, user.email, "wrong password").status_code == 401

    trusted = TestClient(
        app, base_url="https://testserver", client=("203.0.113.90", 1234)
    )
    trusted.cookies.set(auth.TRUSTED_DEVICE_COOKIE_NAME, trusted_cookie)
    auth.TRUSTED_ORIGINS = {"https://testserver"}
    assert login(trusted, user.email, "wrong password").status_code == 401

    untrusted = TestClient(
        app, base_url="https://testserver", client=("203.0.113.91", 1234)
    )
    auth.TRUSTED_ORIGINS = {"https://testserver"}
    assert login(untrusted, user.email, "wrong password").status_code == 429
    app.dependency_overrides.clear()


def test_concurrent_login_reservations_cannot_overshoot_account_ip_limit(pg_engine) -> None:
    factory = sessionmaker(bind=pg_engine)
    email = f"race-{uuid4()}@example.test"
    client_ip = "192.0.2.250"

    def reserve():
        with factory() as session:
            try:
                keys = auth._reserve_login_attempt(
                    session, email=email, client_ip=client_ip, trusted_device=True
                )
                return keys
            except HTTPException as exc:
                assert exc.status_code == 429
                return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda _index: reserve(), range(12)))

    accepted = [keys for keys in results if keys is not None]
    assert len(accepted) == 10
    for keys in accepted:
        with factory() as session:
            auth._release_login_reservation(session, keys)
    app.dependency_overrides.clear()


def test_disabled_user_cannot_reuse_existing_session(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    response = login(client, user.email)
    assert response.status_code == 200
    user.is_active = False
    db.flush()
    assert client.get("/api/v1/auth/me").status_code == 401
    app.dependency_overrides.clear()



def test_successful_logins_do_not_consume_shared_ip_failure_budget(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    for _ in range(31):
        response = login(client, user.email)
        assert response.status_code == 200
    ip_hash = auth._rate_limit_key("ip:testclient")
    assert db.scalar(
        select(auth.AuthRateLimit.attempts).where(auth.AuthRateLimit.key_hash == ip_hash)
    ) is None
    app.dependency_overrides.clear()


def test_account_progressive_delay_is_shared_across_source_ips(db: Session) -> None:
    user, _company = seed_user(db)
    client_for(db)  # Install the migrated-PostgreSQL fixture override for all clients below.
    for index in range(5):
        client = TestClient(
            app, base_url="https://testserver", client=(f"198.51.100.{index + 1}", 1234)
        )
        auth.TRUSTED_ORIGINS = {"https://testserver"}
        auth.COOKIE_SECURE = True
        auth.COOKIE_NAME = "__Host-stm_session"
        assert login(client, user.email, "wrong password").status_code == 401

    next_client = TestClient(
        app, base_url="https://testserver", client=("203.0.113.77", 1234)
    )
    auth.TRUSTED_ORIGINS = {"https://testserver"}
    limited = login(next_client, user.email, "wrong password")
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    app.dependency_overrides.clear()


def test_csrf_signing_key_is_independent_of_rate_limit_key(db: Session, monkeypatch) -> None:
    from uuid import UUID

    session_id = UUID("12345678-1234-5678-1234-567812345678")
    monkeypatch.setattr(auth, "CSRF_KEY", "first-csrf-signing-key-with-32-bytes")
    monkeypatch.setattr(auth, "RATE_LIMIT_KEY", "first-rate-limit-key-with-32-bytes")
    first_token = auth._csrf_token_for_session(session_id)
    first_rate_hash = auth._rate_limit_key("ip:192.0.2.1")

    monkeypatch.setattr(auth, "RATE_LIMIT_KEY", "rotated-rate-limit-key-with-32-bytes")
    assert auth._csrf_token_for_session(session_id) == first_token
    assert auth._rate_limit_key("ip:192.0.2.1") != first_rate_hash

    monkeypatch.setattr(auth, "CSRF_KEY", "rotated-csrf-signing-key-with-32bytes")
    assert auth._csrf_token_for_session(session_id) != first_token



def test_csrf_key_rotation_refreshes_token_without_revoking_session(
    db: Session, monkeypatch
) -> None:
    user, company = seed_user(db)
    client = client_for(db)
    logged_in = login(client, user.email)
    old_token = logged_in.json()["csrf_token"]

    monkeypatch.setattr(auth, "CSRF_KEY", "rotated-csrf-signing-key-with-32bytes")
    refreshed = client.get("/api/v1/auth/me")
    assert refreshed.status_code == 200
    new_token = refreshed.json()["csrf_token"]
    assert new_token != old_token

    stale = client.post(
        "/api/v1/auth/tenant",
        headers={"Origin": "https://testserver", "X-CSRF-Token": old_token},
        json={"company_id": str(company.id)},
    )
    assert stale.status_code == 403
    current = client.post(
        "/api/v1/auth/tenant",
        headers={"Origin": "https://testserver", "X-CSRF-Token": new_token},
        json={"company_id": str(company.id)},
    )
    assert current.status_code == 200
    assert client.get("/api/v1/auth/me").status_code == 200
    app.dependency_overrides.clear()


def test_parallel_burst_cannot_bypass_account_wide_delay(pg_engine) -> None:
    """Concurrent in-flight logins from many IPs must queue on the account delay.

    Regression for the burst bypass found in review: the delay decision used the last
    *finalized* failure, so every request reserved before any finished passed together.
    """
    factory = sessionmaker(bind=pg_engine)
    email = f"burst-{uuid4()}@example.test"
    with factory() as session:
        for index in range(5):
            keys = auth._reserve_login_attempt(
                session, email=email, client_ip=f"192.0.2.{index}", trusted_device=False
            )
            auth._finalize_failed_login(session, keys)
        account = auth._login_rate_limit_keys(email, "x")["account"]
        # The previous failures are old enough that the next delay has elapsed.
        session.execute(
            text(
                "UPDATE auth_rate_limits SET last_attempt_at = now() - interval '6 minutes' "
                "WHERE key_hash = :k"
            ),
            {"k": account},
        )
        session.commit()

    def reserve(index: int):
        with factory() as session:
            try:
                return auth._reserve_login_attempt(
                    session, email=email, client_ip=f"198.18.{index // 250}.{index % 250}",
                    trusted_device=False,
                )
            except HTTPException as exc:
                assert exc.status_code == 429
                return None

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(reserve, range(40)))
    admitted = [keys for keys in results if keys is not None]
    assert len(admitted) == 1, f"{len(admitted)} parallel attempts passed the account delay"
    with factory() as session:
        for keys in admitted:
            auth._release_login_reservation(session, keys)
        # Rejected requests consumed no budget: only the admitted one was ever pending.
        pending = session.scalar(
            select(auth.AuthRateLimit.pending_attempts).where(
                auth.AuthRateLimit.key_hash == account
            )
        )
        assert pending == 0


def test_trusted_device_token_expires_server_side(db: Session) -> None:
    user, _company = seed_user(db)
    now = int(auth.datetime.now(auth.UTC).timestamp())
    fresh = auth._trusted_device_token(user, issued_at=now - 29 * 24 * 3600)
    stale = auth._trusted_device_token(user, issued_at=now - 31 * 24 * 3600)
    future = auth._trusted_device_token(user, issued_at=now + 3600)
    assert auth._has_trusted_device(fresh, user)
    assert not auth._has_trusted_device(stale, user)
    assert not auth._has_trusted_device(future, user)
    # The issued-at is covered by the signature: editing it invalidates the token.
    user_id, _issued, nonce, signature = stale.split(".")
    assert not auth._has_trusted_device(f"{user_id}.{now}.{nonce}.{signature}", user)


def test_password_change_revokes_trusted_devices(db: Session) -> None:
    user, _company = seed_user(db)
    token = auth._trusted_device_token(user)
    assert auth._has_trusted_device(token, user)
    user.password_hash = password_hash.hash("a brand new passphrase")
    db.flush()
    assert not auth._has_trusted_device(token, user)


def test_unexpected_error_during_verify_releases_reservation(db: Session, monkeypatch) -> None:
    user, _company = seed_user(db)
    client = TestClient(
        client_for(db).app, base_url="https://testserver", client=("192.0.2.99", 1234)
    )

    def boom(*_args, **_kwargs):
        raise RuntimeError("hash backend failure")

    monkeypatch.setattr(auth, "_verify_login_password", boom)
    # The request-context middleware turns the crash into a generic 500 with a request ID
    # (issue #55); the reservation must still be released.
    response = login(client, user.email)
    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error."
    assert "hash backend failure" not in response.text
    assert response.headers["X-Request-ID"] == response.json()["request_id"]
    keys = auth._login_rate_limit_keys(user.email, "192.0.2.99")
    leftover = db.scalars(
        select(auth.AuthRateLimit.pending_attempts).where(
            auth.AuthRateLimit.key_hash.in_(keys.values())
        )
    ).all()
    assert all(p == 0 for p in leftover)
    app.dependency_overrides.clear()


def test_failed_login_leaves_an_alertable_access_line_without_the_email(db: Session) -> None:
    """Alert rules key on stm.access lines (docs/SECURITY_REVIEW_2026-12.md §6): a failed
    sign-in shows as status 401 on the login path and never carries the address typed."""
    import io
    import json

    from app.observability import configure_logging

    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    try:
        response = login(client_for(db), "nobody.here@example.com", "wrong password entirely")
    finally:
        configure_logging()
    assert response.status_code == 401
    lines = [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]
    access = [
        line
        for line in lines
        if line["logger"] == "stm.access" and line["path"] == "/api/v1/auth/login"
    ]
    assert access and access[-1]["status"] == 401 and access[-1]["method"] == "POST"
    assert "nobody.here" not in stream.getvalue()


def test_login_refuses_control_characters_in_the_email_without_a_server_error(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    for email in ("driver\x00@example.test", "driver@example.test\x00", "dri\x07ver@example.test"):
        response = login(client, email)
        assert response.status_code == 422, response.text
    pasted = login(client, user.email + "\n")  # surrounding whitespace is still trimmed
    assert pasted.status_code == 200, pasted.text
    app.dependency_overrides.clear()

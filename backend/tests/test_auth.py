"""Browser authentication integration tests against migrated PostgreSQL."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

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

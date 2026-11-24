"""Browser authentication integration tests against migrated PostgreSQL."""

from fastapi.testclient import TestClient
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
    db.add(CompanyMembership(
        company_id=company.id, user_id=user.id, status=MembershipStatus.ACTIVE.value
    ))
    db.flush()
    return user, company


def test_login_issues_secure_opaque_session_and_csrf_token(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://testserver"},
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    assert response.status_code == 200
    assert response.json()["user_id"] == str(user.id)
    assert response.json()["csrf_token"]
    cookie = response.cookies.get("__Host-stm_session")
    assert cookie
    assert "HttpOnly" in response.headers.get("set-cookie", "")
    assert "Secure" in response.headers.get("set-cookie", "")
    assert "SameSite=lax" in response.headers.get("set-cookie", "")
    session = db.query(UserSession).one()
    assert session.secret_hash != cookie
    assert len(session.secret_hash) == 64
    assert session.csrf_hash != response.json()["csrf_token"]
    app.dependency_overrides.clear()


def test_login_rejects_bad_credentials_and_untrusted_origin(db: Session) -> None:
    user, _company = seed_user(db)
    client = client_for(db)
    bad = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://testserver"},
        json={"email": user.email, "password": "wrong password"},
    )
    assert bad.status_code == 401
    origin = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://attacker.example"},
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    assert origin.status_code == 403
    app.dependency_overrides.clear()


def test_session_requires_csrf_for_tenant_selection_and_revokes_on_logout(db: Session) -> None:
    user, company = seed_user(db)
    client = client_for(db)
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://testserver"},
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    csrf = login.json()["csrf_token"]
    assert client.get("/api/v1/auth/me").status_code == 200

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
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": "https://testserver"},
        json={"email": user.email, "password": "correct horse battery staple"},
    )
    denied = client.post(
        "/api/v1/auth/tenant",
        headers={"Origin": "https://testserver", "X-CSRF-Token": login.json()["csrf_token"]},
        json={"company_id": str(other.id)},
    )
    assert denied.status_code == 403
    app.dependency_overrides.clear()

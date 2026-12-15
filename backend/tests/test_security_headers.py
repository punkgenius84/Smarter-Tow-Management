"""Every API response carries the security headers (security review 2026-12)."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import readiness
from app.main import app
from app.security_headers import API_SECURITY_HEADERS

client = TestClient(app, raise_server_exceptions=False)


def assert_api_headers(response) -> None:
    for name, value in API_SECURITY_HEADERS.items():
        assert response.headers.get(name) == value, name


def test_public_probe_has_the_headers() -> None:
    assert_api_headers(client.get("/api/v1/health"))


def test_unauthenticated_call_has_the_headers() -> None:
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    assert_api_headers(response)


def test_unknown_api_path_has_the_headers() -> None:
    response = client.get("/api/v1/no-such-thing")
    assert response.status_code == 404
    assert_api_headers(response)


def test_database_outage_body_has_the_headers(monkeypatch) -> None:
    def down():
        raise OperationalError("SELECT 1", {}, Exception("connection refused"))

    monkeypatch.setattr(readiness, "readiness_engine", down)
    response = client.get("/api/v1/ready")
    assert response.status_code in (503, 500)
    assert_api_headers(response)


@pytest.mark.parametrize("path", ["/docs", "/openapi.json"])
def test_non_api_paths_are_left_alone(path: str) -> None:
    response = client.get(path)
    assert "content-security-policy" not in response.headers

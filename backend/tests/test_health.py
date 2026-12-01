"""Liveness and readiness (issue #55)."""

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app import readiness
from app.main import app

client = TestClient(app)


def test_liveness_never_touches_the_database(monkeypatch) -> None:
    def boom():
        raise AssertionError("liveness must not use the database")

    monkeypatch.setattr(readiness, "readiness_engine", boom)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "smarter-tow-management-api"}
    assert response.headers["cache-control"] == "no-store"


def test_expected_head_matches_the_migrations() -> None:
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    assert heads == [readiness.EXPECTED_MIGRATION_HEAD]


def test_ready_when_database_is_at_the_expected_head(pg_engine) -> None:
    response = client.get("/api/v1/ready")
    assert response.status_code == 200, response.json()
    assert response.json() == {
        "status": "ready",
        "service": "smarter-tow-management-api",
        "checks": {"database": "ok", "migrations": "ok"},
    }
    assert response.headers["cache-control"] == "no-store"


def test_not_ready_when_the_database_is_unreachable(monkeypatch) -> None:
    secret_url = "postgresql+psycopg://stm_app:hunter2-secret@127.0.0.1:1/nowhere"
    dead = create_engine(secret_url, connect_args={"connect_timeout": 1})
    monkeypatch.setattr(readiness, "readiness_engine", lambda: dead)
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "unavailable", "migrations": "unknown"}
    body = response.text
    for leaked in ("hunter2", "127.0.0.1", "stm_app", "nowhere", "psycopg", "Traceback"):
        assert leaked not in body
    dead.dispose()


def test_not_ready_when_the_migration_head_differs(monkeypatch, pg_engine) -> None:
    monkeypatch.setattr(readiness, "EXPECTED_MIGRATION_HEAD", "9999_future_revision")
    response = client.get("/api/v1/ready")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
    assert response.json()["checks"] == {"database": "ok", "migrations": "mismatch"}
    assert "0014" not in response.text and "9999" not in response.text


@pytest.mark.parametrize("path", ["/api/v1/health", "/api/v1/ready"])
def test_probes_need_no_session_or_csrf(path, pg_engine) -> None:
    assert client.get(path, headers={"Origin": "https://evil.example"}).status_code == 200

"""Transient database failures return 503; everything else stays a generic 500 (PR #59 review)."""

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import errors as pg_errors
from sqlalchemy import create_engine, text
from sqlalchemy import exc as sa_exc
from sqlalchemy.orm import sessionmaker

from app.auth import COOKIE_NAME
from app.db import get_db
from app.db_errors import is_transient_database_error
from app.main import app as real_app
from app.observability import install_request_context

DEAD_URL = "postgresql+psycopg://stm_app:pw@127.0.0.1:1/stm"


def _wrapped(sa_class, orig, *, invalidated=False):
    return sa_class("SELECT 1", {}, orig, connection_invalidated=invalidated)


def _real_connect_failure() -> sa_exc.OperationalError:
    engine = create_engine(DEAD_URL, connect_args={"connect_timeout": 2})
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except sa_exc.OperationalError as exc:
        return exc
    finally:
        engine.dispose()
    raise AssertionError("expected the connection to fail")


@pytest.mark.parametrize(
    "error",
    [
        _wrapped(sa_exc.OperationalError, psycopg.OperationalError("connection refused")),
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("08006")()),  # connection_failure
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("08001")()),  # cannot establish
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("57P01")()),  # admin_shutdown
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("57P03")()),  # cannot_connect_now
        _wrapped(sa_exc.InterfaceError, psycopg.InterfaceError("closed"), invalidated=True),
        sa_exc.TimeoutError("QueuePool limit reached"),
    ],
    ids=["no-sqlstate", "08006", "08001", "57P01", "57P03", "invalidated", "pool-timeout"],
)
def test_transient_database_errors_are_recognised(error) -> None:
    assert is_transient_database_error(error)


@pytest.mark.parametrize(
    "error",
    [
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("40001")()),  # serialization_failure
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("57014")()),  # query_canceled
        _wrapped(sa_exc.OperationalError, pg_errors.lookup("53100")()),  # disk_full
        _wrapped(sa_exc.IntegrityError, pg_errors.lookup("23505")()),  # unique_violation
        _wrapped(sa_exc.ProgrammingError, pg_errors.lookup("42P01")()),  # undefined_table
        _wrapped(sa_exc.InterfaceError, psycopg.InterfaceError("cursor closed")),
        ValueError("not a database error"),
    ],
    ids=["40001", "57014", "53100", "23505", "42P01", "interface-not-invalidated", "other"],
)
def test_other_errors_are_not_transient(error) -> None:
    assert not is_transient_database_error(error)


def test_a_real_refused_connection_is_transient() -> None:
    assert is_transient_database_error(_real_connect_failure())


def _probe_app() -> TestClient:
    app = FastAPI()
    install_request_context(app)

    @app.get("/unreachable")
    def unreachable():
        raise _real_connect_failure()

    @app.get("/duplicate")
    def duplicate():
        raise _wrapped(sa_exc.IntegrityError, pg_errors.lookup("23505")())

    @app.get("/serialization")
    def serialization():
        raise _wrapped(sa_exc.OperationalError, pg_errors.lookup("40001")())

    return TestClient(app, raise_server_exceptions=False)


def test_database_unreachable_returns_503_without_details() -> None:
    response = _probe_app().get("/unreachable", headers={"X-Request-ID": "review-check-0001"})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.headers["X-Request-ID"] == "review-check-0001"
    body = response.json()
    assert body == {
        "detail": "Service temporarily unavailable. Retry the same request "
        "with the same idempotency key.",
        "request_id": "review-check-0001",
    }
    for leak in ("127.0.0.1", "psycopg", "OperationalError", "connection", "pw"):
        assert leak not in response.text


@pytest.mark.parametrize("path", ["/duplicate", "/serialization"])
def test_non_transient_database_errors_stay_500(path) -> None:
    response = _probe_app().get(path)
    assert response.status_code == 500
    assert "Retry-After" not in response.headers
    assert response.json()["detail"] == "Internal server error."


def test_the_real_app_returns_503_when_its_database_is_unreachable() -> None:
    engine = create_engine(DEAD_URL, connect_args={"connect_timeout": 2})
    dead_sessions = sessionmaker(bind=engine)

    def dead_db():
        db = dead_sessions()
        try:
            yield db
        finally:
            db.close()

    real_app.dependency_overrides[get_db] = dead_db
    try:
        client = TestClient(real_app, raise_server_exceptions=False)
        # A session cookie forces a session lookup, so the request has to touch the database.
        response = client.get("/api/v1/auth/me", headers={"Cookie": f"{COOKIE_NAME}={'x' * 43}"})
    finally:
        real_app.dependency_overrides.pop(get_db, None)
        engine.dispose()
    assert response.status_code == 503, response.text
    assert response.headers["Retry-After"] == "5"
    assert response.json()["request_id"] == response.headers["X-Request-ID"]

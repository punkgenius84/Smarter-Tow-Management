"""Request correlation IDs and structured, redacted logs (issue #55)."""

import io
import json
import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.main import app
from app.observability import (
    REQUEST_ID_HEADER,
    JsonFormatter,
    accept_request_id,
    configure_logging,
    redact,
)

client = TestClient(app, raise_server_exceptions=False)

# A route that fails the way an unexpected bug would, to check the 500 path.
_boom = APIRouter()


@_boom.get("/api/v1/_test/boom")
def _explode():
    raise RuntimeError("database said: password=hunter2 for jane.doe@example.com")


app.include_router(_boom)


@pytest.fixture
def logs():
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)

    def lines():
        return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]

    yield lines
    configure_logging()


# ------------------------------------------------------------------ request IDs


def test_a_request_id_is_generated_and_returned() -> None:
    response = client.get("/api/v1/health")
    rid = response.headers[REQUEST_ID_HEADER]
    assert len(rid) == 32 and rid.isalnum()
    assert client.get("/api/v1/health").headers[REQUEST_ID_HEADER] != rid


def test_a_safe_inbound_request_id_is_kept() -> None:
    rid = "lb-7f3a2c91.trace_01"
    assert (
        client.get("/api/v1/health", headers={REQUEST_ID_HEADER: rid}).headers[REQUEST_ID_HEADER]
        == rid
    )


@pytest.mark.parametrize(
    "bad",
    [
        "short",
        "x" * 65,
        "has spaces in it",
        'quote"injection',
        "x\tfake_field",
        '{"level":"CRITICAL"}',
        "../../etc/passwd",
        "id;DROP TABLE jobs",
    ],
)
def test_malformed_inbound_ids_are_replaced(bad) -> None:
    rid = client.get("/api/v1/health", headers={REQUEST_ID_HEADER: bad}).headers[REQUEST_ID_HEADER]
    assert rid != bad and accept_request_id(rid) == rid


@pytest.mark.parametrize(
    "bad", ["abcdefgh\n", "abcdefgh\r\n", "abcdefgh\r", "\nabcdefgh", "abcd\nefgh"]
)
def test_ids_with_line_breaks_are_replaced(bad) -> None:
    # Checked at the function: an HTTP client refuses to send these headers at all, but
    # an ASGI server or proxy might pass them through.
    replaced = accept_request_id(bad)
    assert replaced != bad and "\n" not in replaced and "\r" not in replaced
    assert len(replaced) == 32 and replaced.isalnum()


def test_safe_ids_still_pass_unchanged() -> None:
    for good in ("abcdefgh", "lb-7f3a2c91.trace_01", "A" * 64, "0123-4567_89ab.cdef"):
        assert accept_request_id(good) == good


def test_error_responses_carry_the_request_id(logs) -> None:
    not_found = client.get("/api/v1/nope", headers={REQUEST_ID_HEADER: "req-404-check"})
    assert not_found.status_code == 404
    assert not_found.headers[REQUEST_ID_HEADER] == "req-404-check"
    unauth = client.get("/api/v1/auth/me", headers={REQUEST_ID_HEADER: "req-401-check"})
    assert unauth.headers[REQUEST_ID_HEADER] == "req-401-check"


def test_unhandled_errors_return_a_generic_500_with_the_id(logs) -> None:
    response = client.get("/api/v1/_test/boom", headers={REQUEST_ID_HEADER: "req-500-check"})
    assert response.status_code == 500
    assert response.headers[REQUEST_ID_HEADER] == "req-500-check"
    assert response.json() == {"detail": "Internal server error.", "request_id": "req-500-check"}
    assert "hunter2" not in response.text and "RuntimeError" not in response.text

    error = next(line for line in logs() if line["msg"] == "Unhandled error")
    assert error["request_id"] == "req-500-check"
    assert error["error"]["type"] == "RuntimeError"
    assert "hunter2" not in json.dumps(error) and "jane.doe@example.com" not in json.dumps(error)
    assert "password=[REDACTED]" in error["error"]["message"]
    assert all(" in " in frame for frame in error["error"]["stack"])  # frames, no locals


# ------------------------------------------------------------------ structured logs


def test_access_log_is_json_with_the_request_id_and_no_query_string(logs) -> None:
    client.get(
        "/api/v1/health?search=Jane%20Doe&phone=3525550100",
        headers={REQUEST_ID_HEADER: "req-access-01", "Cookie": "stm_session=abc"},
    )
    access = [line for line in logs() if line["logger"] == "stm.access"]
    assert access, logs()
    entry = access[-1]
    assert entry["request_id"] == "req-access-01"
    assert entry["method"] == "GET" and entry["path"] == "/api/v1/health" and entry["status"] == 200
    assert isinstance(entry["duration_ms"], float)
    flat = json.dumps(entry)
    for leaked in ("Jane", "3525550100", "stm_session", "abc"):
        assert leaked not in flat


def test_every_log_line_during_a_request_has_its_id(logs, pg_engine, monkeypatch) -> None:
    from app import readiness

    monkeypatch.setattr(readiness, "EXPECTED_MIGRATION_HEAD", "9999_future_revision")
    client.get("/api/v1/ready", headers={REQUEST_ID_HEADER: "req-ready-001"})
    lines = logs()
    mismatch = next(line for line in lines if line["msg"] == "Readiness: migration head mismatch")
    assert mismatch["request_id"] == "req-ready-001"
    assert all(line["request_id"] == "req-ready-001" for line in lines)


def test_log_records_cannot_inject_lines_or_fields() -> None:
    record = logging.makeLogRecord(
        {"name": "stm", "levelname": "INFO", "msg": 'ok\n{"level":"CRITICAL","msg":"forged"}'}
    )
    out = JsonFormatter().format(record)
    assert "\n" not in out
    assert json.loads(out)["level"] == "INFO"


@pytest.mark.parametrize(
    "raw, hidden",
    [
        ("login failed password=hunter2", "hunter2"),
        ("PIN: 482913 rejected", "482913"),
        ("token='abc.def.ghi'", "abc.def.ghi"),
        ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi"),
        ("card 4111 1111 1111 1111 declined", "4111 1111 1111 1111"),
        ("connect postgresql://stm_app:s3cret@db:5432/x failed", "s3cret"),
        ("sent to jane.doe@example.com", "jane.doe@example.com"),
        ("callback (352) 555-0100", "555-0100"),
        ("callback +1 352 555 0100", "555 0100"),
    ],
)
def test_redaction_scrubs_secrets_and_personal_data(raw, hidden) -> None:
    assert hidden not in redact(raw)


def test_sensitive_extra_fields_are_redacted_by_name() -> None:
    record = logging.makeLogRecord(
        {
            "name": "stm",
            "levelname": "INFO",
            "msg": "event",
            "password": "hunter2",
            "approval_pin": "482913",
            "idempotency_key": "abc12345",
            "job_number": 42,
        }
    )
    entry = json.loads(JsonFormatter().format(record))
    assert entry["password"] == entry["approval_pin"] == entry["idempotency_key"] == "[REDACTED]"
    assert entry["job_number"] == 42


def test_redaction_keeps_ordinary_text() -> None:
    text = "Job 42 moved from dispatched to en_route at 2026-12-01T10:00:00Z (7.30 miles)"
    assert redact(text) == text

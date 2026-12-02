"""Request correlation IDs and structured JSON logs (issue #55).

Every request gets a correlation ID: a well-formed inbound ``X-Request-ID`` is kept,
anything else (missing, too long, odd characters) is replaced with a fresh one, so an
untrusted header can never inject content into logs. The ID is returned on every
response, including unhandled errors, and attached to every log record made while the
request is handled.

Logs are one JSON object per line on the ``stm`` logger. They never contain request or
response bodies, query strings, headers, cookies or tracebacks' local variables, and a
redaction pass scrubs credentials, tokens, card-like numbers, e-mail addresses and phone
numbers from messages and exception text before anything is written.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import sys
import time
import traceback
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.db_errors import is_transient_database_error

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{8,64}")
_current_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)

logger = logging.getLogger("stm")
access_logger = logging.getLogger("stm.access")

# ------------------------------------------------------------------ request IDs


def accept_request_id(inbound: str | None) -> str:
    """Return ``inbound`` if it's a safe ID, else a new random one."""
    # fullmatch, not match: "$" would also match before a trailing newline.
    if inbound is not None and _REQUEST_ID.fullmatch(inbound):
        return inbound
    return uuid.uuid4().hex


def current_request_id() -> str | None:
    return _current_request_id.get()


# ------------------------------------------------------------------ redaction

_SENSITIVE_KEY = re.compile(
    r"pass(word)?|pin|token|secret|cookie|authorization|csrf|totp|otp|code|key|card|cvv|ssn",
    re.IGNORECASE,
)
_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Bearer tokens first, so "Authorization: Bearer x" loses the token, not just the word.
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer [REDACTED]"),
    # "password=...", "pin: 1234", "token=..." in free text
    (
        re.compile(
            r"(?i)\b(password|passwd|pin|token|secret|api[_-]?key|csrf|totp|cookie|authorization)"
            r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|\S+)"
        ),
        r"\1\2[REDACTED]",
    ),
    # connection strings with credentials: scheme://user:pass@host
    (re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@"), r"\1[REDACTED]@"),
    # card-like digit runs (13-19 digits, optional separators)
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[REDACTED-NUMBER]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED-EMAIL]"),
    (re.compile(r"(?<!\w)\+?1?[\s.-]?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}\b"), "[REDACTED-PHONE]"),
)


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


# Structural fields we write ourselves: route paths hold only route names and UUIDs, which
# the phone/card patterns could otherwise mangle and break correlation.
_TRUSTED_FIELDS = frozenset({"method", "path", "status", "duration_ms"})


def redact_fields(fields: Mapping[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        if key in _TRUSTED_FIELDS:
            clean[key] = value
        elif _SENSITIVE_KEY.search(key):
            clean[key] = "[REDACTED]"
        elif isinstance(value, str):
            clean[key] = redact(value)
        elif isinstance(value, int | float | bool) or value is None:
            clean[key] = value
        else:
            clean[key] = redact(str(value))
    return clean


# ------------------------------------------------------------------ JSON formatter

_RESERVED = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    """One JSON object per line; control characters are escaped by ``json.dumps``."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact(record.getMessage()),
            "request_id": getattr(record, "request_id", None) or current_request_id(),
        }
        extra = {k: v for k, v in vars(record).items() if k not in _RESERVED and k != "request_id"}
        entry.update(redact_fields(extra))
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, exc, tb = record.exc_info
            entry["error"] = {
                "type": exc_type.__name__,
                "message": redact(str(exc)),
                # Frames only (file, line, function): never local variables.
                "stack": [
                    f"{frame.filename}:{frame.lineno} in {frame.name}"
                    for frame in traceback.extract_tb(tb)
                ],
            }
        return json.dumps(entry, ensure_ascii=True, default=str)


def configure_logging(level: str | None = None, stream: Any = None) -> None:
    """Send ``stm`` logs as JSON lines to ``stream`` (stderr by default). Idempotent."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler.set_name("stm-json")
    for existing in list(logger.handlers):
        if existing.get_name() == "stm-json":
            logger.removeHandler(existing)
    logger.addHandler(handler)
    logger.setLevel((level or os.getenv("LOG_LEVEL", "INFO")).upper())
    logger.propagate = False


# ------------------------------------------------------------------ middleware

DB_UNAVAILABLE_RETRY_AFTER_SECONDS = 5


def install_request_context(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = accept_request_id(request.headers.get(REQUEST_ID_HEADER))
        token = _current_request_id.set(request_id)
        started = time.perf_counter()
        status = 500
        try:
            try:
                response = await call_next(request)
                status = response.status_code
            except Exception as exc:
                if is_transient_database_error(exc):
                    # Database unreachable (e.g. during failover). The write may or may not
                    # have committed; clients retry only with the same idempotency key.
                    status = 503
                    logger.warning(
                        "Database unavailable",
                        extra={
                            "method": request.method,
                            "path": request.url.path,
                            "error_type": type(exc).__name__,
                        },
                    )
                    response = JSONResponse(
                        status_code=503,
                        content={
                            "detail": "Service temporarily unavailable. Retry the same request "
                            "with the same idempotency key.",
                            "request_id": request_id,
                        },
                        headers={"Retry-After": str(DB_UNAVAILABLE_RETRY_AFTER_SECONDS)},
                    )
                else:
                    # Unhandled: log type, redacted message and frames; return a generic body.
                    logger.exception(
                        "Unhandled error",
                        extra={"method": request.method, "path": request.url.path},
                    )
                    response = JSONResponse(
                        status_code=500,
                        content={"detail": "Internal server error.", "request_id": request_id},
                    )
            response.headers[REQUEST_ID_HEADER] = request_id
            return response
        finally:
            access_logger.info(
                "request",
                extra={
                    "method": request.method,
                    # The path only: query strings can carry names or phone numbers.
                    "path": request.url.path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
            _current_request_id.reset(token)

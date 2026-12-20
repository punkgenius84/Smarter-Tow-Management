"""Liveness and readiness (issue #55).

- ``GET /api/v1/health`` (liveness): the process is up and serving. It never touches the
  database, so an orchestrator doesn't restart a healthy process because a dependency
  is down.
- ``GET /api/v1/ready`` (readiness): the process can serve real traffic. It fails closed
  (``503``) when the database can't be reached or its migration head isn't the one this
  code was built for. Load balancers should send traffic only to ready instances.

Responses name the failing check but never include connection strings, hosts, error text,
stack traces or tenant data. Details go to the structured log with the request ID.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app import db

# The Alembic revision this code expects. A test keeps it equal to the migrations' head,
# so a deploy that skipped a migration (or ran a newer one) reports "not ready".
EXPECTED_MIGRATION_HEAD = "0027_impound_storage_rate"
SERVICE = "smarter-tow-management-api"
# Bound how long a readiness probe can hold a pooled connection on a struggling database.
STATEMENT_TIMEOUT_MS = 2000

logger = logging.getLogger("stm.readiness")
router = APIRouter(prefix="/api/v1", tags=["operations"])
_NO_STORE = {"Cache-Control": "no-store"}


def readiness_engine() -> Engine:
    """The engine readiness probes (separate function so tests can point it elsewhere)."""
    return db.engine


def check_readiness(engine: Engine) -> dict[str, str]:
    checks = {"database": "unavailable", "migrations": "unknown"}
    try:
        with engine.connect() as conn:
            conn.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
            heads = list(conn.execute(text("SELECT version_num FROM alembic_version")).scalars())
            checks["database"] = "ok"
    except Exception:
        logger.warning("Readiness: database check failed", exc_info=True)
        return checks
    checks["migrations"] = "ok" if heads == [EXPECTED_MIGRATION_HEAD] else "mismatch"
    if checks["migrations"] != "ok":
        logger.warning(
            "Readiness: migration head mismatch",
            extra={"expected_head": EXPECTED_MIGRATION_HEAD, "database_heads": ",".join(heads)},
        )
    return checks


@router.get("/health")
def health_check() -> JSONResponse:
    """Liveness: the process is serving. Does not check the database."""
    return JSONResponse({"status": "ok", "service": SERVICE}, headers=_NO_STORE)


@router.get("/ready")
def readiness_check() -> JSONResponse:
    """Readiness: database reachable and at the expected migration head, else 503."""
    checks = check_readiness(readiness_engine())
    ready = all(value == "ok" for value in checks.values())
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "service": SERVICE, "checks": checks},
        status_code=200 if ready else 503,
        headers=_NO_STORE,
    )

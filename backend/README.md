# Backend API

Python 3.12+, FastAPI, SQLAlchemy 2, Alembic, and PostgreSQL.

## Local setup

From `backend/`:

    python -m venv .venv
    # Activate the virtual environment, then:
    python -m pip install -e ".[dev]"
    alembic upgrade head
    uvicorn app.main:app --reload

Set `DATABASE_URL` for a non-default database. The repository Compose file provides a local PostgreSQL instance; its fallback password is for local development only.

## Checks

Tests require a PostgreSQL database migrated to head (they fail fast otherwise):

    export DATABASE_URL=postgresql+psycopg://USER:PASSWORD@localhost:5432/DBNAME
    ruff check .
    alembic upgrade head
    alembic check          # ORM/migration parity, including server defaults
    pytest

Each test runs in a transaction that is rolled back, so tests can share one database.

## Current scope

The tenant identity schema and fail-closed membership/query helpers are the first persistence foundation. Public signup, login/session issuance, invitations, company provisioning, and platform-admin endpoints are intentionally not exposed yet. They require a reviewed authentication/session design and audited provisioning flow before being made reachable.

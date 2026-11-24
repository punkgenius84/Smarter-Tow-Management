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

## Authorization service

`app/authz.py` enforces permissions on top of the tenant schema (no HTTP routes yet; FastAPI wiring follows browser authentication):

- `effective_permissions(db, tenant)` / `require_permission(db, tenant, key)`: company-scoped keys from the member's roles, re-checking that the membership, user, and company are still active. Unknown or platform-scoped keys raise `UnknownPermission`, so typos fail loudly.
- `require_platform_admin(db, user_id)`: platform authority comes only from `platform_admin_assignments`, never from company roles.
- `sync_permission_catalog(db)` and `provision_company_roles(db, company_id=..., actor_user_id=...)`: load `app/permission_catalog.py` and copy role templates into a company (idempotent, audited). The catalog's role templates are **starter defaults** for the project owner to adjust.
- `assign_role` / `remove_role`: same company only; require `company.roles.assign`; **no privilege escalation** (an actor can only grant roles whose permissions they already hold); the last active owner can't be removed; audited.

Functions flush but don't commit, so the caller's transaction commits the change and its audit event together.

## Current scope

The tenant identity schema and fail-closed membership/query helpers are the first persistence foundation. Public signup, login/session issuance, invitations, company provisioning, and platform-admin endpoints are intentionally not exposed yet. They require a reviewed authentication/session design and audited provisioning flow before being made reachable.

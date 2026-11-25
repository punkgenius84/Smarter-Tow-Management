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

Authentication configuration:
- `TRUSTED_ORIGINS`: comma-separated exact origins, including scheme and port where applicable (required for login and state-changing authenticated requests).
- `COOKIE_SECURE=true`: production default; requires HTTPS. For local HTTP-only development, explicitly set false (the cookie name then changes and is not production-safe).
- `SESSION_IDLE_MINUTES=30` and `SESSION_ABSOLUTE_HOURS=12`: bounded sliding idle and absolute session lifetimes.
- `AUTH_RATE_LIMIT_KEY`: at least 32 random characters in production; HMAC key for privacy-preserving shared PostgreSQL login counters.
- Do not put secrets in source control. Use deployment secret/configuration management.

The authentication foundation exposes:
- `POST /api/v1/auth/login` — verifies an existing user's Argon2id password hash, issues an opaque HttpOnly cookie, and returns a CSRF token.
- `GET /api/v1/auth/me` — returns the authenticated user's basic identity.
- `POST /api/v1/auth/tenant` — validates active membership for the requested company; requires `X-CSRF-Token`.
- `POST /api/v1/auth/logout` — revokes the server-side session; requires `X-CSRF-Token`.

There is deliberately no public signup, password-reset, invitation, or initial administrator bootstrap endpoint. User credentials must be provisioned through a separately reviewed administrative process. Authentication does not imply authorization: operational endpoints must resolve a server-side `TenantContext` and enforce explicit permissions. Do not treat the tenant-selection response as a durable authorization grant.

**Production launch blockers:** MFA for company administrators and platform super-admins, password recovery, deployment-specific CSRF/CORS review, cleanup/retention for expired sessions and rate-limit counters, and a full authorization policy layer are not implemented by this foundation. Shared PostgreSQL account/IP throttling and bounded per-process Argon2 concurrency are included, but production proxy/IP handling and operational thresholds still need review. The API uses the direct ASGI client address and intentionally does not trust arbitrary `X-Forwarded-For`; configure trusted proxy handling at the deployment boundary before relying on per-IP limits. Do not expose production tenant data until these controls and the security release gates in `docs/SECURITY.md` are satisfied.

## Checks

Tests require a PostgreSQL database migrated to head (they fail fast otherwise):

    export DATABASE_URL=postgresql+psycopg://USER:PASSWORD@localhost:5432/DBNAME
    ruff check .
    alembic upgrade head
    alembic check
    pytest

Each test runs in a transaction that is rolled back, so tests can share one database.

## Pricing engine core

`app/pricing/` is a pure calculation package (no database, network, or clock access) implementing the proposed design in `docs/PRICING_ENGINE.md` (ADR-0005): Decimal money with half-up per-line rounding, rule computation types, quantity rounding, timezone/DST-aware time windows, per-charge-code layer resolution, minimum/maximum charges, adjustments, and hashed snapshots with replay verification. Regulatory rate ceilings and tax are intentionally not implemented yet (pending owner decisions D4/D7). Its tests (`tests/pricing/`) need no database.

## Authorization service

`app/authz.py` enforces permissions on top of the tenant schema (no HTTP routes yet; FastAPI wiring follows browser authentication):

- `effective_permissions(db, tenant)` / `require_permission(db, tenant, key)`: company-scoped keys from the member's roles, re-checking that the membership, user, and company are still active. Unknown or platform-scoped keys raise `UnknownPermission`, so typos fail loudly.
- `require_platform_admin(db, user_id)`: platform authority comes only from `platform_admin_assignments`, never from company roles.
- `sync_permission_catalog(db)` and `provision_company_roles(db, company_id=..., actor_user_id=...)`: load `app/permission_catalog.py` and copy role templates into a company (idempotent, audited). The catalog's role templates are **starter defaults** for the project owner to adjust.
- `assign_role` / `remove_role`: same company only; require `company.roles.assign`; **no privilege escalation** (an actor can only grant roles whose permissions they already hold); the last active owner can't be removed; audited.

Functions flush but don't commit, so the caller's transaction commits the change and its audit event together.

## Fleet (dispatch step 1)

`app/fleet.py` with models in `app/fleet_models.py` (migration `0005_dispatch_fleet`): trucks (unit number unique per company, class, body type, winch/dollies/go-jacks/low-clearance capabilities, max tow weight, status) and driver profiles (one per company membership; Florida license class A/B/C/E; which truck classes they can operate; on/off duty). Every function takes a `TenantContext`, requires `fleet.view` / `fleet.manage` (drivers may change only their **own** duty status), returns "not found in this company" for other tenants' rows, and writes audit events. Composite foreign keys make PostgreSQL reject a driver profile pointing at another company's member. New permissions: `fleet.view`, `fleet.manage`, `jobs.view_all` (dispatcher template gains `fleet.view` + `jobs.view_all`).

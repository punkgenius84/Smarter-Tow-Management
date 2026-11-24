# ADR-0004: Tenant Identity Schema and Server-Side Membership Scope

- **Status:** Accepted for foundation implementation
- **Date:** 2026-11-24 (revised the same day after independent review of PR #1)

## Context
The application needs an explicit persistence foundation for companies, users, company memberships, company roles, permissions, platform-admin assignments, and audit events before operational endpoints are introduced.

## Decision
Use SQLAlchemy 2 ORM models and Alembic-managed PostgreSQL migrations. Company membership is unique per user/company pair. Membership status is explicit. Membership validation requires the authenticated user ID and selected company ID to match an active membership of an active user in an active company, and company-scoped query helpers require the resulting validated `TenantContext` rather than a raw company UUID.

## Tenant-consistency rules (enforced in PostgreSQL)
- Roles are company-owned; built-in roles are platform `role_templates` copied at provisioning. Later template changes are **not** pushed to companies automatically; any re-sync must be an explicit, audited administrative action.
- `membership_roles(company_id, membership_id, role_id)` uses composite foreign keys to `company_memberships(id, company_id)` and `roles(id, company_id)`. A role from company B cannot be attached to a membership in company A, whichever `company_id` the writer supplies.
- Permissions carry a `scope`. Company roles and role templates can only reference `company`-scoped permissions (composite FK on `(permission_id, permission_scope)` plus a CHECK that the scope is `company`).
- Membership status and email normalization are CHECK constraints; `audit_events` is append-only via trigger.

## Application helpers
- `load_active_membership(db, user_id=..., company_id=...)` validates membership status, user `is_active`, and company `is_active` in one SQL query, and returns a `TenantContext`.
- `TenantContext` can only be created by that function. `scope_to_company()` requires a `TenantContext`, never a raw company UUID. This is a guard against accidental misuse inside trusted code, not a sandbox against hostile code.
- `scope_to_company()` fails closed (`TenantScopeError`) unless the scoped model or `aliased()` entity is already part of the statement's single FROM/JOIN tree, and verifies the tenant predicate did not add a FROM element. This prevents an unjoined filter from producing a cartesian product that leaks other tenants' rows.

## Security boundary
These helpers are building blocks, not a complete authentication or authorization system. They must only receive an actor ID derived from a verified server-side identity. No public signup, login, session issuance, invitation, or platform-admin API is enabled by this change. Production endpoints require a reviewed authentication/session mechanism, permission checks, tenant-scoped repositories, and audit coverage.

## Consequences
- Identity and tenant ownership have a versioned schema before operational data is introduced.
- Tests run against the PostgreSQL schema produced by `alembic upgrade head` (not `create_all`), in a rolled-back transaction per test. CI runs `alembic check` (types and server defaults compared) and a downgrade/upgrade round-trip before pytest.
- PostgreSQL Row-Level Security remains a defense-in-depth decision for a later reviewed change.
- Platform-admin authority is stored separately from company membership and must never be inferred from a company role.

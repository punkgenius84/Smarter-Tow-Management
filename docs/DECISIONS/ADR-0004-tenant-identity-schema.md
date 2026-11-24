# ADR-0004: Tenant Identity Schema and Server-Side Membership Scope

- **Status:** Accepted for foundation implementation
- **Date:** 2026-11-24

## Context
The application needs an explicit persistence foundation for companies, users, company memberships, company roles, permissions, platform-admin assignments, and audit events before operational endpoints are introduced.

## Decision
Use SQLAlchemy 2 ORM models and Alembic-managed PostgreSQL migrations. Company membership is unique per user/company pair. Membership status is explicit. Company-scoped query helpers require an explicit company UUID, and membership validation requires the authenticated user ID and selected company ID to match an active membership.

## Security boundary
These helpers are building blocks, not a complete authentication or authorization system. They must only receive an actor ID derived from a verified server-side identity. No public signup, login, session issuance, invitation, or platform-admin API is enabled by this change. Production endpoints require a reviewed authentication/session mechanism, permission checks, tenant-scoped repositories, and audit coverage.

## Consequences
- Identity and tenant ownership have a versioned schema before operational data is introduced.
- SQLite tests can exercise basic model behavior; PostgreSQL CI validates the migration against the intended database engine.
- PostgreSQL Row-Level Security remains a defense-in-depth decision for a later reviewed change.
- Platform-admin authority is stored separately from company membership and must never be inferred from a company role.

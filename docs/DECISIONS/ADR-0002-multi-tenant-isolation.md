# ADR-0002: Multi-Tenant Isolation From Day One

- **Status:** Accepted
- **Date:** 2026-11-23

## Context

The platform is intended for one initial towing company and future independent commercial tenants. Retrofitting tenant boundaries after building operational data models would create unnecessary risk.

## Decision

Every tenant-owned record and operation must be scoped to a company from the first implementation. Tenant context is derived from authenticated server-side membership, never trusted from a request body or URL alone. Use application-level authorization and tenant-scoped data access; evaluate PostgreSQL Row-Level Security as defense in depth.

## Required safeguards

- Tenant-aware foreign keys and uniqueness constraints where appropriate.
- Tenant-scoped queries for reads, writes, reports, exports, files, caches, background jobs, and realtime subscriptions.
- Deny-by-default role and permission checks.
- Automated cross-tenant negative tests.
- Audited platform support access.

## Consequences

No feature may bypass tenant context for convenience. Platform-level records must be explicitly distinguished from company-owned records. Schema and service design must preserve these boundaries even before the second tenant is onboarded.

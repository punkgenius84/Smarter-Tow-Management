# Architecture — Smarter Tow Management

**Status:** Proposed baseline; validate before implementation.

## 1. Architecture goals

- Multi-tenant isolation from the first schema and API.
- Clear separation between user interface, domain logic, persistence, and external providers.
- Reliable dispatch and financial workflows.
- Auditable changes and durable history.
- Mobile-responsive driver experience.
- Deployable and testable without requiring every external integration.

## 2. Proposed logical topology

```text
Browser / Mobile Web / PWA
          |
     HTTPS / WAF
          |
   Web Frontend (React + TypeScript)
          |
    Versioned API (FastAPI)
      |       |        |
 Identity  Domain   Integration
 & Access  Services   Adapters
      |       |        |
      +---- PostgreSQL ----+
      |                    |
 Object Storage       Job Queue / Workers
                           |
          Maps / Email / Payments / Clubs /
          Accounting / Telematics / VIN data
```

The diagram is conceptual. It does not describe deployed infrastructure.

## 3. Proposed technology

| Layer | Working proposal | Validation needed |
|---|---|---|
| Web client | React + TypeScript | Component strategy, accessibility, PWA |
| API | Python + FastAPI | Auth, validation, async boundaries |
| Database | PostgreSQL | Tenant strategy, RLS, migrations |
| Background work | Queue + workers | Queue choice, retries, dead-letter handling |
| Realtime | WebSockets or pub/sub | Dispatch update scale and reconnect behavior |
| Files | Private object storage | Retention, encryption, signed access |
| Hosting | Managed cloud | Cost, region, backups, observability |
| Maps | Provider adapter | Licensing, cost, routing and geocoding coverage |

Do not add microservices prematurely. Start with a modular monolith and extract services only when operational or scaling evidence justifies it.

## 4. Application boundaries

Suggested backend modules:
- `identity`: accounts, authentication, sessions, password reset, MFA.
- `tenancy`: companies, memberships, tenant context, entitlements.
- `authorization`: roles, permissions, policy checks.
- `customers`: contacts, accounts, agreements.
- `dispatch`: calls, jobs, assignments, job events.
- `pricing`: schedules, rules, quote calculation, immutable snapshots.
- `drivers`: driver profiles, availability, job actions.
- `fleet`: trucks, equipment, inspections, maintenance.
- `vehicles`: VIN/plate data, provenance, suitability assessments.
- `impounds`: inventory, custody, storage, release.
- `compliance`: notices, deadlines, liens, legal workflow records.
- `auctions`: schedules, results, proceeds.
- `billing`: invoices, payments, credits, statements.
- `reporting`: tenant-scoped projections and exports.
- `integrations`: provider adapters, webhooks, import queues.
- `audit`: append-only security and business audit events.

Suggested API convention: versioned routes under `/api/v1`; consistent pagination, validation errors, request IDs, and idempotency keys for retryable write operations.

## 5. Multi-tenant security model

1. Resolve the authenticated user and active company membership on the server.
2. Build a trusted tenant context for the request.
3. Enforce tenant scope in every service/repository query.
4. Reject cross-tenant object IDs even if guessed or supplied by a client.
5. Scope object storage paths and signed URLs by tenant and authorization.
6. Pass tenant context explicitly to background jobs and verify it on execution.
7. Scope caches, search indexes, exports, analytics, and websocket subscriptions.
8. Test negative access cases for every tenant-owned resource.

Use composite tenant-aware constraints where appropriate (for example, unique external IDs within a tenant). PostgreSQL Row-Level Security is recommended as defense in depth, not as a replacement for application authorization. Define safe connection-pool/session handling before relying on RLS context variables.

## 6. Core domain patterns

### Job lifecycle
Represent the current status plus a durable sequence of job events. Store actor, event type, timestamp, source, and relevant metadata. Status transitions should be validated by a domain service, not arbitrary client writes.

### Pricing
Resolve the applicable schedule and rules at quote time. Store the inputs, rule versions, calculations, line items, taxes, adjustments, and totals in a snapshot. An invoice should reference the accepted quote/snapshot or create a new final snapshot. Later rate changes must not rewrite past records.

### External integrations
Each provider adapter translates external payloads into validated internal commands/events. Preserve provider identifiers and raw payload references where lawful and necessary. Use idempotency keys, duplicate detection, retries with backoff, and a dead-letter/review queue. External data is untrusted input.

### Documents and evidence
Store file metadata and object keys in PostgreSQL; store file bytes in private object storage. Access requires tenant and role checks. Keep hashes, uploader, timestamp, category, and linked entity. Avoid public buckets.

## 7. Reliability and operations

Guiding requirement: **Keep Trucking. Systems may fail. Operations must keep moving.** The full plan (failure-mode matrix, degraded/manual dispatch, redundancy options, RPO/RTO targets, runbooks, drills and phases) is in [`RELIABILITY.md`](RELIABILITY.md); the proposed production baseline is [ADR-0009](DECISIONS/ADR-0009-deployment-and-recovery-baseline.md). **Nothing operational is deployed yet; hosting is undecided.**

| Item | Status |
| --- | --- |
| Idempotent dispatch and invoice writes; optimistic versions; append-only job/audit events; immutable pricing snapshots | Implemented |
| Stateless API (sessions, CSRF, rate limits in PostgreSQL), so it can run as several instances | Implemented |
| Controlled migrations (single head; CI upgrade/parity/downgrade/re-upgrade; separate migrator and runtime roles) | Implemented |
| Liveness endpoint `/api/v1/health` (process only) | Implemented |
| Readiness check (database + migration head), request IDs, redacted structured JSON logs (`docs/OPERATIONS.md`) | Implemented (issue #55); not deployed |
| Metrics, alerting, log shipping/retention | Planned |
| Paper back-entry: call `received_at` + unique run-sheet `paper_ref` (ADR-0010); printable run sheet and runbook | Implemented (issue #55) |
| Separate dev/staging/production; ≥2 app instances in ≥2 zones; managed PostgreSQL synchronous standby + PITR; independent off-account backups | Planned, not deployed |
| Outbox/queue with idempotent workers and dead-letter; graceful degradation for maps/email/payments/storage | Planned (none of those integrations exist yet) |
| Backup verification and restore/failover drills | Planned; **nothing tested yet** |

Rules that apply now: no external dependency may prevent a dispatcher from saving a valid manual job; new write endpoints need an idempotency key or natural idempotency; schema changes follow expand → migrate → contract so a deploy can roll back without a down-migration.

## 8. Initial repository structure

```text
frontend/
  src/
    app/
    components/
    features/
    services/
    styles/
backend/
  app/
    api/
    core/
    models/
    schemas/
    services/
    integrations/
    workers/
migrations/
tests/
  unit/
  integration/
  e2e/
docs/
  DECISIONS/
infrastructure/
scripts/
.github/
  workflows/
```

This is a target structure. Create directories as their first implementation requires them; avoid empty scaffolding with no purpose.

## 9. Architecture decision records

Record significant choices in `docs/DECISIONS/` with context, options, decision, consequences, security impact, and date. Initial ADRs should cover:
- Modular monolith and selected stack.
- Tenant isolation strategy.
- Authentication and session strategy.
- Pricing rule evaluation and snapshot format.
- File storage and retention.
- Background queue and idempotency.
- Deployment and backup model (proposed: ADR-0009).

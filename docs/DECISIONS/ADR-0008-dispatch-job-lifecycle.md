# ADR-0008: Dispatch Job Lifecycle, History, and Concurrency

- **Status:** Proposed; owner decisions DD1–DD5 recorded 2026-11-25 (`docs/DISPATCH.md` §10). Awaiting review/merge.
- **Date:** 2026-11-25
- **Author:** Claude

## Context
Milestone 2 needs a job to move from intake to completion with a correct, explainable record, during busy periods and with drivers on unreliable mobile connections. `PROJECT_CONTEXT.md` §5.1 suggests a configurable lifecycle and requires that not every service type pass through every step.

## Decision
1. **Explicit server-side state machine** with per-service-type profiles (tow vs roadside), terminal states (`COMPLETED`, `CANCELLED`, `UNABLE_TO_SERVICE`), and `ON_HOLD` returning to the prior state. Transition rules live in one pure function with table-driven tests.
2. **Append-only `job_events`** (trigger-enforced, like `audit_events`) records every status change, assignment, and correction. Corrections never rewrite history.
3. **Optimistic locking** (`jobs.version`) → `409 Conflict` on stale writes. **Assignments are `queued`/`active`/`ended`.** Partial unique indexes allow one `active` per job, **per truck** and per driver. Activation happens in one transaction under row locks, with two-connection tests including two jobs racing for one truck. **Idempotency keys** are unique per company and store a canonical request hash: a matching replay returns the original result, and reuse with a different payload is `409`.
4. **Object-level authorization:** drivers act only on jobs where they are the current assignee; dispatcher-wide visibility via a new `jobs.view_all` permission; on-behalf actions require a reason.
5. **Suitability is computed and shown** (suitable / unsuitable / unknown with reasons); overriding requires a reason and is audited. Vehicle specs come later from vehicle intelligence with source and confidence.
6. **Tenant consistency by composite FKs** across jobs, customers, drivers, trucks, and assignments.
7. **Tenant context per request:** session → candidate company → `load_active_membership` → `TenantContext` → permission → object scope, plus CSRF on mutations. A client company ID never grants authority; RLS tenant settings are transaction-local (ADR-0007).

## Consequences
- Predictable, testable dispatch behavior; a full timeline for disputes and compliance.
- More tables and an explicit transition API instead of free-form status edits.
- Mobile clients must generate idempotency keys and handle 409 conflicts.

## Security impact
All records are tenant-owned with composite FKs. Driver access is object-scoped. Overrides and post-terminal corrections are audited. No legal deadlines or fees are encoded.

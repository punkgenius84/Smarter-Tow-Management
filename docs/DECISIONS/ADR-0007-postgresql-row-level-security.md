# ADR-0007: PostgreSQL Row-Level Security as Tenant-Isolation Defense in Depth

- **Status:** Proposed. **Phase 1 approved by the owner 2026-11-25 and implemented in PR #12** (separate `stm_migrator` / `stm_app` roles; CI runs the suite as `stm_app`). Phases 2–3 still need approval.
- **Date:** 2026-11-25
- **Author:** Claude
- **Related:** ADR-0002 (multi-tenant isolation), ADR-0004 (tenant identity schema), `docs/SECURITY.md` ("RLS may be used … after connection-pool and transaction-context behavior is carefully designed and tested")

## Context

Tenant isolation is currently enforced in two layers:

1. **Application:** `TenantContext` (only constructible by `load_active_membership`), `scope_to_company()` (fails closed if the scoped model isn't in the statement), and the authorization service.
2. **Database constraints:** composite foreign keys reject cross-company links (e.g. `membership_roles` → `roles(id, company_id)`).

Neither layer stops a future query that simply **forgets** to call `scope_to_company()`. RLS would make PostgreSQL itself filter every read and write on tenant-owned tables to the current company, so one missing `WHERE` clause can't leak another company's data.

## Evidence (local spike, PostgreSQL 16, real migrated schema at `main` @ `5ea0d0e`)

Reproducible with `docs/spikes/rls_setup.sql` + `docs/spikes/rls_spike.py`. **13 of 13 expectations were confirmed:**

| # | Behavior | Result | Consequence |
|---|---|---|---|
| 1 | Table **owner** with RLS enabled (no `FORCE`) | sees all 20,002 rows | **RLS is silently inert if the app connects as the owner.** Today the app and CI both connect as the migration/owner role. |
| 2 | **Superuser** | sees everything, even with `FORCE` | CI's `POSTGRES_USER` is a superuser; RLS tests run as it would pass vacuously. |
| 3 | Non-owner app role, **no tenant set** | 0 rows | Fails closed. |
| 4 | App role, tenant A set | only A's rows | Works. |
| 5 | Insert with B's `company_id` while tenant = A | `new row violates row-level security policy` | `WITH CHECK` blocks cross-tenant writes. |
| 6 | Update B's rows while tenant = A | 0 rows affected | Other tenants' rows are invisible to writes. |
| 7 | **Session-level** `set_config(..., false)` on a pooled connection | **the next request saw tenant A's rows without setting a tenant** | **Session-level settings leak across pooled requests. Forbidden.** |
| 8 | **Transaction-local** `set_config(..., true)` / `SET LOCAL` | the next request saw 0 rows | Safe with connection pooling. |
| 9 | Membership lookup before a tenant is chosen | works only with a "self" policy (`user_id = app.user_id`) | `company_memberships` needs a tenant-**or**-self policy. |
| 10 | Composite FK under RLS | still raises `ForeignKeyViolation` | FK checks run as the owner; existing defenses keep working. |
| 11 | Global unique (`companies.slug`) | `UniqueViolation` reveals another company's slug | An existence oracle. Fine for slugs; never put a global unique on PII. |
| 12 | Query plan with RLS predicate (20k rows) | `Index Scan using ix_roles_company_id` | No meaningful overhead with `company_id` indexes. |
| 13 | `FORCE ROW LEVEL SECURITY` | owner also filtered (0 rows) | If forced, migrations/maintenance need a separate bypass role. |

## Decision (proposed)

Adopt RLS in **three phases**, each a separate owner-approved PR with tests.

### Phase 1: separate database roles (do this regardless of RLS) — *approved; PR #12*
- `stm_migrator`: owns the schema; used only by Alembic and controlled maintenance.
- `stm_app`: the runtime role; `NOSUPERUSER NOBYPASSRLS`, not an owner; DML grants only (`SELECT/INSERT/UPDATE/DELETE`), and **no** `UPDATE/DELETE/TRUNCATE` on `audit_events` (also strengthens the existing append-only trigger).
- CI creates both roles; migrations run as `stm_migrator`; pytest connects as `stm_app`. Without this, every RLS test passes vacuously (rows 1–2).

### Phase 2: tenant context per transaction
- A SQLAlchemy `after_begin` session event sets `set_config('app.company_id', …, true)` and `set_config('app.user_id', …, true)` from the request's `TenantContext` / authenticated user. **Transaction-local only** (row 7 shows why); a static test greps for session-level `SET` / `set_config(..., false)`.
- No tenant set means PostgreSQL returns nothing, so code that forgets tenant context fails closed instead of leaking.

### Phase 3: enable RLS + `FORCE` on tenant-owned tables
- Tables with `company_id`: `roles`, `membership_roles`, `company_memberships` (tenant-or-self read policy; tenant-only `WITH CHECK`), `audit_events` (company rows by tenant; `company_id IS NULL` platform rows only via the platform path), and every future tenant table (dispatch, pricing schedules, snapshots, impound, …). New tenant tables must ship with a policy, enforced by a test that lists tables with a `company_id` column and asserts RLS + `FORCE` are on.
- **Not RLS'd (global by design):** `companies`, `users`, `permissions`, `role_templates`, `role_template_permissions`, `platform_admin_assignments`, `user_sessions`, `auth_rate_limits`. These are guarded by the application and authorization layers.
- `role_permissions` has no `company_id`. It's protected through `roles` (a policy using `EXISTS` on the parent role) or by adding `company_id` with a composite FK. Decide in the Phase 3 PR.
- Platform-admin and support access, background jobs, and cross-tenant reporting use a distinct `stm_platform` role with `BYPASSRLS`, only behind `require_platform_admin` plus audit events. The normal app role never gets `BYPASSRLS`.

## Consequences

- **Benefit:** a forgotten tenant filter becomes "no rows," not a cross-company leak; writes into another tenant are rejected by the database.
- **Costs:** role and grant management in migrations and CI; a session event that must stay correct; policies for every new tenant table (enforced by a test); platform tooling must deliberately use the bypass role.
- **Not a replacement** for `TenantContext`, `scope_to_company()`, or permission checks (ADR-0002). RLS is the backstop.
- **Risks to manage:** superuser or owner connections silently disabling RLS (mitigated by Phase 1 plus a startup check that the runtime role isn't an owner, superuser, or `BYPASSRLS`); session-level settings leaking (mitigated by transaction-local settings plus a test); global unique constraints as existence oracles (design guideline).

## Open questions for the owner
1. Approve Phase 1 (separate DB roles) now? It's recommended even if RLS waits.
2. Approve the phased RLS plan, or defer RLS until after the dispatch MVP?
3. Who implements: Claude, ChatGPT, or split (e.g. one implements, the other independently verifies)?

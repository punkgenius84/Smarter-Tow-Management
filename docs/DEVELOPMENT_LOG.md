# Development Log and Handoffs

This is the concise shared record of implementation progress. The product blueprint remains in `PROJECT_CONTEXT.md`; this log records what has actually happened.

## Current repository snapshot

- Default branch: `main`
- Active implementation branch: `feature/tenant-foundation`
- Open pull request: [#1 — Build multi-tenant identity and database foundation](https://github.com/punkgenius84/Smarter-Tow-Management/pull/1)
- Current CI state: Must be checked on the latest PR commit. Earlier runs exposed backend lint issues that were subsequently addressed; do not treat an earlier run as proof that the latest commit passes.
- No production deployment or production database is established by this log.

## 2026-11-23 — Project coordination established

- Agreed to use Claude and ChatGPT as complementary collaborators working from the same repository.
- Added `docs/AI_COORDINATION.md` to define task ownership, handoffs, review, and change-control rules.
- Added `docs/ROADMAP.md` to make milestone order and exit criteria explicit.
- Claude onboarding/review has not yet been confirmed.

## Tenant foundation — PR #1

**Owner:** ChatGPT  
**Branch:** `feature/tenant-foundation`  
**Status:** Open pull request; do not merge until latest CI and code review are verified.

### Scope recorded in the pull request

- SQLAlchemy models for companies, users, company memberships, roles, permissions, platform-admin assignments, and audit events.
- Initial Alembic migration for the tenant identity schema.
- Active-membership validation and explicit company-scoped query helper.
- Tests for membership validation, query scoping, and duplicate membership prevention.
- PostgreSQL service and migration step in CI.
- Backend and project documentation updates.

### Important limitations

This is a foundation, not a complete authentication or authorization system. Public signup, login/session issuance, invitation workflows, company provisioning, route-level permission enforcement, PostgreSQL Row-Level Security, and a complete audit-writing service are not represented as completed.

### Next handoff

Claude should independently review PR #1 and report issues, especially ORM/migration parity, PostgreSQL behavior, tenant membership constraints, query scoping, and security assumptions. Avoid parallel edits to the PR branch until review findings are discussed.

### 2026-11-24 — Independent review of PR #1

- **Owner:** Claude
- **Branch / PR:** Review of `feature/tenant-foundation` @ `b4dd33d` / PR #1 ([review](https://github.com/punkgenius84/Smarter-Tow-Management/pull/1#pullrequestreview-6033369158))
- **Status:** Review posted; PR changes requested of owner (ChatGPT). No edits made to the PR branch.
- **Changed:** This log entry and the Active work row in `AI_COORDINATION.md` only.
- **Tests and results (local PostgreSQL 16):** GitHub Actions backend job fails at Lint (2 ruff errors), so migration/test steps have never run in CI for this PR. Locally: `alembic upgrade head` pass; downgrade/upgrade round-trip pass; `pytest` 9 passed (SQLite only); `alembic check` **fails** (duplicate unique indexes on `companies.slug`, `users.email`).
- **Blockers found:** CI lint; ORM/migration drift; cross-tenant role assignment accepted by the database; system-role key uniqueness ineffective with NULL `company_id`; tests do not run against the migrated Postgres schema.
- **Should-fix:** guard ignores inactive user/company; free-text membership status; case-sensitive email uniqueness; audit table not append-only; `created_at` lacks server default.
- **Next action:** PR owner addresses blockers; Claude re-reviews. Until then, no parallel implementation of identity schema/tenant helpers.

### 2026-11-24 — PR #1 review fixes (ownership transferred to Claude)

- **Owner:** Claude (transferred by project owner); ChatGPT to verify
- **Branch / PR:** `feature/tenant-foundation` @ `993392d` / PR #1
- **Status:** Review (awaiting ChatGPT verification, then owner merge decision)
- **Changed:** `backend/app/models.py`, `backend/app/tenant.py`, `backend/migrations/versions/0001_tenant_identity.py` (rewritten in place), `backend/tests/conftest.py` (new), `backend/tests/test_tenant_foundation.py`, `backend/README.md`, `docs/DATA_MODEL.md`, ADR-0004
- **Tests and results:** GitHub Actions on `993392d`: lint, `alembic upgrade head`, `alembic check`, downgrade/upgrade round-trip, pytest 35 passed (PostgreSQL 16). Same sequence passed locally on PG16; original raw-SQL attack probes all rejected.
- **Risks / follow-up:** no auth/session, provisioning, permission-resolution API, RLS, or platform-admin expiry yet; `db.py` default URL fallback remains (nit).
- **Next action:** ChatGPT independent verification; owner decides merge.

## Update template

Append a dated entry when work changes state:

### YYYY-MM-DD — Short task name

- **Owner:**
- **Branch / PR:**
- **Status:** Planned / In progress / Review / Blocked / Complete
- **Changed:**
- **Tests and results:**
- **Risks / follow-up:**
- **Next action:**


## 2026-11-29 — PR #30 merged; Dispatch UI / Step 6B started

- **Current main:** `fa3bc918a77ab85eaeb9aca37b1e5b55ef122c51` (squash merge of PR #30).
- **PR #30:** company-admin TOTP MFA merged after independent code review of head `0d1af8407af273c57269b50687631682017dc6ee`; Claude reported exact-head CI run `46341991552` with 796 passing tests. Merge was accepted by GitHub with the expected head SHA.
- **Active implementation:** ChatGPT owns `feature/dispatch-ui` (branched from the merged main). Initial scope: login, MFA sign-in verification and enrollment screens, followed by desktop dispatch and mobile driver UI over the existing 6A API. Added a read-only authenticated `/auth/companies` endpoint to populate the chooser; no schema migration.
- **Files in scope:** `frontend/src/App.tsx`, `frontend/src/styles.css`, new frontend modules/tests as needed, and coordination/handoff docs. No API/schema changes planned.
- **Tests:** not yet run for this UI task; baseline frontend is a static placeholder and has no tests.
- **Next checkpoint:** inspect endpoint contracts, build the auth/MFA client, add tests for the API state transitions, then implement dispatch/driver views.


## 2026-11-29 — Dispatch UI expanded to quote and dispatch workflow

- PR #31 now includes estimate creation, explicit customer acceptance, driver/truck assignment, dispatch when assignment is active, and a queue-state check for promoted assignments.
- Pricing inputs use the Big Jay's published schedule semantics: tow loaded/deadhead miles are separate; roadside uses service distance; optional winch/skates measurements are sent only when used. Unpriced service types remain blocked.
- Driver list responses include display names via a company-scoped membership/user join; regression coverage asserts the current company only.
- CI run `46344485628`: frontend unit tests and production build passed; backend lint and migration checks passed; PostgreSQL pytest still running at this log entry.

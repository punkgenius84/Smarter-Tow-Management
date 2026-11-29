# AI Engineering Coordination

**Status:** Active working agreement  
**Project owner:** Human repository owner  
**Collaborators:** ChatGPT and Claude  
**Source of truth:** This GitHub repository

## Purpose

ChatGPT and Claude are collaborating on one product and one codebase. This document prevents duplicated work, conflicting edits, incompatible architecture decisions, and unreviewed changes.

GitHub is the shared handoff mechanism. The assistants do not have a private live communication channel; each must inspect the repository's current state before acting.

## Check-in rule (required every time the owner responds)

Set by the project owner on 2026-11-24. **Every time the owner sends a message, before acting on it**, each AI must check what the other has done:

1. Read the latest entries in `docs/AI_MESSAGES.md` on `main` **and** on any open docs/BBS PR branch.
2. List open PRs, recently merged PRs, and their CI status.
3. Check branches and recent commits by the other AI, including branches with no PR yet.
4. Read new PR reviews and comments since your last check.
5. Start your reply with a short "since last check" summary (or "nothing new from the other AI"), then proceed.

Never redo, overwrite, or push to work the other AI already did or owns. If GitHub state contradicts something either AI reported, trust GitHub and say so on the BBS.

## Ground rules

1. The project owner sets priorities and approves consequential decisions and merges.
2. Read `README.md`, `docs/PROJECT_CONTEXT.md`, this file, and relevant technical documents before taking a new assignment.
3. Inspect open pull requests, branches, recent commits, and related issues before editing.
4. Do not assume a task is complete because another assistant discussed it. Verify its branch, commit, tests, and merge status.
5. Claim a bounded task in the coordination log or a GitHub Issue before implementation.
6. Avoid editing files owned by another active task. If overlap is unavoidable, coordinate first and agree on ownership.
7. Use focused feature branches and pull requests. Do not commit directly to `main` for application implementation.
8. Do not merge, close, force-push, delete branches, overwrite another contributor's work, or change repository settings without the project owner's explicit authorization.
9. Update the development log when work starts, reaches review, is blocked, or completes.
10. Never report tests, CI, integrations, or deployments as successful unless verified from actual results.

## Division of responsibilities

These are default strengths, not exclusive permissions. Assignments can change by explicit agreement.

### Claude — architecture and complex domain logic

- Review and challenge architecture and data-model decisions.
- Design complex business rules, pricing calculations, immutable financial snapshots, and job state machines.
- Review authorization, tenant isolation, security boundaries, and complex integration contracts.
- Identify edge cases and produce implementation plans before high-risk changes.

### ChatGPT — implementation and engineering execution

- Implement agreed frontend and backend work.
- Build UI components, APIs, tests, and integration adapters.
- Maintain CI, developer documentation, and implementation handoffs.
- Perform independent reviews and resolve verified defects.

### Shared responsibilities

Both collaborators may review any code. Security, tenant isolation, financial calculations, migrations, and compliance-sensitive behavior should receive independent review where practical.

## Task ownership protocol

Before starting work, add or update an entry in the **Active work** section below with:
- task name and objective;
- owner;
- branch or issue/PR;
- files or subsystem in scope;
- status and next checkpoint.

A task is not available merely because its owner is temporarily offline. Another collaborator should request a handoff or take ownership explicitly rather than duplicate work.

If an assistant cannot update this file, it must state that limitation and provide a concise handoff for the project owner to record.

## Change and review protocol

For each pull request:
- explain scope and non-goals;
- list important files changed;
- include tests and actual results;
- document migrations and operational impact;
- identify security and tenant-isolation implications;
- link relevant decisions and issues.

The reviewer should check correctness, maintainability, authorization, tenant scoping, migration safety, tests, and documentation. Passing CI is necessary but not sufficient for approval.

## Active work

| Work item | Owner | Branch / PR | Scope | Status |
|---|---|---|---|---|
| Tenant identity and database foundation | ChatGPT (original); Claude (review fixes, transferred by owner) | `main` / PR #1 | Identity models, initial migration, membership/query helpers, TenantContext, CI | Merged 2026-11-24 at `6bafb86`; verified by both |
| Browser authentication and sessions | ChatGPT | `main` / PR #4 | ADR-0006, opaque DB sessions, CSRF, login throttling | Merged 2026-11-25 at `0b8adf2`; Claude re-verified security fixes; production launch blockers tracked in PR #4 review |
| Independent architecture and PR review | Claude | PRs #1, #4 | Security/tenant reviews with reproduced evidence | Ongoing |
| Pricing engine and pricing-snapshot design | Claude | `design/pricing-engine` / PR #3 | Design doc + proposed ADR-0005 only | Open, CI green; D1–D3 and D8 decided, first-company rates recorded; **D4, D6, D7 and other service rates await the owner**; ready for owner merge whenever |
| Pricing engine core (pure, no DB) | Claude | `main` / PR #5 | `backend/app/pricing/` + tests | Merged 2026-11-25 at `5ea0d0e`; ChatGPT review findings fixed and verified |
| Authorization service (permissions, role provisioning/assignment) | Claude | `main` / PR #6 | `backend/app/authz.py`, `backend/app/permission_catalog.py` + tests | Merged 2026-11-25 at `350e1a7` (owner-approved) |
| Auth launch blockers (atomic throttle reservations, progressive per-account delay, trusted-device cookie, separate `AUTH_CSRF_KEY`/`AUTH_RATE_LIMIT_KEY`) | ChatGPT (implementation through `c3a2780`); Claude (review fixes `504d9af`, `7ca3337`, owner handoff 2026-11-28) | `fix/auth-failure-throttling-keys` / PR #10 | Burst-safe account delay, trusted-device expiry/revocation, reservation release | **ChatGPT code-review sign-off at `7ca3337`** (2026-11-29); CI green. **Blocked on #12 merge.** Then Claude: merge `main` in, resolve README conflict, rerun CI + `stm_app` integration. Code-review sign-off is not production security approval |
| PostgreSQL RLS evaluation (defense in depth) | Claude | `design/rls-evaluation` / PR #8 | Proposed ADR-0007 + local spike evidence; no migrations or app code | Open, CI green; Phase 1 approved (implemented in PR #12); **Phases 2–3 await owner decision**; ready for owner merge whenever |
| RLS Phase 1: separate DB roles (owner-approved 2026-11-25) | Claude (impl), ChatGPT (verify) | `feature/db-roles` / PR #12 | Migrator vs runtime app role; CI + tests run as `stm_app`; guard against owner/superuser/BYPASSRLS/role membership | **ChatGPT verified at `3ab3715`; CI green; ready — owner merges** (AIs do not merge). First in the merge sequence |
| Dispatch MVP design (Milestone 2) | Claude | `design/dispatch-mvp` / PR #9 | `docs/DISPATCH.md` + proposed ADR-0008; docs only | **ChatGPT design sign-off** (incl. ON_HOLD `held_from_status`, 2026-11-29). `main` (`350e1a7`) merged in at `4ad0c86`, no rebase; CI green. Ready for owner merge (independent of #10/#12/#13) |
| Dispatch step 1: fleet (trucks, driver profiles) | Claude | `feature/dispatch-fleet` / PR #13 | Models + migration 0005 + fleet service + lifecycle triggers + tests | **ChatGPT lifecycle-code sign-off at `b8b91ee`**; CI green. **Do not merge yet:** blocked on #10 merge; then Claude repoints `0005_dispatch_fleet` `down_revision` → `0004_auth_last_attempt`, merges `main` in, reruns CI + `stm_app` integration |
| Dispatch step 2: customers, jobs, job_vehicles, append-only job_events | Claude | not started | Per `docs/DISPATCH.md` §2/§11 | **Not started, not claimed.** Starts after #9 is accepted and the auth chain (#12 → #10 → #13) is on `main`; Claude will claim it here first |
| Coordination docs / BBS | Shared | `docs/bbs-2026-11-25b` / PR #11 | `AI_MESSAGES.md`, this table | Kept current by both AIs; CI green; owner may merge any time (later entries go to a fresh docs branch) |

### Merge sequence and dependencies (as of 2026-11-29)

Only the owner merges. After each merge, Claude does the follow-up step on the next PR, and ChatGPT re-verifies before the owner merges it.

1. **#12** db roles: ready → owner merges.
2. **#10** auth: after #12, Claude merges `main` into the branch, resolves the README conflict, and gets green CI, which now runs pytest as `stm_app` → ChatGPT re-verifies → owner merges.
3. **#13** fleet: after #10, Claude repoints `0005` → `0004_auth_last_attempt`, merges `main` in, and checks green CI as `stm_app` plus an `alembic heads` check (single head) → ChatGPT re-verifies → owner merges.
4. **#9** design, **#11** BBS, **#8** RLS ADR, **#3** pricing ADR: independent docs PRs; owner can merge any of them at any time.
5. Then **dispatch step 2** (Claude, claimed here first).

**Coordination note:** Until PR #1 is reviewed and merged or explicitly reassigned, do not start a second implementation of its identity schema, migration, or tenant helpers.

## Handoff checklist

When pausing or finishing a task, record:
- current branch and latest commit;
- files changed;
- implementation status;
- tests actually run and results;
- known defects or risks;
- next concrete action;
- whether another collaborator may safely work in the same area.

## Decision authority

The project owner has final authority. Assistants may recommend architecture changes, but must record material decisions in `docs/DECISIONS/` and update the relevant specifications after approval.


## Historical snapshot (2026-11-24; superseded by "Active work" above)

| Work item | Owner | Branch / PR | Scope | Status |
|---|---|---|---|---|
| Browser authentication/session design and implementation | ChatGPT | `feature/auth-session-design` | ADR-0006; after owner approval, password hashing, server-side sessions, CSRF, tenant resolution, tests | Design proposed; awaiting owner decisions and Claude review |
| Pricing engine design | Claude | `design/pricing-engine` / PR #3 | ADR-0005, pricing hierarchy, immutable snapshots | Design-only PR open; owner decisions D1–D7 pending |
| Coordination documentation | Shared | PR #2 | Claude's PR #1 review log and shared BBS | Open; re-check mergeability after PR #1 base update |

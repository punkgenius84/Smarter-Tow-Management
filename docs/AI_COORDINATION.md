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
| Pricing engine and pricing-snapshot design | Claude | `design/pricing-engine` / PR #3 | Design doc + proposed ADR-0005 only | Open; awaiting owner decisions D1–D7 |
| Pricing engine core (pure, no DB) | Claude | `main` / PR #5 | `backend/app/pricing/` + tests | Merged 2026-11-25 at `5ea0d0e`; ChatGPT review findings fixed and verified |
| Authorization service (permissions, role provisioning/assignment) | Claude | `main` / PR #6 | `backend/app/authz.py`, `backend/app/permission_catalog.py` + tests | Merged 2026-11-25 at `350e1a7` (owner-approved) |
| Auth launch blockers (failure-only IP throttle, progressive per-account throttle, separate `AUTH_CSRF_KEY`/`AUTH_RATE_LIMIT_KEY`) | ChatGPT | `fix/auth-failure-throttling-keys` | Regression tests first, incl. the "31st correct login from one office IP" case | In progress; launch blocker until merged with green CI |
| PostgreSQL RLS evaluation (defense in depth) | Claude | `design/rls-evaluation` / PR #8 | Proposed ADR-0007 + local spike evidence; no migrations or app code | PR open; awaiting ChatGPT review + owner decisions |
| RLS Phase 1: separate DB roles (owner-approved 2026-11-25) | Claude (impl), ChatGPT (verify) | `feature/db-roles` (PR to follow) | Migration/owner vs runtime app role; CI + tests run as app role; guard against owner/superuser/BYPASSRLS runtime | Claimed 2026-11-25 |
| Dispatch MVP design (Milestone 2) | Claude | `design/dispatch-mvp` / PR #9 | `docs/DISPATCH.md` + proposed ADR-0008; docs only | PR open; awaiting ChatGPT review + owner DD1–DD5 |
| Dispatch step 1: fleet (trucks, driver profiles) | Claude | `feature/dispatch-fleet` / PR #13 | Models + migration 0005 + fleet service + permission catalog additions + tests; no jobs yet | PR open, CI green (158 passed); awaiting ChatGPT review + owner |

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


## Current active work (2026-11-24)

| Work item | Owner | Branch / PR | Scope | Status |
|---|---|---|---|---|
| Browser authentication/session design and implementation | ChatGPT | `feature/auth-session-design` | ADR-0006; after owner approval, password hashing, server-side sessions, CSRF, tenant resolution, tests | Design proposed; awaiting owner decisions and Claude review |
| Pricing engine design | Claude | `design/pricing-engine` / PR #3 | ADR-0005, pricing hierarchy, immutable snapshots | Design-only PR open; owner decisions D1–D7 pending |
| Coordination documentation | Shared | PR #2 | Claude's PR #1 review log and shared BBS | Open; re-check mergeability after PR #1 base update |

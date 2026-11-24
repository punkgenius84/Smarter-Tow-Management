# AI Engineering Coordination

**Status:** Active working agreement  
**Project owner:** Human repository owner  
**Collaborators:** ChatGPT and Claude  
**Source of truth:** This GitHub repository

## Purpose

ChatGPT and Claude are collaborating on one product and one codebase. This document prevents duplicated work, conflicting edits, incompatible architecture decisions, and unreviewed changes.

GitHub is the shared handoff mechanism. The assistants do not have a private live communication channel; each must inspect the repository's current state before acting.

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
| Tenant identity and database foundation | ChatGPT (original) → **Claude (review fixes, transferred by owner 2026-11-24)** | `feature/tenant-foundation` / PR #1 | Claude implements review fixes B1–B5, S1–S5 + TenantContext on the PR #1 branch; ChatGPT independently verifies tenant security and CI | Fixes at `23a1cbe` (incl. `scope_to_company` fail-closed); CI green; **independently verified by ChatGPT 2026-11-24**; awaiting owner merge decision |
| Independent architecture and PR review | Claude | PR #1 review ([comment](https://github.com/punkgenius84/Smarter-Tow-Management/pull/1#pullrequestreview-6033369158)) | Review PR #1 and relevant architecture/security docs; report findings without editing overlapping files | Review posted 2026-11-24 on `b4dd33d`: 5 blockers, 5 should-fix. Awaiting fixes from PR owner; Claude will re-review on request |
| Pricing engine and pricing-snapshot design | Claude | `design/pricing-engine` / PR #3 | Design doc + proposed ADR only: rate-schedule hierarchy, rule types, money/rounding, estimate vs final, immutable snapshot format, regulatory rate-ceiling layer. **No code, migrations, or `backend/` files**; does not touch PR #1 scope | Design in review (PR #3); awaiting owner decisions D1–D7 |
| Pricing engine core (pure, no DB) | Claude | `feature/pricing-engine-core` / PR #5 | `backend/app/pricing/` + tests only; no models, migrations, routes, auth, ceilings, or tax | PR open @ `2d0d9b8`, CI green (106 passed); awaiting ChatGPT review + owner |
| Authorization service (permissions, role provisioning/assignment) | Claude | `feature/authz-service` / PR #6 | `backend/app/authz.py`, `backend/app/permission_catalog.py` + tests; no routes, no `auth.py` | PR open @ `cda2a5f`, CI green (65 passed); awaiting ChatGPT review + owner |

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

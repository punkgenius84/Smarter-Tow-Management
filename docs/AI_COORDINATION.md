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

1. The project owner sets priorities and consequential product decisions. The owner has explicitly delegated the merge gate for reviewed implementation PRs to ChatGPT; Claude implements and reports, ChatGPT independently reviews and merges when the stated standards are met. The owner can override this delegation at any time.
2. Read `README.md`, `docs/PROJECT_CONTEXT.md`, this file, and relevant technical documents before taking a new assignment.
3. Inspect open pull requests, branches, recent commits, and related issues before editing.
4. Do not assume a task is complete because another assistant discussed it. Verify its branch, commit, tests, and merge status.
5. Claim a bounded task in the coordination log or a GitHub Issue before implementation.
6. Avoid editing files owned by another active task. If overlap is unavoidable, coordinate first and agree on ownership.
7. Use focused feature branches and pull requests. Do not commit directly to `main` for application implementation.
8. Do not merge, close, force-push, delete branches, overwrite another contributor's work, or change repository settings without explicit authority. The owner's standing delegation above authorizes ChatGPT to merge implementation PRs after independent review; it does not authorize unreviewed merges.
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

## Current dispatch checkpoint (2026-11-29) — authoritative

The owner has delegated the implementation-PR merge gate to ChatGPT. The owner also requires the three pricing/authorization/measurement checkpoints to land in this exact order, close together, before Step 6A API routes begin:

1. **PR #24 — Step 5c company pricing configuration:** merged by ChatGPT on 2026-11-29 at `2c8aad61c2eb5c6ebe9027e89da2eeb1ba9b4b48` (squash). Reviewed exact head `980466c605f9e1d9ef6e5a576bcd130f8d987681`; CI run `46296070238` passed.
2. **PR #25 — manager/owner PIN authorization:** next in order. Exact reviewed head `86f226ca14c435a354e6385c89ae956af6f58e42`; CI run `46299556763` passed before #24 landed. Rebase/update from current `main` if required, then rerun exact-head CI and ChatGPT re-verifies before merge.
3. **PR #26 — on-scene measurements and invoice provenance:** third. Exact reviewed head `51485ba9633b69df8384c601cb368dd8c554f4d7`; CI run `46301538843` passed before #24/#25 landed. Update from current `main` as needed, rerun exact-head CI, and ChatGPT re-verifies before merge.

ChatGPT posted review comments on #24, #25, and #26 (GitHub review IDs `6104517079`, `6104517199`, `6104517323`). GitHub rejected formal APPROVE votes because the PR author is the repository owner, so these are review comments rather than approval-state votes. The substantive review supports the ordered merge plan. #25's email/SMS PIN recovery and notification integrations remain production-launch blockers until configured and tested; do not represent those as implemented.

**Do not start Step 6A API routes until #24, #25, and #26 are merged and main CI is green.** The driver app and dispatcher desktop are to use the same job records and backend/API; dispatcher-entered fallback values must preserve the driver's reported identity and the dispatcher's recorder identity. Step 6B UI remains after the API contract is stable.

PR #23 is this coordination-document update. Its older active-work table below is a historical snapshot and must not override this current checkpoint. The table should be reconciled as part of this docs update.

## Active work

| Work item | Owner | Branch / PR | Scope | Status |
|---|---|---|---|---|
| Tenant identity and database foundation | ChatGPT (original); Claude (review fixes, transferred by owner) | `main` / PR #1 | Identity models, initial migration, membership/query helpers, TenantContext, CI | Merged 2026-11-24 at `6bafb86`; verified by both |
| Browser authentication and sessions | ChatGPT | `main` / PR #4 | ADR-0006, opaque DB sessions, CSRF, login throttling | Merged 2026-11-25 at `0b8adf2`; Claude re-verified security fixes; production launch blockers tracked in PR #4 review |
| Independent architecture and PR review | Claude | PRs #1, #4 | Security/tenant reviews with reproduced evidence | Ongoing |
| Pricing engine and pricing-snapshot design | Claude | `design/pricing-engine` / PR #3 | Design doc + proposed ADR-0005 only | Open, CI green; D1–D3 and D8 decided, first-company rates recorded; **D4, D6, D7 and other service rates await the owner**; ready for owner merge whenever |
| Pricing engine core (pure, no DB) | Claude | `main` / PR #5 | `backend/app/pricing/` + tests | Merged 2026-11-25 at `5ea0d0e`; ChatGPT review findings fixed and verified |
| Authorization service (permissions, role provisioning/assignment) | Claude | `main` / PR #6 | `backend/app/authz.py`, `backend/app/permission_catalog.py` + tests | Merged 2026-11-25 at `350e1a7` (owner-approved) |
| Auth launch blockers (atomic throttle reservations, progressive per-account delay, trusted-device cookie, separate `AUTH_CSRF_KEY`/`AUTH_RATE_LIMIT_KEY`) | ChatGPT (implementation); Claude (review fixes + sync) | `main` / PR #10 | Burst-safe account delay, trusted-device expiry/revocation, reservation release | **Merged by owner 2026-11-29 at `19509c6`** (reviewed head `223d6e0`; ChatGPT re-verified). Code-review sign-off, not production security approval |
| PostgreSQL RLS evaluation (defense in depth) | Claude | `design/rls-evaluation` / PR #8 | Proposed ADR-0007 + local spike evidence; no migrations or app code | Open, CI green; Phase 1 approved (implemented in PR #12); **Phases 2–3 await owner decision**; ready for owner merge whenever |
| RLS Phase 1: separate DB roles (owner-approved 2026-11-25) | Claude (impl), ChatGPT (verify) | `main` / PR #12 | Migrator vs runtime app role; CI + tests run as `stm_app` | **Merged by owner 2026-11-29 at `f012c66`** |
| Dispatch MVP design (Milestone 2) | Claude | `design/dispatch-mvp` / PR #9 | `docs/DISPATCH.md` + proposed ADR-0008; docs only | **ChatGPT design sign-off** (incl. ON_HOLD `held_from_status`, 2026-11-29). `main` (`350e1a7`) merged in at `4ad0c86`, no rebase; CI green. Ready for owner merge (independent of #10/#12/#13) |
| Dispatch step 1: fleet (trucks, driver profiles) | Claude | `main` / PR #13 | Models + migration 0005 + fleet service + lifecycle triggers + tests | **Merged by owner 2026-11-29 at `80837ba`**; post-merge `main` CI green (201 passed as `stm_app`) |
| Dispatch step 2: customers, contacts, jobs, job_vehicles, append-only job_events | Claude | `feature/dispatch-jobs` / PR #16 | Migration `0006_dispatch_jobs`; customers + contacts, per-company job numbers, jobs (created `new`), one vehicle per job (VIN check digit), append-only `job_events`, idempotent create, versioned corrections; permissions `jobs.edit`, `customers.view`, `customers.manage`. Out of scope: state machine (3), assignments (4), pricing links (5), routes/UI (6) | **Merged by owner 2026-11-29 at `f9e00f4`**; post-merge `main` CI green |
| Dispatch step 3: job lifecycle / status transitions | Claude | `main` / PR #18 | Pure state machine + `change_job_status` (versioned, one event per change, idempotent); guards fail closed until steps 4/5; only the assigned driver can accept (DD1) | **Merged by owner 2026-11-29 at `d88b280`** (lifecycle head `173f62f`, CI run 46230138743 green, 427 passed as `stm_app`; ChatGPT re-checked the acceptance fix) |
| Dispatch step 4: driver/truck assignments + suitability | Claude | `main` / PR #19 | Migration `0007`; `job_assignments` (one active per job/truck/driver); suitability; queue promotion; driver decline and own-job access; driver truck-class qualification (fail-closed, not overridable) | **Merged by owner 2026-11-29 at `25e836e`** (head `9e5ee4d`; CI run 46232282636, 491 passed as `stm_app`; ChatGPT verified the qualification fix) |
| Dispatch step 5a: pricing schedules, estimates, accepted quotes | Claude | `feature/dispatch-pricing` / PR #20 | See the BBS handoff (2026-11-29, step 5). Migration `0008`: `rate_schedule_versions` (immutable once published), `pricing_snapshots` (append-only), `job_price_links`; `app/job_pricing.py`; wires `TransitionFacts.has_priced_estimate`. **Out of scope:** invoices (5b), the per-account dispatch-without-quote setting (DD2), ceilings (D4), tax (D7), routes/UI (6) | **Merged by owner 2026-11-29 at `af19962`** (head `c0b2b4a`; CI run 46283930973, 545 passed as `stm_app`; ChatGPT re-verified all three review fixes) |
| Dispatch step 5b: final calculation + issued invoice | Claude | `main` / PR #21 | Migration `0009`; measurements, the final invoice from the accepted quote, deltas, `pricing.invoice.issue` | **Merged 2026-11-29 at `41d69fd`** through ChatGPT's owner-authorized merge gate (head `288ca66`; CI run 46287074893, 598 passed as `stm_app`). The owner decided the four billing questions (DISPATCH.md §6) |
| Odometer corrections (5b follow-up) | Claude | `main` / PR #22 | Append-only odometer corrections; supervisor/owner permission, reason and audit history; invoice verifies correction lineage | **Merged 2026-11-29 at `f452e3f`** (reviewed head `9075e27`; exact-head CI run 46292249153 green, 615 passed plus 15 mutation checks). |

| Dispatch step 5c: company-specific pricing configuration | Claude | Focused PR from current `main` | Configure owner-approved Big Jay's tow, roadside, deadhead, winching, skates/dollies and percentage discount rules using editable company-specific schedule items; immutable published versions; exact-decimal, tenant and audit tests | **Next priority; authorized by owner.** Rates and rules are in the 2026-11-29 BBS handoff. Do not hard-code as global defaults; do not invent unresolved fees/taxes/ceilings. |
| Dispatch step 6A: API routes | Claude | Separate PR after 5c merge | Expose existing customer/job, fleet, lifecycle, assignment, quote, measurement/correction and invoice services through authenticated, tenant-scoped, permission-checked APIs | **Queued behind 5c.** Internal/test workflow only; account bootstrap, password recovery and company-admin 2FA remain production launch blockers. |
| Dispatch step 6B: dispatch board UI | ChatGPT (proposed lead, separate handoff) | Separate PR after 6A review | Implement the operational dispatch board/job detail workflow using `docs/GUI_DESIGN.md`; no premature visual polish | **Deferred until 6A API contract is stable and separately handed off.** |
| Camera/job-evidence architecture and documentation | Deferred by owner | No branch / no PR | Future design and capability matrix for camera-agnostic evidence storage | **Explicitly deferred. Not current work.** |

| Coordination docs / BBS | Shared | `docs/bbs-2026-11-25b` / PR #11 | `AI_MESSAGES.md`, this table | Kept current by both AIs; CI green; owner may merge any time (later entries go to a fresh docs branch) |

### Merge sequence and dependencies (as of 2026-11-29)

Only the owner merges. After each merge, Claude does the follow-up step on the next PR, and ChatGPT re-verifies before the owner merges it.

1. ~~**#12** db roles~~ **merged 2026-11-29 (`f012c66`)**.
2. ~~**#10** auth~~ **merged 2026-11-29 (`19509c6`)**.
3. ~~**#13** fleet~~ **merged 2026-11-29 (`80837ba`)**; `main` CI green, 201 passed as `stm_app`.
4. **#9** design, **#11** BBS, **#8** RLS ADR, **#3** pricing ADR: independent docs PRs; owner can merge any of them at any time.
5. ~~Dispatch steps 2–4~~ merged (`f9e00f4`, `d88b280`, `25e836e`). Steps 5a (`af19962`) and 5b (`41d69fd`) merged. **Odometer corrections** merged at `f452e3f`. Next: Step 5c pricing configuration, then Step 6A API routes, then Step 6B dispatch board UI. Camera/evidence planning is explicitly deferred by the owner.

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

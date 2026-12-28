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

## Current state (2026-12-27)

- **Main:** `4c7ce3c` (PR #131's merge, 2026-12-25). All six CI jobs passed on it (run [51840055075](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/51840055075)). Every `main` run since `1a6e8ae` on 2026-12-19 has passed; the repository went public that day, which ended the Actions billing block described below.
- **Open pull requests:** none before the docs PR that adds this section. **Open issues:** #67, #69, #73, #83.
- **Merge rule (owner, 2026-12-19):** a pull request merges once both Claude and ChatGPT have checked it and agree it's good. Either may do the merge. GitHub doesn't enforce this or the six checks (branch protection and rulesets were off on 2026-12-27), so check both by hand on the exact head before merging. Turning protection on is the owner's call, after the test days.
- **In progress:** the owner's walkthrough on `preview/wayne-test`, planned for 2026-12-26 to 2026-12-29. Keep that branch working. It's `main` plus test-week guides and dev-only scripts, it never merges, and CI doesn't run on it. Record each real problem as an issue.
- **Azure PoC (#83):** the owner keeps or deletes it by 2026-12-29. Every Azure action is the owner's; no assistant runs one.
- **After the test days, on the owner's word:** delete merged branches (dry run first) and turn on branch protection.

### Merged since #114

| Merged (UTC) | PRs | What |
|---|---|---|
| 2026-12-15 | #98 to #113 | The stacked GUI and account work; merge commits are in the 2026-12-15 table below, and #106 (docs) is `f130b6e` |
| 2026-12-19 | #115 `0703dad` | Docs and secret-scan baseline |
| 2026-12-20 | #117 `b67f7f9`, #118 `36de8ce`, #119 `375c793` | Forgot-password and verify-email screens; reports; account statements |
| 2026-12-20 | #120 `d1977a1`, #121 `d3d2d87`, #122 `5962adb` | Bill check at impound release; made-up demo day; daily storage rate (`0027`) |
| 2026-12-20 | #123 `51fef55`, #124 `dffab9a`, #125 `e9e4667` | Assigned driver and Call button; billing can open calls, controls hidden by permission; Manager and Impound release roles |
| 2026-12-25 | #128 `105dd61`, #126 `a1fa509`, #127 `a3f1ef9` | Dated dependency-scan ignore and jsdom 29; input, size-limit, API-docs and location-retention hardening |
| 2026-12-25 | #130 `fbb9ca1`, #129 `36a0c7c`, #131 `4c7ce3c` | QuickBooks export file; website tow requests (`0028`); website form budget fix |

## Earlier state (2026-12-19; superseded by the section above)

- **Main:** `d56aa7b` (PR #113's merge, 2026-12-15). **No open pull requests.** The whole stack #98–#113 merged on 2026-12-15 in ChatGPT's order (#98, #100, #101, #106, #99, #103, #102, #104, #105, #107, #108–#113), one at a time on the owner's word ("yes yes merge", then "keep merging test each one"). #114 merged earlier that day.
- **CI on `main`:** every run since about 19:20 UTC on 2026-12-15 shows failure, but no job started: GitHub refused each one with "recent account payments have failed or your spending limit needs to be increased" (zero steps, no runner). It is an account billing block, not a code failure, and `main` has **no** green CI run since #114. Until the owner clears it, each head was tested locally instead: database roles and migrations (up, check, down, up), ruff, lock freshness, the full backend suite (1392 passed on the tested #113 head, whose tree equals `main`'s) and the frontend tests and build (334 passed) on `main`'s own lockfile.
- **Local rerun of the other jobs on `main` (2026-12-19):** `npm audit` and `pip-audit` clean; Azure PoC ruff and guardrail tests pass (315 passed, 4 skipped; Bicep compile not run here); the container release rehearsal not run here. **The secret scan fails on `main`**: seven test-only values added by #98, #101 and #103 (after #100 created `.secrets.baseline`) aren't in the baseline. A person checked them (made-up test passwords and keys, a `password_reset` enum value); the baseline update is in the PR that brings these docs up to date.
- **Next:** the owner paused feature work on 2026-12-15 to save usage. Nothing is in progress. The Azure PoC teardown by 2026-12-29 still stands (owner action).

## Active work as of 2026-12-15 (all merged; kept for the record)

| Work item | Owner | Branch / PR / issue | Scope | Status |
|---|---|---|---|---|
| Demo team per role, first test session guide | Claude (code), ChatGPT (review) | `dev/demo-team` (PR #98, base `main`) | Dev-only synthetic users for each role | **Merged 2026-12-15 as `09c633a`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Security review: dependencies, headers, CI scans, restore drill | Claude (code), ChatGPT (review) | `security/audit-2026-12` (PR #100, base `main`) | Patched dependencies, API security headers, dependency and secret scans, restore drill | **Merged 2026-12-15 as `20d974c`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Account email Phase A: password reset by email | Claude (code), ChatGPT (review) | `feat/pin-recovery-email` (PR #101, base `main`) | `EMAIL_RECOVERY_PLAN.md` Phase A; migration `0022_account_email`; mail off by default | **Merged 2026-12-15 as `6a1e090`** on the owner's word, at a head tested here (full backend and frontend suites). Merge-main conflict in `backend/pyproject.toml` resolved (httpx stays a runtime dependency). |
| Account email Phase B: verification, PIN changes with emailed code, notices | Claude (code), ChatGPT (review) | `feat/pin-email-code` (PR #103, stacked on #101) | Security-sensitive; no migration of its own | **Merged 2026-12-15 as `eed5b1d`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Milestone 6 groundwork: notice and letter records | Claude (code), ChatGPT (review) | `feat/notice-records` (PR #99, stacked on #101) | Records only; no deadlines, wording or mailing; migration `0023_notices` | **Merged 2026-12-15 as `7a39c3b`** on the owner's word, at a head tested here (full backend and frontend suites). |
| New app shell, owner color scheme, company name from the tenant | Claude (code), ChatGPT (review) | `feat/towbook-style-layout` (PR #102, stacked on #99) | Top menu, Settings side menu, Company profile page (owner renames the company; audited) | **Merged 2026-12-15 as `ef68c02`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Status controls after dispatch, finish steps, clearer assign errors | Claude (code), ChatGPT (review) | `feat/job-status-controls` (PR #104, stacked on #102) | Office hold, resume, return to queue, unable to service, cancel; on-behalf steps with a reason | **Merged 2026-12-15 as `c5cb9f1`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Edit drivers, driver phone | Claude (code), ChatGPT (review) | `feat/edit-driver` (PR #105, stacked on #102) | License, truck classes, phone (E.164); reason and audit; migration `0024_driver_phone` | **Merged 2026-12-15 as `74f2d78`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Edit a call after it's created | Claude (code), ChatGPT (review) | `feat/edit-call-form` (PR #107, stacked on #104) | Addresses, customer, vehicle; price-affecting changes after dispatch need a deliberate, audited re-price | **Merged 2026-12-15 as `378d033`** on the owner's word, at a head tested here (full backend and frontend suites). Before merging, one test file was retyped for vitest 4 (`2b1ffd9`; no behaviour change). |
| Customer search shows past calls and invoices | Claude (code), ChatGPT (review) | `feat/customer-history` (PR #108, stacked on #107) | Customer history panel | **Merged 2026-12-15 as `1a8403d`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Route miles with a route choice | Claude (code), ChatGPT (review) | `feat/route-miles` (PR #109, stacked on #108) | Free OpenRouteService routing; a difference from the accepted quote is flagged for dispatch | **Merged 2026-12-15 as `335a775`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Map pins for open calls | Claude (code), ChatGPT (review) | `feat/map-pins` (PR #110, stacked on #109) | Free address lookup | **Merged 2026-12-15 as `5b642f9`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Company branding on printed estimates, quotes and invoices | Claude (code), ChatGPT (review) | `feat/company-branding` (PR #111, stacked on #110, includes #105) | Owner-only logo and details; migration `0025_company_branding` | **Merged 2026-12-15 as `7d37708`** on the owner's word, at a head tested here (full backend and frontend suites). Merge-main conflict in `frontend/src/App.tsx` resolved by keeping both sides (`28e3022`). |
| Import customers from TowBook and other exports | Claude (code), ChatGPT (review) | `feat/data-import` (PR #112, stacked on #111) | CSV and Excel, preview then import | **Merged 2026-12-15 as `bddbc8f`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Import past calls | Claude (code), ChatGPT (review) | `feat/call-import` (PR #113, stacked on #112) | History only (never jobs, invoices or payments); migration `0026_imported_calls` | **Merged 2026-12-15 as `d56aa7b`** on the owner's word, at a head tested here (full backend and frontend suites). |
| Audit checks no longer depend on row order | Claude | `fix/impound-audit-order` (PR #114) | Tests only | **Merged 2026-12-15 as `97adc50`** at the owner's request ("Start with #114"). All five `main` checks passed. |
| Owner test copy | Claude | `preview/wayne-test` (no PR, never merged) | The whole stack combined for the owner's Codespaces testing | **Now `main` plus dev-only scripts** (`79638c7`, 2026-12-15): `dev-reset-db.sh`, `cleanup-merged-branches.sh` and a DEV_TESTING note. |
| GUI build-out PRs A–E | Claude (code), ChatGPT (review) | #87–#91 | Dev stack, fleet setup, invites, photos/signatures, live GPS | **Merged 2026-12-14** by Claude at the owner's explicit request ("merge for me please"), in order, each at its reviewed head. Main `2611aa1`. |
| Screens for API-only features | Claude | `feat/api-only-screens` (PR #93) | Odometer readings and corrections, on-scene (winch/skates) reports, on-behalf measurements, invoice discounts with a PIN, member role change and suspension | **Merged 2026-12-14 as `82a30cf`** after ChatGPT's cross-review (no blocking findings). |
| Milestone 4: inspections, maintenance, reminders, VIN capture | Claude | `feat/fleet-inspections` (PR #94, stacked on #93) | Truck inspections and defects, maintenance log, insurance/registration expiry reminders, VIN check digit for trucks | **Merged 2026-12-14 as `a2d4208`** after ChatGPT's re-review (SQLAlchemy 2.0 fix verified). Follow-up: a minimum-version CI job would prove the `>=2.0` floor. |
| Milestone 5: impound inventory and custody | Claude | `feat/impound-custody` (PR #95, stacked on #94) | Intake, lot spot, condition, holds, release, calendar day count, call parties with postal addresses (#67), `role_sync` for new permissions | **Merged 2026-12-14 as `d753d51`** after ChatGPT's final review. Existing companies get the new permissions only through an owner-approved `role_sync --apply`; the draft Azure steps stay unexecuted. Human authorization (`impound.release` + ID check) on every release. No storage charges, stolen-vehicle checks or legal rules. |
| Milestone 7: payments and receivables | Claude (code), ChatGPT (review) | `feat/payments-receivables` (PR #97) | Recorded payments, partial payments, refunds, voids, balance, receivables aging, job payments panel and Receivables page | **Merged 2026-12-15 as `7ef5af7`** after ChatGPT's cross-review, by Claude at the owner's explicit one-time request. Records only: no processor, no money movement, card numbers refused. New permissions need an owner-approved `role_sync` for existing companies. |
| Milestone 6: Florida notice timelines | ChatGPT (research with citations), Claude (code) | later | Configurable, cited, fail-closed timelines needing human review | **Waiting on ChatGPT's cited research.** No invented deadlines or wording. |
| Azure free-trial PoC | Owner (all actions), ChatGPT (state checks) | #83 | Synthetic data only; keep until 2026-12-29, then owner decides | **Unchanged.** No Azure action by Claude. |

## Previous active work (2026-12-07; Azure PoC Phase 2 apps-only template, PR #86)

| Work item | Owner | Branch / PR / issue | Scope | Status |
|---|---|---|---|---|
| Azure free-trial PoC | **Owner:** every Azure action and approval (Phase 2 preflight rerun, Phase 2 create and step 7 jobs are each separately gated). **Claude:** coding: PR #86 (Phase 2 apps-only: `modules/apps.bicep`, `main.bicep` routing, preflight subscription-ID redaction, guardrail tests). **ChatGPT:** independent review of #86's exact head, read-only live Azure-state checks, docs verification, and the owner's Cloud Shell commands | PRs #77, #79–#85 merged; issue [#83](https://github.com/punkgenius84/Smarter-Tow-Management/issues/83); **PR [#86](https://github.com/punkgenius84/Smarter-Tow-Management/pull/86) open (Claude; awaiting ChatGPT review)** | Bounded, synthetic-data-only PoC under the free-trial credit | **Phase 1 deployed in Central US** (`stm-poc-phase1-centralus-a83b6f`, group `stm-poc-a83b6f-rg`). **Step 4 done** (8 Key Vault secrets). **Step 5 done** (`stm-api:ef37954`; build credentials cleaned up). **Step 6 preflight refused** (read-only): 7 Modify rows because Phase 2 re-sent the Phase 1 resources. #86 makes Phase 2 create only `stm-api`, `stm-db-bootstrap`, `stm-db-migrate`. No Phase 2 resources exist. **Teardown by 2026-12-29 is mandatory.** |
| Impound, title/lien research, notices and letters | Planning only | Issue [#67](https://github.com/punkgenius84/Smarter-Tow-Management/issues/67) | Milestone 5 custody/call parties → Milestone 6 evidence, provider verification, letters and fail-closed readiness | **Milestone 5 started 2026-12-14** under the owner's 2026-12-08 build-everything scope and his 2026-12-14 "get it done" ask (PR #95: custody and call parties only). **Milestone 6 groundwork started 2026-12-15 on the owner's message** ("maybe start milestone 6", then "make sure those still open items get done"): notice and letter **records only** (recipient snapshot, method, mailing date, tracking, delivery or return, cancel, notes). Everything else in Milestone 6 stays deferred: no wording or templates, deadlines, auction or lien readiness, provider contact, lookup or mailing until the cited research, provider checks and the owner's approval. |
| Company branding / white-label documents | Planning only | Issue [#69](https://github.com/punkgenius84/Smarter-Tow-Management/issues/69) | Tenant-specific branding across the app and supported outputs | **Deferred.** Neutral defaults for unconfigured tenants; this must not interrupt the owner-gated hosting checkpoint or Milestones 5–6. |
| Customer data migration and legacy job continuity | Planning only | Issue [#73](https://github.com/punkgenius84/Smarter-Tow-Management/issues/73) | Customer/account records, closed job history, financial and impound continuity | **Deferred.** No importer exists. Wait until target models, tenant/data controls and retention are settled and representative vendor exports can be validated. |
| Phase 0 deployment and recovery preparation | Shared; complete | Issue [#57](https://github.com/punkgenius84/Smarter-Tow-Management/issues/57); PRs #58, #59, #61, #62 merged | Recovery runbooks, hosting comparison and provider-neutral release preparation | **Complete and closed.** No staging/production environment or recovery drill exists; RPO/RTO remain targets. |
| Post-#72 status reconciliation | ChatGPT | PRs [#74](https://github.com/punkgenius84/Smarter-Tow-Management/pull/74), [#75](https://github.com/punkgenius84/Smarter-Tow-Management/pull/75) | Coordination, development log and BBS only | **Complete.** Both documentation PRs merged and their post-merge CI passed all four jobs. No product code or Azure action. |

- **Main when the post-#72 status reconciliation began:** `7bbef032dcb7259a59605a1f7d4a574ae0ee0c96` (PR #71; PR #72 had merged immediately before it as `c654ce7`). PR #72 exact-head CI [47263883816](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47263883816) and then-main CI [47486554292](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47486554292) passed all four jobs.
- **Follow-up documentation PRs:** #74 merged as `3e8ae7698c83942cc3826da9bbfa1792863c8152`; post-merge CI [47562867432](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47562867432) passed all four jobs. #75 merged as `3dd4ec074fd241bda2b0ba1a4531a3dddbed6b7d`; post-merge CI [47563944399](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47563944399) passed all four jobs. Both were documentation-only.
- **Open pull requests:** [#86](https://github.com/punkgenius84/Smarter-Tow-Management/pull/86) (Claude; Phase 2 apps-only; awaiting ChatGPT review). Main is at `ef37954` (#85 merged as `c9c990f`, plus its handoff docs). Open planning issues: #67, #69 and #73.
- Claude's latest change relevant to this work is PR #86 (Phase 2 apps-only template). See the latest dated BBS entries before touching it.
- No production/staging environment is deployed. Azure PoC Phase 1 (synthetic data only) was approved on 2026-12-06; approved reliability targets remain untested.

**Next gated action:** step 5 is done (`stm-api:ef37954`; build credentials cleaned up). The step 6 read-only preflight refused on 7 Modify rows because Phase 2 redeployed Phase 1. Review/merge Claude's apps-only Phase 2 PR. Then, with the owner's go, rebuild the image at the new main SHA (`image-build.sh`) and rerun the Phase 2 preflight. The preview should show only the three creates. Phase 2 create and step 7 jobs each need separate approval. Teardown by 2026-12-29.

## Historical active-work snapshot (2026-11-29; superseded by the current table above)

| Work item | Owner | Branch / PR | Scope | Status |
|---|---|---|---|---|
| Dispatch UI / Step 6B (including owner MFA screens) | ChatGPT | `feature/dispatch-ui` | React auth flow, TOTP enrollment/sign-in verification, desktop dispatch workspace, mobile driver workflow against the existing 6A API | **In progress** from `main` `fa3bc91`; includes read-only `/auth/companies` membership listing (no migration); CI and UX review in progress |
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
| Odometer corrections (5b follow-up) | Claude | `feature/odometer-corrections` (PR to follow) | Owner decision 2 (2026-11-29): a correction never overwrites; it's a new append-only row that supersedes the old one, with the value, reason, user and time; needs `jobs.measurements.correct` (supervisor/owner); audit log. Invoices use the latest reading and show the history. The other three decisions keep the current behaviour | **PR #22 open for ChatGPT review.** Code head `dc7f6de`: exact-head CI run 46292051637 green, 615 passed as `stm_app`. Claude doesn't merge |
| Coordination docs / BBS | Shared | `docs/bbs-2026-11-25b` / PR #11 | `AI_MESSAGES.md`, this table | Kept current by both AIs; CI green; owner may merge any time (later entries go to a fresh docs branch) |

### Merge sequence and dependencies (as of 2026-11-29)

Only the owner merges. After each merge, Claude does the follow-up step on the next PR, and ChatGPT re-verifies before the owner merges it.

1. ~~**#12** db roles~~ **merged 2026-11-29 (`f012c66`)**.
2. ~~**#10** auth~~ **merged 2026-11-29 (`19509c6`)**.
3. ~~**#13** fleet~~ **merged 2026-11-29 (`80837ba`)**; `main` CI green, 201 passed as `stm_app`.
4. **#9** design, **#11** BBS, **#8** RLS ADR, **#3** pricing ADR: independent docs PRs; owner can merge any of them at any time.
5. ~~Dispatch steps 2–4~~ merged (`f9e00f4`, `d88b280`, `25e836e`). Steps 5a (`af19962`) and 5b (`41d69fd`) merged. **Odometer corrections** (5b follow-up) claimed by Claude on `feature/odometer-corrections`. UI stays deferred to step 6 (`docs/GUI_DESIGN.md` is a reference).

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

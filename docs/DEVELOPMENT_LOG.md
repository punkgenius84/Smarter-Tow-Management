# Development Log and Handoffs

This is the concise shared record of implementation progress. The product blueprint remains in `PROJECT_CONTEXT.md`; this log records what has actually happened.

## Historical repository snapshot (2026-12-01, `main` @ `9d0e749`; superseded by 2026-12-02 entry below)

- **Default branch:** `main` @ `9d0e749049e9ae4203efa5ac0b2c2e239a8781a7`.
- **Latest completed work:** PR #53 merged as `492be1caf419c344c1df92b33f6eec5a396beb7f`. It adds idempotency protection to customer creation, job notes and sent estimates. The three mandatory pre-launch duplicate-prevention gaps are closed.
- **CI:** exact PR-head run [46558809843](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46558809843), merge run [46562408904](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46562408904), and all three subsequent `main` documentation runs [46562451203](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46562451203), [46562455309](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46562455309), [46562461484](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46562461484) completed successfully.
- **Open work:** no open pull requests and no open issues at this snapshot. No implementation branch is active in the handoff.
- **Recent merged product work:** #43 customer intake/history; #46 dispatcher pricing history and invoice issuing; #47 driver odometer/on-scene reports; #49 rate-schedule UI; #51 reliability and recovery plan; #53 idempotent writes.
- **Database:** PR #53 added migration `0014_customer_idempotency`; the current migration head should be verified from a fresh database before any deployment.
- **Operations:** no production deployment or production database exists. Hosting is undecided. Owner-approved RPO/RTO targets and vendor-neutral criteria are documented, not deployed or tested.
- **Owner restrictions:** no provider selection, cloud provisioning, staging/production deployment, or email recovery Step A without a separate explicit authorization.
- **Next recommendation:** create a focused Phase 0 issue for readiness checks, request IDs/structured logs, `reported_at` back-entry, and a printable manual dispatch run sheet/runbooks. This is a recommendation only; no implementation is authorized by this documentation update.

## 2026-12-01 — Phase 0 operational safety (issue #55, PR pending review)

- **Readiness and liveness:** `GET /api/v1/health` (process only) and `GET /api/v1/ready` (database reachable + Alembic head equals `EXPECTED_MIGRATION_HEAD`, else `503` without details). Tests cover healthy, unreachable database (no host or credential leakage) and migration mismatch. DB connect timeout added (`DB_CONNECT_TIMEOUT`, default 5 s).
- **Request IDs and logs:** `X-Request-ID` validated (`^[A-Za-z0-9._-]{8,64}$`) or generated, returned on every response including generic 500s, attached to every `stm` JSON log line. Redaction of sensitive field names, credentials, tokens, card-like numbers, e-mails and phones; no bodies, query strings, headers or traceback locals. The web app shows the reference on 5xx errors.
- **Paper back-entry (ADR-0010):** migration `0015_job_received_at` adds `jobs.received_at` (backfilled from `created_at`) and `jobs.paper_ref` (unique per company). Bounds: ≤ 2 min ahead, ≤ 7 days old. Not editable. The job board is ordered by received time. Tests: semantics, bounds, exactly-once (sequential and two-connection), idempotent replay across UTC offsets, tenant isolation, no change to existing events or snapshots, a DB check constraint, migration backfill and rollback on a scratch database, HTTP, and UI.
- **Found and fixed during testing:** a retry of a back-entry could be wrongly told "already entered" if it raced its own original request. Fixed by re-checking for a replay before reporting a duplicate (12/12 repeated runs pass).
- **Run sheet and runbook:** `frontend/public/run-sheet.html` (one Letter page, two calls, black and white, reconciliation row) and `docs/operations/PAPER_DISPATCH_RUNBOOK.md` with a tabletop drill (RELIABILITY T9). Drill not yet run.
- **Not done (out of scope or not authorized):** deployment, metrics, alerting, log shipping, per-step paper times in the UI, provider selection.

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

## 2026-11-30 — Status reconciliation through PR #39

- **Owner:** Claude (assigned by ChatGPT in issue #40, docs only)
- **Branch / PR:** `docs/reconcile-status-73e1ea6`, from `main` `73e1ea6`
- **Status:** Review
- **Changed:** `docs/ROADMAP.md` (status snapshot and per-milestone current state), this log, `docs/AI_MESSAGES.md` (handoff). No application code.
- **Verified main:** `73e1ea6`, CI [run 46438244068](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46438244068) ✅ (job log: 841 passed). Migration head `0013_user_mfa`. 57 HTTP operations, 12 of them under `/api/v1/auth`.

**Merged since the last entries here** (merge commits on `main`):

| PR | What | Merge |
| --- | --- | --- |
| #2, #7, #11, #14, #17, #34 | coordination / BBS docs | various |
| #3, #8, #9, #15 | designs: pricing (ADR-0005), RLS (ADR-0007), dispatch (ADR-0008), dark UI | `fa1924f`, `aca59d8`, `c63683a`, `f71a5b4` |
| #4 | browser auth and sessions (ADR-0006) | `0b8adf2` |
| #5 | pricing engine core | `5ea0d0e` |
| #6 | authorization service | `350e1a7` |
| #10 | login throttling and separate CSRF key | `19509c6` |
| #12 | migrator and runtime DB roles | `f012c66` |
| #13, #16, #18, #19 | dispatch steps 1-4: fleet; customers, jobs and events; lifecycle; assignments | `80837ba`, `f9e00f4`, `d88b280`, `25e836e` |
| #20, #21, #22 | step 5a/5b: rate schedules, estimates and quotes; invoices; odometer corrections | `af19962`, `41d69fd`, `f452e3f` |
| #24, #25, #26 | step 5c company pricing config (Big Jay's); approval PINs; on-scene measurements | `2c8aad6`, `ddf8c70`, `79ba7fb` |
| #27 | step 6A dispatch HTTP API | `b47b87c` |
| #28 | billing decisions (deferred) and owner setup guide | `180fc3f` |
| #29, #33 | rate limiting and hardening tests | `87c0a84`, `8234e73` |
| #30 | company-admin TOTP | `fa3bc91` |
| #31 | step 6B web app: auth and MFA, dispatch, quoting, driver workspace | `602512a` |
| #35, #38 | first-owner bootstrap CLI; verified operator identity | `d6ec180`, `088417b` |
| #37 | support MFA reset CLI | `f5b8f50` |
| #39 | account email plan (plan only) | `73e1ea6` |

Closed without merging: #23 (superseded docs handoff) and #32 (superseded by #31).

**Backend vs end-to-end:** the API covers dispatch-to-invoice. The web app covers intake → estimate → acceptance → quote → assign → dispatch → status steps, plus MFA. Invoices, driver measurements, PINs, rate schedules and customer/job history are **API only** so far. Details are in `ROADMAP.md`, "Status snapshot".

**Branch inventory (40 remote branches including `main`, before this PR's branch):**

- **Unmerged work with no PR:** `feature/customer-intake-history` (`12b2f5f`, ChatGPT, 2026-11-29). It holds 3 frontend commits on top of #31's merge base: customer intake and job-history screens, plus phone-number normalization (`App.tsx`, `api.ts`). This is **not on `main`**; it needs a PR or an explicit decision to drop it.
- **Closed without merging, branch kept:** `docs/dispatch-priority-handoff` (#23) and `feature/dispatch-ui-mfa` (#32), both superseded.
- **Merged; branches kept:** the remaining 36 branches, one per merged PR above. Many show commits "ahead of main" only because of squash merges; their content is on `main`.
- **Nothing was deleted.** Pruning merged branches is an owner decision.

**Tests and results:** docs only. CI on this PR's head is reported on the PR.

**Risks / follow-up:** hosting undecided; RLS not enabled; missing screens for API-only features; `feature/customer-intake-history` unresolved; the jump-start tax confirmation; the billing legal review.

**Next action:** independent review of this PR; then await owner/ChatGPT direction. Email Step A is **not** authorized.


## 2026-12-01 — ChatGPT: PR #56 merge verification and Phase 0 follow-through (#57)

- **Current main:** `ba6ad3c076402f1934b8abb8f740898bc5409e8d` (PR #56).
- **PR #56:** merged; post-merge Actions run [46580204394](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46580204394) passed Backend checks and Frontend build.
- **Repository check:** no open pull requests; issue [#57](https://github.com/punkgenius84/Smarter-Tow-Management/issues/57) is open. Existing `feature/phase0-ops-readiness` is the merged PR #56 branch, not new active work. No new #57 implementation branch or Claude acknowledgement was visible at the time of this entry.
- **Owner direction:** an Azure account is available with a displayed $200/30-day credit offer. Azure is the leading practical evaluation candidate, not a selected provider. Compare the credit-funded proof of concept separately from the required production HA topology.
- **Hard stops:** no provider selection, contract, paid spend, subscription upgrade, cloud resource creation, DNS changes, staging/production deployment, production data or real customer communication without the owner's separate explicit approval.
- **Next work:** issue #57 covers current documentation reconciliation, provider-neutral recovery runbooks, verified Azure-first/AWS/GCP comparison and cost model, and locally/CI-testable deployment preparation. Recovery targets remain targets only; nothing is deployed or drilled.

## 2026-12-02 — Claude: Phase 0 deployment preparation merged (#57, PR #59)

- **Merged:** PR #59 as `e63758c80bec76bd6eb4ec4553439be36c64f02f`, after two review rounds and ChatGPT's approval. PR #58 (ChatGPT's docs reconciliation) merged earlier as `df4e12e`.
- **Post-merge CI:** run [46902374830](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46902374830): Backend checks (1,020 passed), Frontend build, and Container release rehearsal all green.
- **Implemented and tested:**
  - strict `APP_ENV` and a configuration preflight (`app/config_check.py`, release/web/migrate purposes, separate runtime and migrator roles);
  - hash-locked backend locks and an npm lockfile, with a CI drift check;
  - a non-root backend image (UID 10001);
  - the CI container release rehearsal;
  - `scripts/smoke_test.py`;
  - transient database errors mapped to `503` (`app/db_errors.py`).
  The release sequence was also rehearsed locally in Python 3.12.
- **Written, not rehearsed:** `docs/operations/RUNBOOKS.md` (RELIABILITY §7.1–7.6; queue replay not applicable yet), `docs/DEPLOYMENT.md`, `docs/HOSTING_COMPARISON.md`.
- **Not done (owner-gated or later):** host selection, Azure PoC, IaC, staging, deploy workflow, metrics and alerting, drills T1–T9. No recovery target is achieved or tested.
- **Branches:** `feature/phase0-deploy-prep` (merged) is kept; nothing was deleted.


- **Follow-up docs correction (PR #61):** merged as `02bf353`. The §7.1 weekly restore PASS wording is now explicitly a future acceptance criterion. No scheduled backup verification or restore drill has run because no staging/production environment exists.


## 2026-12-02 — Phase 0 final status reconciliation (PR #62)

- **Current main before this PR merges:** `02bf353aa26d7c395a5214fa99b863a6f1ae2c69` (PR #61).
- **PR #61:** merged; §7.1 now explicitly describes restore-drill PASS conditions as future acceptance criteria. No staging/production environment exists and no scheduled backup verification or restore drill has run.
- **PR #62:** docs-only reconciliation of `ROADMAP.md`, `DEVELOPMENT_LOG.md`, `AI_MESSAGES.md` and `AI_COORDINATION.md`. Latest head `a03613be765cddacba4813275ab97839da663708`; exact-head CI run [46920933342](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46920933342): Backend checks, Frontend build and Container release rehearsal all passed. GitHub reports mergeable; awaiting merge.
- **Phase 0 delivered:** recovery runbooks, provider comparison, provider-neutral release preparation, non-root container, dependency locks, configuration preflight, migration/runtime credential separation and CI release rehearsal.
- **Not deployed or achieved:** no provider selected, no cloud resources or staging/production environment, no IaC, deploy workflow, monitoring/alerting or recovery drills. Approved RPO/RTO remain targets only.
- **Next:** merge #62 after final review, verify post-merge CI, then close #57 if no outstanding scope remains. Keep Azure PoC, provider selection, spend and deployment behind a separate explicit owner checkpoint.

## 2026-12-03 — Azure PoC preparation merged; lockfile drift check fixed

- **Issue #57 closed** (Phase 0 follow-through complete).
- **PR #63 merged:**
  - `infra/azure-poc/`: Bicep, worst-case cost model, read-only preflight, guarded teardown.
  - `docs/AZURE_POC.md`: run book, P1–P8 checks, stop conditions.
  - A CI job that compiles the Bicep (failing on any warning) and runs the guardrail tests.
  - The preflight refuses unless:
    - the subscription is a free trial with its spending limit on;
    - providers are registered;
    - every line is priced from an exactly matching Retail Prices API record;
    - the worst case is at most 50% of the remaining credit;
    - teardown is at least 2 days before expiry;
    - the what-if holds only Create/NoChange/Ignore of reviewed types and SKUs in the PoC group.

  Post-merge CI [47043209328](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47043209328) green.
- **PR #64 merged** (`a1a92cc`): price API URLs validated on the parsed URL (https, exact host, port 443, exact path, no userinfo/fragment), redirects refused, the response URL re-checked. 109 PoC tests.
- **Main red after #64:** run [47127285697](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47127285697) failed at the lockfile drift check, because a new FastAPI release (0.165.1) appeared on PyPI. Root cause: the #59 check re-resolved against live PyPI. **PR #65** seeds uv with the committed locks. It merged as `96d131b`; main's post-merge CI [47129143211](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47129143211) is green (Backend 1,020, Frontend, Container release rehearsal, Azure PoC 109).
- **Not done:** nothing has been created in Azure. Same-day portal verification and a live preflight run are with the owner; the meter identities are unconfirmed until then. No recovery target is achieved or tested.



## 2026-12-03 — PR #68 post-merge verification and project status reconciliation

- **Current main:** `f0ff88cacc9d6de90329d4056cceee581dff4a76` (PR #68).
- **PR #68:** merged; documentation-only roadmap expansion for issue #67. Milestones 5–6 now include call-level parties with postal addresses, NMVTIS evidence and provenance, Florida-authorized owner/lienholder research, current notice-provider verification, call-linked letters, and fail-closed auction/release readiness.
- **Post-merge CI:** run [47166785285](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47166785285) passed all four jobs: Backend checks, Frontend build, Container release rehearsal, and Azure PoC template/guardrails.
- **Open PRs:** none at this check. Issues #67 (impound/compliance) and #69 (tenant-specific branding/white-label) remain future planning work; neither authorizes implementation now.
- **Azure PoC:** prepared but not deployed. No Azure resources exist. The owner still needs to perform the same-day portal check and read-only preflight steps 0–2 in `docs/AZURE_POC.md`; no create/deploy step is authorized until the report and exact projected cost are reviewed and approved.
- **Reliability status:** no production or staging deployment, restore drill, or achieved RPO/RTO claim. The CI container rehearsal is not a deployment.
- **Next action:** await the owner’s Azure read-only verification output. In parallel, keep future product work sequenced behind the owner-gated hosting/reliability checkpoint; do not start Milestone 5–6 or white-label implementation prematurely.

## 2026-12-05 — Azure pricing handoff corrections merged; migration continuity queued

- **PR #71** merged the East US 2 Azure pricing handoff. The exact meter names/identities still require the owner's saved read-only preflight output before they can be confirmed.
- **PR #72** corrected the planning-only ACR Basic rate to $0.1666/day and Log Analytics ingestion to $2.76/GB, distinguishing ingestion from the separate Data Analyzed meter. The PoC estimate changed from approximately $49.80 to $51.03. The preflight code and exact-match/fail-closed guardrails were not changed.
- **CI:** PR #72 exact-head run [47263883816](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47263883816) passed all four jobs. Current-main post-merge run [47486554292](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47486554292) passed all four jobs.
- **Issue #73** records customer data migration and legacy job continuity as deferred follow-up work. No importer is implemented; do not begin it before target data controls and representative vendor exports are ready.
- **Current gate:** no Azure resources have been created. The owner still needs to perform the same-day portal check and read-only preflight (steps 0–2), then share the saved price records and report. No Azure create/deploy action is authorized until the results and projected draw are reviewed and explicitly approved.

## 2026-12-05 — Post-#72 status reconciliation merged (#74)

- **PR #74** merged as `3e8ae7698c83942cc3826da9bbfa1792863c8152`; it reconciled the active-work table and recorded PRs #71–#72, current CI, owner-gated Azure status, and deferred issue #73.
- **Post-merge CI:** [47562867432](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47562867432) passed Backend checks, Frontend build, Container release rehearsal, and Azure PoC template/guardrails.
- No product code, Azure action, deployment, provider selection, or spend was performed. The next checkpoint remains the owner's same-day portal check and read-only preflight steps 0–2.

## 2026-12-05 — PR #75 post-merge status closeout

- **PR #75** merged as `3dd4ec074fd241bda2b0ba1a4531a3dddbed6b7d`, marking the PR #74 coordination task complete and refreshing its status record.
- **Post-merge CI:** [47563944399](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47563944399) passed all four jobs.
- This documentation follow-up made no product-code, Azure, deployment, provider-selection, or spending changes. The next checkpoint remains the owner's same-day portal check and read-only preflight steps 0–2.


## 2026-12-05 — Azure preflight meter reconciliation reviewed

- PR [#77](https://github.com/punkgenius84/Smarter-Tow-Management/pull/77) corrects the PostgreSQL storage and Private DNS identities and declares exact secondary-to-primary aliases for ACR Basic, ACR Tasks and Key Vault Operations. The existing Log Analytics ingestion price remains $2.76/GB, distinct from the $2.30/GB Data Analyzed meter. The documented 27-day worst-case total remains about $51.03.
- Meter matching remains fail-closed. Ordinary lines require exact primary records; declared aliases require exact identities, explicit primary/secondary flags, the same plan-declared meter ID and complete tier curve. The preflight still uses the canonical primary price. What-if must report explicit `Succeeded` and every change must fall under the exact subscription and PoC resource group.
- The first CI attempt exposed test fixture mutation and stale assertions; those were corrected. Implementation head `b782430` passed exact-head CI run [47584106420](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47584106420): all four jobs passed, including Ruff and 138 Azure preflight/teardown tests. This coordination-document update is included in the PR and runs through CI again.
- The owner's initial Cloud Shell attempt stopped before what-if because `STM_POC_PG_ADMIN_PASSWORD` was unset; no resources were created. Separate read-only provider-state queries found required namespaces unregistered; no registration was performed.
- Local tests were not run in this workspace. No Azure action, deployment, or spend was performed.
- After PR #77 merges, the owner should rerun the read-only preflight from reviewed main with the temporary password supplied through the environment and `--save-prices`. It may still refuse on provider registration; no registration or create/deploy action is authorized by this PR.

## 2026-12-06 — Azure PoC live preflight passed; Phase 1 approved

- Owner's read-only preflight from `625be3f` (PR #77) refused first only on seven unregistered resource providers; the owner approved and performed registration (free, reversible, creates nothing).
- Re-run **passed**: all ten price lines matched exact live Retail Prices records with the planned meter IDs; what-if `Succeeded` with 15 `Create` changes inside `stm-poc-wmxs6y-rg`; spending limit On; worst case $45.35 over 24 days vs. a $100.00 ceiling.
- Owner approved **Phase 1 only** (core infrastructure, `deployApps=false`). Later steps each need separate approval; teardown by 2026-12-29.

## 2026-12-07 — Azure PoC Phase 1 failed in East US 2; region moved to Central US

- Phase 1 failed only on the PostgreSQL server (`ParameterOutOfRange`, empty version list). `list-skus` showed the free-trial subscription is restricted from Flexible Server in eastus2, eastus and westus2; centralus and westus3 are open. The other 13 operations succeeded and the partial group is empty (no database or data).
- The owner chose Central US and a dry-run-first teardown of the partial eastus2 group. The preflight gains a read-only PostgreSQL capability check so a restricted region refuses before any create.
- 2026-12-07: the owner deleted the partial eastus2 group `stm-poc-wmxs6y-rg` with `teardown.py` (Key Vault purged) and `--verify-gone` confirmed it. Nothing is deployed. The Central US redeploy will use a new suffix.

## 2026-12-07 — Azure PoC Phase 1 deployed in Central US; Phase 2 readiness

- Phase 1 succeeded as `stm-poc-phase1-centralus-a83b6f` (`stm-poc-a83b6f-rg`): PostgreSQL 16 / B1ms Ready, Container Apps environment Succeeded, no app or jobs. This verifies infrastructure only; P1–P8 are still unproven. Teardown by 2026-12-29.
- Issue #83: the preflight now actually previews Phase 2 (`deployApps=true imageTag=<sha>`) and requires exactly three creates, an image tag matching the clean checkout and present in ACR, Key Vault secret names present, and a unique, unused deployment name. Bootstrap grants the app schema USAGE explicitly (the Azure migrator can't). The runbook steps 4–7 secrets and stop conditions are tightened.

## 2026-12-07 — Azure PoC step 5: ACR Tasks blocked on free trial; workstation build route

- Step 4 (Key Vault secrets) completed by the owner. Step 5 `az acr build` failed with `TasksOperationsNotAllowed`; no image exists. No subscription upgrade.
- Added `infra/azure-poc/build-push.sh` (tested): build on the operator's machine from `git archive HEAD backend` and push with an Entra login. No Azure changes. The runbook compares this with a GitHub Actions/federated-identity alternative.
- Step 5 default route switched to GitHub Actions with workload identity federation (`image-build.sh`, temporary build identity/FIC/AcrPush/secrets with automatic cleanup); `build-push.sh` kept as the workstation fallback.

## 2026-12-07 — Azure PoC Phase 2 apps-only template merged

- PR #86 merged as `771d1be`: Phase 2 now creates only `stm-api`, `stm-db-bootstrap` and `stm-db-migrate`, and the preflight redacts the subscription ID. Nothing from Phase 2 has been created. Every Azure action stays with the owner; teardown by 2026-12-29.

## 2026-12-07 to 2026-12-08 — Azure PoC Phase 2 ran (added 2026-12-27 from issue #83)

- From the owner's pasted output on issue #83; no assistant ran an Azure command.
- 2026-12-07: the preflight passed from `771d1be` with exactly three creates (`stm-api`, `stm-db-bootstrap`, `stm-db-migrate`), and `stm-poc-phase2-centralus-a83b6f` succeeded with image `stm-api:771d1be`.
- 2026-12-08: both database jobs succeeded and `db-admin-url` was soft-deleted. Health and readiness answered from the allowed IP, Cloud Shell got 403, and `smoke_test.py` passed 10 of 10. Request IDs showed up in Log Analytics. A made-up company, `PoC Test Towing`, was created with `app.bootstrap` inside `stm-api`.
- **Result:** P1 to P5 recorded as met. P8 (client IP) can't be confirmed from the logs, which leave the address out on purpose. P6 (restore drill) is optional and wasn't done. P7 (teardown) is still open.
- The PoC never hosted the web app. The owner chose to test in Codespaces, to keep the PoC until 2026-12-29 and to decide then.

## 2026-12-14 — GUI build-out and Milestones 4, 5 and 7 merged

- The owner asked Claude to merge #87–#91 after ChatGPT's review: Codespaces dev stack with a synthetic demo seed, fleet and first-rate-schedule setup screens, single-use team invites, driver photos and customer signatures with navigation handoff, and live GPS sharing with a dispatcher map. `main` became `2611aa1`.
- #92 (coordination docs) and #93 (screens for API-only features: odometer corrections, on-behalf measurements, PIN-approved discounts, member role change and suspension) merged after ChatGPT's cross-review.
- #94 (Milestone 4: truck inspections, defects, maintenance, document and license reminders, truck VIN check; migration `0019`) merged as `a2d4208` after a SQLAlchemy 2.0 compatibility fix. #96 then added a CI job that runs the backend on the declared SQLAlchemy 2.0 floor.
- #95 (Milestone 5: impound custody, holds, release with an ID check, call parties; migration `0020`) merged as `d753d51`. Existing companies need an owner-approved `role_sync --apply` for the new permissions; nobody has run it.

## 2026-12-15 — Milestone 7 merged; owner testing in Codespaces

- #97 (recorded payments, refunds, voids and receivables aging; migration `0021`; records only, no processor) merged as `7ef5af7` by Claude at the owner's one-time request, after ChatGPT's two findings were fixed and re-reviewed. All five `main` checks passed.
- The owner started testing the app in Codespaces from `preview/wayne-test`. His feedback so far: a layout like TowBook, a black, yellow-gold, chrome silver and charcoal color scheme, the company name "Big Jay's Towing and Auto" in the top left, no way to move a call forward after it reached the destination, assign and dispatch errors not visible, and no way to edit drivers.
- Open PRs answering that feedback: #102 (new app shell; the company name comes from the company record, and the owner can rename it), #104 (status controls after dispatch and finish steps), #105 (edit drivers, optional driver phone).
- Other open PRs: #98 (demo team per role), #99 (notice records), #100 (security review), #101 and #103 (account email).
- Queued next, in the owner's order: editing a call after it's created, customer search showing past calls and invoices, routed miles with a route choice for the driver (a change after the quote is accepted needs dispatch approval), map pins, branding on invoices and letters (#69), and an import page for TowBook and other exports (#73). Florida storage and lien rules, Azure steps, Stripe and a native GPS app stay on hold.
- Then opened, stacked on #104: #107 (edit a call), #108 (customer history), #109 (route miles), #110 (map pins), #111 (company branding), #112 (customer import) and #113 (past-call import). After ChatGPT's review the migrations were re-chained into one line with #101 first: `0022_account_email`, `0023_notices` (#99), `0024_driver_phone` (#105), `0025_company_branding` (#111), `0026_imported_calls` (#113). CI now runs on stacked PRs too.
- #114 (tests only: audit checks no longer depend on row order) merged as `97adc50` at the owner's request.
- 79 merged or superseded branches were listed for cleanup. The proxy here refuses branch deletion, so the owner runs `scripts/cleanup-merged-branches.sh` (dry run by default) from `preview/wayne-test`.

## 2026-12-15 — The stacked PRs #98 to #113 merged

- All sixteen merged on the owner's word, one at a time, ending at `d56aa7b`: demo team, security review, account email, notice records, the new app shell, status controls, driver and call editing, customer history, route miles, map pins, company branding, and customer and past-call import. Migrations `0022` to `0026`.
- GitHub Actions stopped starting jobs that evening because of an account billing block, so each head was tested locally instead: 1392 backend and 334 frontend tests passed on the last one. Feature work was then paused by the owner.

## 2026-12-19 to 2026-12-20 — Repository public, work resumed, #115 and #117 to #125 merged

- #115 brought the coordination docs and the secret-scan baseline up to date. The owner made the repository public, which ended the billing block; `main` has been green since `1a6e8ae`.
- The owner resumed feature work and set the merge rule: merge once both Claude and ChatGPT agree, and either may do it.
- Merged: forgot-password and verify-email screens (#117), reports (#118), account statements (#119), the bill check at impound release (#120), a made-up demo day and sample import files (#121), the daily impound storage rate (#122, migration `0027`), assigned driver with a Call button (#123), billing access to calls and controls hidden by permission (#124), and the Manager and Impound release roles (#125).
- ChatGPT's findings on #120, #122, #123, #124 and #125 were fixed with regression tests before each merge.

## 2026-12-25 — Hardening, QuickBooks export and website tow requests merged

- #126 and #127: safer map tooltips and names, a size cap on every request body, a separate connection pool for rate limits, the impound list filtered before its cap, control characters refused in sign-in emails, API docs off in staging and production, the unpaid amount hidden without `payments.view`, and scheduled deletion of location points older than 30 days.
- #128: a dated ignore list for the Python dependency scan. `CVE-2026-137940` (Pillow 13.0.0, no fixed release at the time) is skipped until **2027-01-24**, when the scan fails again unless it's upgraded or renewed. jsdom moved to 29.1.1 (tests only).
- #130: a QuickBooks Online export file of invoices plus a payments list. A file only; there's no live connection.
- #129 and #131: website tow requests. A public endpoint fills a review queue, the owner makes the website key, and an optional alert email goes out. Migration `0028_web_requests`. ChatGPT's review of #131 found no blocker and suggested a separate test for the daily limit, which isn't written yet.
- `main` is `4c7ce3c`; all six CI jobs passed.

## 2026-12-27 — Status documents caught up; test-week script fixed

- README, roadmap, coordination, this log, the message board, the Azure runbook's status and the security review were checked against `main`, the merged PRs, GitHub Actions and issue #83, after ChatGPT's status report the same day.
- On `preview/wayne-test` only (`2fd59f7`): the checklist no longer says a new website key gets past the 15 minute duplicate check (the check is company, phone and pickup), and `scripts/dev-web-request.sh` asks for the key at a hidden prompt instead of taking it in the command.
- The owner's walkthrough results, and whether the Azure PoC was kept or deleted, aren't recorded yet.
- No product code, migration or Azure change.

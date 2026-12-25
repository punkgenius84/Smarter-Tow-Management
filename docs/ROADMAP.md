# Smarter Tow Management — Development Roadmap

**Status:** Working plan; update as scope and evidence change.  
**Initial market:** Florida  
**Product direction:** Web-first, mobile-responsive driver workflows, multi-company SaaS foundation.

This roadmap separates the long-term product vision from the order in which we should build and validate it. A planned capability is not an implemented capability.

## Status snapshot (2026-12-15, `main` @ `97adc50`)

Verified against `main` and its GitHub Actions checks on 2026-12-15: all five jobs on `97adc50` passed (Backend checks, Backend checks on the SQLAlchemy 2.0 floor, Frontend build, Container release rehearsal, Azure PoC template and guardrails). Since the 2026-12-03 snapshot, PRs #66, #68, #70–#72, #74–#77, #79–#82 and #84–#86 merged (Azure PoC preparation and Phase 1, docs reconciliation), then on 2026-12-14 the GUI build-out #87–#91, #92 (docs), #93 (screens for API-only features), #94 (Milestone 4), #95 (Milestone 5), #96 (SQLAlchemy 2.0 floor CI) and #97 (Milestone 7 recorded payments), and on 2026-12-15 the ChatGPT review handoff notes (`8caedb2`) and #114 (audit tests no longer depend on row order, `97adc50`). **API** means tested through the backend HTTP API; **E2E** means the workflow is also available in the web app. Neither means production-ready: no production environment is deployed.

| Area | State | Evidence |
| --- | --- | --- |
| Tenant identity, memberships, roles, audit | **Done (backend)** | #1, #6, migration `0001` |
| Browser sessions, CSRF, login throttling | **Done (API + E2E login)** | #4 (ADR-0006), #10, `0002`-`0004` |
| Separate migrator/runtime DB roles | **Done** | #12 (ADR-0007 phase 1). RLS itself is *not* enabled. |
| Team: invites, roles, suspension | **API + E2E** (single-use invite links, Team page, role change and suspension) | #89, #93 |
| Fleet: trucks, driver profiles, duty | **API + E2E** (set up trucks and drivers in the app) | #13, #88 |
| Truck inspections, defects, maintenance, document and license reminders, truck VIN check | **API + E2E** | #94 (`0019`) |
| Customers, jobs, vehicles, job event history | **API + E2E** | #16, #31, #43 |
| Job lifecycle state machine | **API + E2E** (dispatcher and driver status steps) | #18, #31 |
| Assignment, queues, truck suitability | **API + E2E** (assign and dispatch) | #19, #31 |
| Rate schedules, estimates, accepted quotes | **API + E2E**, including a first schedule from a public starting sheet | #20, #24, #31, #49, #88 |
| Final measurements, odometer corrections, on-scene add-ons, invoices, discounts with PIN | **API + E2E** | #21, #22, #26, #46, #47, #93 |
| Driver photos, customer signatures, navigation handoff | **API + E2E** | #90 |
| Live GPS sharing on active jobs, dispatcher map | **API + E2E** (browser location while a job is active; no native phone app) | #91 |
| Impound custody: intake, lot spot, holds, release with ID check, call parties | **API + E2E**; no storage charges or legal rules | #95 (`0020`) |
| Recorded payments, refunds, voids, receivables aging | **API + E2E**; records only, no card processor or money movement | #97 (`0021`) |
| Reports: calls, invoiced, collected, still owed, per driver, per day | **API + E2E** (owner and billing; printable) | #118 |
| Account statements for commercial and motor-club accounts | **API + E2E** (printable from Accounts and the customer directory) | #119 |
| Dispatch HTTP API (error contract, tenant resolution) | **Done** | #27 (`docs/API.md`) |
| Rate limiting (sensitive endpoints, per-user budgets) | **Done** | #29, #33 |
| Company-admin TOTP two-factor | **API + E2E** | #30, #31 |
| First-owner bootstrap; support MFA reset | **Done** (operator-run CLIs; no web UI by design) | #35, #38, #37 |
| Dev stack and synthetic demo data (Codespaces) | **Done (dev only)** | #87 |
| Account email (password reset, verification, PIN recovery, notices) | **API + E2E** (#101, #103; forgot-password, reset and verify-email screens in PR #117); mail off until a host configures it | `docs/EMAIL_RECOVERY_PLAN.md` |
| Subscription billing / self-service sign-up | **Decided, deferred** | #28 (`docs/BILLING.md`) |
| Dispatch continuity, redundancy, disaster recovery | **Plan approved**; nothing drilled | #50 (`docs/RELIABILITY.md`, ADR-0009) |
| Florida notice timelines and letters (Milestone 6) | **Not started**; records-only groundwork in open PR #99; timelines wait on cited research | #67 |
| Payment processing, integrations, native GPS app | **Not started** | |
| Impound daily storage rate (owner sets it; release screen shows rate × days; not invoiced) | **Open PR** (branch `feat/impound-storage-rate`, stacked on `feat/impound-release-balance`) | migration `0027_impound_storage_rate` |
| Customer and past-call import (TowBook and other exports) | **Open PRs** #112 and #113, not merged | #73 |

**Open PRs on 2026-12-15:** #98 (demo team per role), #99 (notice records), #100 (security review), #101 and #103 (account email), #102 (new app shell and tenant company name), #104 (status controls after dispatch), #105 (edit drivers and driver phone), #106 (this status catch-up), #107 (edit a call), #108 (customer history), #109 (route miles), #110 (map pins), #111 (company branding), #112 (customer import) and #113 (past-call import). #99 to #113 are stacked: #99 and #103 on #101, #102 on #99, #104 and #105 on #102, #107 on #104, then #108 to #113 each on the one before, with #111 also carrying #105. The migrations form one chain: `0021_payments` → `0022_account_email` (#101) → `0023_notices` (#99) → `0024_driver_phone` (#105) → `0025_company_branding` (#111) → `0026_imported_calls` (#113). Proposed merge order, one at a time with merge commits, retargeting each next PR to `main`: #100, #101, #103, #99, #102, #104, #105, #107 to #113; #98 and #106 any time. Re-check this list against GitHub right before each merge.

**Launch gates (still open):**

- **Hosting provider and deployment remain undecided.** The owner approved ADR-0009's vendor-neutral criteria, but has not selected a provider. `HOSTING_COMPARISON.md` (PR #59) scores Azure, AWS, Google Cloud and DigitalOcean against them without selecting one. No production environment, deploy workflow or runtime secret injection exists. The only IaC is the PoC's (`infra/azure-poc/`), which is not Phase 1 infrastructure.
- **Azure free-trial PoC: Phase 1 deployed in Central US** (2026-12-07, synthetic data only), Phase 2 apps-only template merged in #86 and not run. Every Azure action is the owner's. Teardown by 2026-12-29 is mandatory. No upgrade, Marketplace, DNS, real data or customer traffic.
- **Dispatch continuity / disaster recovery:** owner-approved targets and design only. The §7.1–7.6 runbooks are written (`operations/RUNBOOKS.md`, PR #59) but host-specific steps and rehearsal remain. The `RELIABILITY.md` §9 checklist remains required before the first real company: redundant app instances and database standby, PITR plus independent backups, monitoring, rehearsed runbooks, and passing restore/failover drills. No reliability or uptime claim may be published before deployment and testing.
- **Duplicate prevention:** the mandatory pre-launch idempotency work for `send_estimate`, `create_customer` and `add_job_note` is **complete**, merged in PR #53 (`492be1c`), with sequential, concurrent, changed-payload and tenant-isolation coverage.
- **Account email** is in open PRs #101 and #103; mail stays off by default until a host configures it.
- **PostgreSQL RLS** (ADR-0007 phases 2+) is not enabled.
- **Screens for API-only features** (odometer corrections, on-behalf measurements, discounts with PIN) shipped in #93. Building a rate schedule entirely from scratch is still API/CLI only. No API lists a company's approvers yet, so publishing uses the signed-in approver.
- **Existing companies need an owner-approved `role_sync --apply`** to get the Milestone 5 and 7 permissions; nobody has run it.
- **Tax:** jump-start taxability is pending accountant confirmation; currently untaxed (owner decision).
- **Legal check before charging:** Florida auto-renewal statute review for billing (`BILLING.md`).

**Phase 0 operational safety (issue #55, merged in PR #56):** readiness probe, request IDs and redacted JSON logs (`OPERATIONS.md`), paper back-entry with received time and unique run-sheet reference (ADR-0010), and a printable run sheet with paper-dispatch runbook. Merged to `main` as `ba6ad3c`; post-merge CI passed. Implemented and tested in CI, **not deployed**.

**Phase 0 deployment preparation (issue #57, merged in PR #59 as `e63758c`; post-merge CI [46902374830](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/46902374830) green).**
- *Implemented and tested in CI:*
  - a strict staging/production configuration preflight (`python -m app.config_check`, requiring separate runtime and migrator roles);
  - hash-locked Python and npm dependencies with a drift check;
  - a non-root backend image;
  - a container release rehearsal job (preflight → migrate → grants → start → readiness → smoke test);
  - a post-deploy smoke test;
  - `503` with `Retry-After` for transient database unavailability (other database errors stay `500`).
- *Written, not rehearsed:* RELIABILITY §7.1–7.6 runbooks (`operations/RUNBOOKS.md`; queue replay is not applicable yet), `DEPLOYMENT.md` (release contract, configuration reference, IaC approach, staging checklist) and `HOSTING_COMPARISON.md`.
- *Planned:* IaC (none is written until a host is chosen), staging, a deploy workflow, metrics and alerting, and drills.
- *Hosting research findings:*
  - Azure, AWS RDS Multi-AZ and Cloud SQL HA document a synchronous standby.
  - DigitalOcean's standard standby replication is documented as eventually consistent.
  - Azure's Burstable tier can't use zone-redundant HA, and Azure bills HA for both replicas (about $260/month database compute at third-party-reported list prices).
  - Google Cloud qualifies only on Enterprise Plus, which is unpriced pending the calculator.
  - All figures need vendor-calculator confirmation. The owner has an existing Azure account and a displayed $200/30-day trial offer; the signup date and remaining credit are unknown. The 30 days run from signup, the subscription is disabled at expiry unless upgraded, and the credit excludes Marketplace purchases and support plans. Azure is the leading evaluation candidate, not a selected provider. No resource creation, spend, subscription change or deployment is authorized. Email plan Step A is not started.
## Milestone 0 — Repository and engineering foundation

**Goal:** Make the project safe and repeatable to develop.

- Project blueprint, architecture, data-model, security, integration, and Florida compliance documentation.
- CI for backend and frontend.
- Dependency and secret-management practices.
- Shared AI coordination and development handoff records.
- Branch, pull-request, migration, and review discipline.

**Exit criteria:** New contributors can understand the project, run checks, and follow the same development process.

## Milestone 1 — Multi-tenant identity and access foundation

**Goal:** Establish company/user identity and enforce tenant boundaries before operational data is introduced.

- Companies and global users.
- Company memberships and membership states.
- Company roles and permissions.
- Separate platform-level administrator authority.
- Auditable security-sensitive actions.
- Verified authentication/session lifecycle.
- Server-side active tenant resolution and object-level authorization.
- Tenant-isolation tests, including negative cross-company access tests.
- Review PostgreSQL Row-Level Security as defense in depth.

**Exit criteria:** A verified user can belong to the permitted company or companies; access is denied by default; tenant A cannot read or mutate tenant B records; privileged platform access is explicit and audited. Migrations and tests pass against PostgreSQL.

**Current state (2026-11-30):**

- **Implemented:** identity, memberships, roles and audit (#1); the authorization service and escalation-safe role assignment (#6); browser sessions, CSRF and login throttling (#4/ADR-0006, #10); separate migrator and runtime DB roles (#12); company-admin TOTP (#30); the first-owner bootstrap CLI (#35, #38); the support MFA reset CLI (#37).
- **Not done:** PostgreSQL RLS (ADR-0007 phases 2+), password recovery (plan only, #39), platform-admin web tooling, and invitations / self-service sign-up.
- *History: on 2026-11-24 only PR #1 (`6bafb86`) had merged.*

## Milestone 2 — Core company setup and dispatch MVP

**Goal:** Make a towing company able to run a basic job from intake to completion.

- Company profile, settings, staff, drivers, and trucks.
- Customers and contact records.
- Tow/service call intake.
- Dispatch board and assignment workflow.
- Job status state machine and history.
- Configurable platform defaults and company rate schedules.
- Estimate calculation and clear estimate/final distinction.
- Immutable rate and price snapshots for completed quotes/invoices.

**Exit criteria:** A company can create a customer and call, estimate a price, assign a suitable driver/truck, progress the job, complete it, and retain a reproducible financial record.

**Current state (2026-11-30):**

- **Backend/API:** the full dispatch-to-invoice path works end to end over HTTP, with immutable pricing snapshots (#13-#27).
- **Web app:** covers the whole path: call intake with customer pick/create, customer directory and job history/notes (#43); estimate → customer acceptance → quote → assign → dispatch → status steps (#31); pricing history and invoice issuing (#46); rate-schedule viewing, one-rule revision and PIN-approved publishing (#49). The exit criterion is met **end to end in the web app**, though not in production (no deployment yet; see *Launch gates*).
- **Remaining limitations:** creating a rate schedule from scratch is API/CLI only; there is no approver picker (publishing uses the signed-in approver because no API lists approvers); discounts with PIN approval, odometer corrections and dispatcher on-behalf measurements are API only. Idempotency for `send_estimate`, `create_customer` and `add_job_note` is implemented and merged in PR #53.

## Milestone 3 — Driver experience

- Responsive driver portal.
- Assigned job queue and job acceptance.
- Status updates, navigation handoff, arrival and completion.
- Photos, condition reports, signatures, and receipts as appropriate.
- Permission-based location handling and clear privacy controls.

**Exit criteria:** A driver can complete the assigned workflow on a phone without needing the desktop dispatch interface.

**Current state (2026-11-30):**

- **In the web app:** a responsive driver job list and status steps (#31).
- **API only:** odometer readings and on-scene reports (winch, skates) (#26).
- **Not started:** photos, signatures, navigation handoff and location.

## Milestone 4 — Fleet and vehicle intelligence

- Truck/equipment specifications, capacity, availability, and suitability.
- Inspections, maintenance, insurance/registration reminders.
- VIN/plate capture and vehicle identification.
- Ground-clearance and truck-suitability intelligence.
- Evaluate approved reuse/integration of the separate Tow-App repository.
- Preserve source provenance and confidence; do not invent missing vehicle specifications.

**Exit criteria:** Dispatch can distinguish an available truck from a truck suitable for the vehicle and service requirements.

**Current state (2026-11-30):**

- **Implemented:** truck specs, plus a suitability check (`suitable` / `unsuitable` / `unknown`) using only facts the dispatcher recorded on the job. Missing facts mean `unknown`, which needs an override with a reason (#13, #19).
- **Implemented (2026-12-14, PR for `feat/fleet-inspections`):** driver walk-around inspections with defects; an out-of-service defect takes the truck out of service until resolved; maintenance log with next due date or mileage; insurance, registration and other dated documents; a *Coming due* reminder list (documents, service, driver licenses, unsafe trucks); VIN check-digit validation for trucks as well as job vehicles.
- **Not started:** ground-clearance and vehicle-spec intelligence, plate lookup, and Tow-App reuse (needs the owner's licensing/provenance decision first).

## Milestone 5 — Impound inventory and custody

- Vehicle intake, condition, photographs, lot/space, and movement history.
- Holds, release controls, custody records, and storage calculations.
- Authorized stolen-vehicle screening workflows with human verification.
- Clear audit trails for custody and status changes.

- **Call parties with postal addresses** (issue [#67](https://github.com/punkgenius84/Smarter-Tow-Management/issues/67)). Today, contacts belong to customers and hold only phone or email. Milestone 5 must add parties on a call (owner, lienholder, insurer, other) with a role and a postal address, because Milestone 6 letters may go only to parties already on the call.

**State (2026-12-14, PR for Milestone 5):** built: intake from a finished tow (vehicle snapshot, lot spot, condition, keys), moves, holds that block release until lifted, a fail-closed release with an ID check, lot notes, the full custody history, and call parties with postal addresses and their source (issue #67). Intake photos use the job's existing photo evidence. Not built: storage charges (left disabled until rates and rules are configured and cited), stolen-vehicle screening (needs an authorized provider; Milestone 6/8), and a payment check at release (Milestone 7; staff use an "unpaid" hold meanwhile).

**Exit criteria:** Vehicle custody and release history is traceable, permission-controlled, and not based on unverified database matches.

## Milestone 6 — Florida compliance workflows

- Configurable notice and lien timelines.
- Owner/lienholder research records and evidence.
- Certified-mail and delivery tracking.
- Holds, releases, and auction workflows.
- Jurisdiction- and tow-type-aware configuration.

**Depends on Milestone 5** (custody records and call parties) and on the outbox/queue for any external sending. Planned in issue [#67](https://github.com/punkgenius84/Smarter-Tow-Management/issues/67). The workflow, in order:
1. **Title and theft evidence:** NMVTIS through an authorized provider. Results are flags with provenance (provider, query time, source), never a legal title clearance.
2. **Owner, lienholder and insurer research:** evaluate Florida DMV123 / Auto Data Direct. Confirm lawful purpose, DPPA, credentials, permitted use, retention and terms before any live lookup.
3. **Notices:** verify the current Florida-approved notice services and products (including whether Auto Data Direct's DirectPost-Office is still the applicable product, and whether it has an API) and Beacon/TowLien. Record the notice, recipients, method, mailing date, tracking, delivery or return evidence, exceptions and deadlines.
4. **Letters:** a letter can be sent from a call's workflow or from a central **Letters** section. An ad-hoc letter still requires choosing the call first. Recipients must already be parties on that call with a postal address; no typed-in recipients. Store the recipient, the address snapshot, the template version, the sender, the time and the delivery evidence in the audit history.
5. **Auction/release readiness:** a jurisdiction- and tow-type-aware timeline with explicit holds and human review. It fails closed on missing or conflicting records, returned mail, unresolved holds or uncertain deadlines. A successful lookup or a sent notice never makes a vehicle auction-eligible on its own.

Before implementation: verify each provider's capabilities, current product names, API or portal availability, pricing, contracts and legal permissions; review current Florida law and procedure; and test deadline rules (weekends, holidays, exceptions, boundaries). Provider adapters stay modular so other states and providers can be added. Only synthetic data in development and tests. No contracts, paid lookups or paid mailings without the owner's explicit approval. These provider integrations also follow Milestone 8's rules.

**State (2026-12-15, groundwork PR):** started on the owner's 2026-12-15 message ("maybe start milestone 6", then "make sure those still open items get done"), limited to records: a notice or letter to a current call party with a mailing address (address copied at the time), and what happened to it (mailed with tracking, delivered, returned with a reason, cancelled, notes). Permissions `notices.view` (dispatcher, billing, owner) and `notices.manage` (dispatcher, owner); existing companies need an owner-approved `role_sync`. **Not built, and not started:** letter wording or templates, any deadline or timeline, auction or lien readiness, NMVTIS, owner/lienholder lookups, mailing providers or any sending. Those still wait for cited research and the provider checks above.

**Exit criteria:** Workflows have been checked against current authoritative requirements and reviewed by qualified Florida counsel or a towing compliance specialist. Software configuration alone does not establish legal compliance.

## Milestone 7 — Billing and financial operations

- Invoices, account billing, motor-club billing, payments, partial payments, credits, disputes, and refunds.
- Accounts receivable and aging.
- Accounting integrations after access and contracts are verified.
- Reconciliation and audit history.
- Tax handling reviewed for applicable jurisdictions.

**Exit criteria:** Financial records are traceable, reproducible, and reconcile with supported payment/accounting sources.

**Current state (2026-11-30):**

- **Implemented (API):** issued invoices as immutable snapshots with exact replay (#21); per-line taxability and the Ocala/Marion rate in the company rate sheet, per owner decisions (#24); invoice discounts behind PIN approval (#25).
- **Not started:** accounting integrations, credits, disputes and a card processor.
- **Built (2026-12-25):** a QuickBooks Online export file (Reports page, "Download for QuickBooks"): invoices issued in a date range in QuickBooks Online's invoice import format, plus a payments list. A file only; a live QuickBooks Online connection is not started.

**State (2026-12-14, PR for Milestone 7 recorded payments):** built: payments, partial payments, refunds and voids **recorded by staff** against a job's issued invoice (cash, check, card on an outside terminal, bank transfer, motor club, account billing, other), the balance (invoice total minus payments plus refunds, voided entries excluded), a payments panel on each job, and a Receivables page with aging (0–30, 31–60, 61–90, over 90 days since the invoice was issued). Records only: nothing connects to a card processor and no money moves; card numbers are refused in every text field. Every entry is append-only and audited; a mistake is undone by a void with a reason, never an edit. Not built: account statements, credits, disputes, motor-club claim tracking, payment checks at impound release, and accounting exports.

## Milestone 8 — External integrations

Prioritize only after core workflows are stable:
- Maps, routing, and geocoding.
- Email/SMS notifications.
- Motor-club and dispatch networks.
- Payment providers.
- Accounting.
- Telematics/GPS.
- Authorized vehicle data sources.

Every integration requires verified access, documented terms/costs, data contracts, retries, duplicate handling, monitoring, and a safe failure path. Candidate providers in documentation are not active integrations.

**Current state (2026-11-30):** none are active.

- **Email (Resend):** the owner has a key named `RESEND_API_KEY` and a verified domain, but no code sends email. The plan is in `docs/EMAIL_RECOVERY_PLAN.md`; Step A is not yet authorized.
- **Payments:** Stripe is chosen for later (BILLING.md).

## Milestone 9 — Commercial readiness

- Subscription plans and entitlements.
  - **Decided, deferred (owner, 2026-11-29):** self-service sign-up behind a 7-day card-required trial; $100/month, $500/6 months, $1,000/year on Stripe (optional USDC). Terms are in [BILLING.md](BILLING.md); the accounts the owner opens are listed in [OWNER_SETUP.md](OWNER_SETUP.md). Not scheduled. Build only when the owner says to.
- Company onboarding, trial/activation, suspension, and offboarding.
- Tenant-specific company branding and white-label presentation across the application and supported documents/communications (issue [#69](https://github.com/punkgenius84/Smarter-Tow-Management/issues/69)); neutral defaults for unconfigured tenants and automated cross-tenant isolation tests.
- Tenant-aware exports and retention controls.
- Backup/restore and disaster recovery.
- Security, privacy, accessibility, and load testing.
- Operational monitoring, support procedures, and deployment runbooks.

**Exit criteria:** The platform can support multiple independent companies with tested isolation, supportable operations, and reviewed commercial/legal requirements.

## Prioritization rules

1. Protect tenant isolation and data integrity before adding more operational features.
2. Build the shortest complete dispatch-to-invoice workflow before advanced integrations.
3. Prefer modular, testable capabilities over large coupled releases.
4. Treat pricing, financial records, custody, and compliance timelines as high-risk domains requiring explicit tests and review.
5. Keep the MVP usable; do not block it on integrations that are not essential to the first company deployment.
6. Update this roadmap when a milestone changes; record material architectural decisions in `docs/DECISIONS/`.

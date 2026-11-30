# Smarter Tow Management — Development Roadmap

**Status:** Working plan; update as scope and evidence change.  
**Initial market:** Florida  
**Product direction:** Web-first, mobile-responsive driver workflows, multi-company SaaS foundation.

This roadmap separates the long-term product vision from the order in which we should build and validate it. A planned capability is not an implemented capability.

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

**Current state (2026-11-24):** PR #1 merged to `main` at `6bafb8659d8ab12c19783cafd2b862a90690b03e`. The database identity, membership, role/permission-scope constraints, audit foundation, and fail-closed tenant query helper are in place. Authentication/session lifecycle, company provisioning, runtime permission resolution, and PostgreSQL RLS remain incomplete. Proposed browser authentication design is in ADR-0006 and awaits owner decisions and independent review.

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

## Milestone 3 — Driver experience

- Responsive driver portal.
- Assigned job queue and job acceptance.
- Status updates, navigation handoff, arrival and completion.
- Photos, condition reports, signatures, and receipts as appropriate.
- Permission-based location handling and clear privacy controls.

**Exit criteria:** A driver can complete the assigned workflow on a phone without needing the desktop dispatch interface.

## Milestone 4 — Fleet and vehicle intelligence

- Truck/equipment specifications, capacity, availability, and suitability.
- Inspections, maintenance, insurance/registration reminders.
- VIN/plate capture and vehicle identification.
- Ground-clearance and truck-suitability intelligence.
- Evaluate approved reuse/integration of the separate Tow-App repository.
- Preserve source provenance and confidence; do not invent missing vehicle specifications.

**Exit criteria:** Dispatch can distinguish an available truck from a truck suitable for the vehicle and service requirements.

## Milestone 5 — Impound inventory and custody

- Vehicle intake, condition, photographs, lot/space, and movement history.
- Holds, release controls, custody records, and storage calculations.
- Authorized stolen-vehicle screening workflows with human verification.
- Clear audit trails for custody and status changes.

**Exit criteria:** Vehicle custody and release history is traceable, permission-controlled, and not based on unverified database matches.

## Milestone 6 — Florida compliance workflows

- Configurable notice and lien timelines.
- Owner/lienholder research records and evidence.
- Certified-mail and delivery tracking.
- Holds, releases, and auction workflows.
- Jurisdiction- and tow-type-aware configuration.

**Exit criteria:** Workflows have been checked against current authoritative requirements and reviewed by qualified Florida counsel or a towing compliance specialist. Software configuration alone does not establish legal compliance.

## Milestone 7 — Billing and financial operations

- Invoices, account billing, motor-club billing, payments, partial payments, credits, disputes, and refunds.
- Accounts receivable and aging.
- Accounting integrations after access and contracts are verified.
- Reconciliation and audit history.
- Tax handling reviewed for applicable jurisdictions.

**Exit criteria:** Financial records are traceable, reproducible, and reconcile with supported payment/accounting sources.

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

## Milestone 9 — Commercial readiness

- Subscription plans and entitlements.
  - **Decided, deferred (owner, 2026-11-29):** self-service sign-up behind a 7-day card-required trial; $100/month, $500/6 months, $1,000/year on Stripe (optional USDC). Terms are in [BILLING.md](BILLING.md); the accounts the owner opens are listed in [OWNER_SETUP.md](OWNER_SETUP.md). Not scheduled. Build only when the owner says to.
- Company onboarding, trial/activation, suspension, and offboarding.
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

# Smarter Tow Management — Project Context & Product Blueprint

**Status:** Living product specification and project source of truth  
**Initial market:** Florida, United States  
**Platform:** Web-first application with a mobile-responsive driver experience  
**Business model:** Internal company deployment first; commercially scalable multi-company SaaS architecture  
**Last foundational decision set:** 2026-11-23

## 1. Executive summary

Build an original, professional towing-company operating platform that manages the full lifecycle of a towing job and the business processes around it: customer intake, quotes, dispatch, driver execution, vehicle delivery or impound, storage, invoicing, payment, notices, liens, release, auction, and reporting.

The product may be informed by capabilities commonly found in established towing software, but it must use its own brand, interface, workflows, implementation, and independently developed code. Do not copy proprietary source code, protected assets, or another vendor's distinctive expression.

The first deployment should be useful to one towing company and its employees. The system architecture must support multiple independent towing companies from the first database and authorization design. Each tenant must have isolated users, jobs, customers, rates, trucks, vehicles, documents, and financial records.

## 2. Confirmed decisions

| Area | Decision |
|---|---|
| Product name | Smarter Tow Management |
| Repository | `punkgenius84/Smarter-Tow-Management` |
| Initial market | Florida |
| Audience | Both: one company's operations and future commercial customers |
| Platform | Web |
| Driver interface | Responsive mobile web; PWA capability desirable |
| Native apps | Not required for the initial release |
| Pricing configuration | Platform defaults plus company-specific rates and overrides |
| Tenant model | Multi-tenant from day one |
| Platform control | Central platform super-admin |
| Company control | Each company has its own administrators and role-controlled staff |
| Vehicle intelligence | Evaluate integration/reuse of the separate Tow-App VIN, vehicle, ground-clearance, and truck-suitability work |

These decisions are product direction. They do not imply that any integrations, legal permissions, or third-party data rights have already been obtained.

## 3. Product vision and principles

The platform should make towing operations easier to coordinate, price, document, audit, and manage. It should be dependable during busy dispatch periods and understandable to office staff and drivers who are not technical users.

Core principles:
- Fast, clear workflows with minimal duplicate data entry.
- Mobile-first driver screens and desktop-efficient dispatch screens.
- Accurate pricing with transparent line items and historical snapshots.
- Strong tenant boundaries and role-based permissions.
- Traceable operational, compliance, and financial actions.
- No fabricated VIN data, vehicle measurements, customer details, legal dates, or integration results.
- Safe failure behavior when a data provider or external service is unavailable.
- Build a usable core before expanding into every advanced integration.

## 4. Users, tenants, and access

### Platform-level roles
- **Platform super-admin:** manages tenant lifecycle, platform configuration, subscription entitlements, system health, and support access under audited controls.
- **Platform support/operator:** limited support access granted by explicit permission; sensitive tenant data access must be justified, scoped, time-limited where practical, and audited.

### Company-level roles
- **Company owner/admin:** company settings, staff, rates, customers, fleet, financial configuration, and reporting.
- **Dispatcher:** call intake, quoting, assignment, job monitoring, customer communication, and permitted adjustments.
- **Driver:** assigned jobs, accept/decline where enabled, navigation, status updates, photos, signatures, and completion data.
- **Lot/impound staff:** vehicle intake, lot location, condition, movement, storage, release workflow, and documents.
- **Accounting/billing:** invoices, payments, statements, account billing, adjustments, and financial reports.
- **Manager/supervisor:** operational oversight and approved exception handling.
- **Read-only/auditor:** explicitly scoped access without write permissions.

Permissions should be granular and deny by default. A person may belong to more than one company only through explicit membership records. A user's membership in one tenant must not imply access to another.

## 5. Main product modules

### 5.1 Dispatch and job management
- Create calls from phone, walk-in, police/agency, motor club, commercial account, web form, or approved integration.
- Capture caller/customer, contact details, service type, pickup, destination, vehicle, notes, urgency, source, and requested timing.
- Quote and explain charges before dispatch where applicable.
- Assign a qualified driver and suitable truck; show availability and assignment conflicts.
- Track job status, ETA, dispatch notes, customer updates, timestamps, and event history.
- Support cancellation, hold, reassignment, exception, and supervisor review.

Suggested lifecycle (configurable): New → Quoted → Dispatched → Driver Accepted → En Route to Pickup → Arrived at Pickup → Hooked/Loaded → En Route to Destination → Arrived at Destination → Completed. Also support On Hold, Cancelled, and Failed/Unable to Service. Do not force every service type through every step.

### 5.2 Pricing and tow-rate engine
Support a hierarchy:
1. Platform default schedule.
2. Company schedule and company overrides.
3. Customer/account/contract schedule.
4. Motor-club or authorized program schedule.
5. Job-specific adjustment by an authorized role with a reason and audit event.

Potential components include hookup/base fee, loaded mileage, mileage bands, minimums, winching, labor, after-hours/weekend/holiday, accident recovery, dollies/skates, special equipment, heavy-duty service, storage, approved ancillary charges, discounts, and taxes.

Rules may be fixed, per-mile, hourly, percentage-based, tiered, or minimum-charge based. Schedules need effective dates and service/vehicle applicability. The system must distinguish estimate from final amount. A quote/invoice must retain a complete pricing snapshot so later rate changes never rewrite historical jobs. A configured rate is not automatically lawful; applicable rules and disclosures require review.

### 5.3 Driver portal
Responsive phone-first interface for secure login, availability/clock status if enabled, assigned jobs, accept/decline, directions, job status updates, notes, photos, condition/damage documentation, customer signatures, completion, inspection reports, and breakdown reports.

Location collection must be transparent, permission-based, proportionate, and compatible with browser/device limitations. Do not promise continuous background GPS tracking unless the chosen technical approach and user permissions support it.

### 5.4 Fleet and equipment
Manage trucks, VIN/specifications, capacities, equipment, availability, driver assignments, inspections, maintenance, fuel/expenses, insurance/registration reminders, and utilization. Distinguish a truck that is merely available from one that is suitable for a specific vehicle/recovery.

### 5.5 Vehicle inventory and impounds
Capture plate and state, VIN, make/model/year when verified, color, condition, photos, intake date/time, lot/row/space, custody/hold status, movements, owner/lienholder information obtained through authorized channels, storage accrual, release approvals, and full event history.

### 5.6 Vehicle and truck suitability intelligence
Evaluate reuse of the separate Tow-App data and code for VIN decoding, vehicle specifications, ground clearance, wheelbase, curb weight, and truck suitability. Preserve source provenance and confidence. Clearly label verified, manufacturer-published, estimated, and unknown values. Never represent an estimate as an OEM-confirmed measurement. Suitability must account for truck capacity, equipment, loading angle, vehicle condition, and operator judgment—not clearance alone.

### 5.7 Stolen-vehicle screening
If a lawful, authorized screening source is available, a plate/VIN check may create a review alert. A possible match must prompt staff to contact law enforcement for confirmation and document the response. Record source, timestamp, employee, result, and follow-up. A no-match is not proof that a vehicle is not stolen; delayed or third-party records are not authoritative confirmation. Do not claim NCIC access without formal authorization. Do not automatically seize, retain, release, or auction based solely on an unverified result.

### 5.8 Liens, notices, releases, and auctions
Track owner/lienholder research, statutory events and dates, notice generation, certified-mail evidence, returned mail, holds, lien status, release authorization, auction scheduling, sale results, proceeds, and records. Every deadline calculation must cite its configured legal rule and effective date. Florida workflows require current legal validation before production use.

### 5.9 Customers, accounts, and motor clubs
Maintain private customers, commercial accounts, agencies, property managers, motor clubs, contacts, service agreements, rate schedules, billing rules, and history. Integrations must be contractually and technically authorized; do not imply that a provider has an API or approved workflow until verified.

### 5.10 GPS, routing, and telematics
Provide active-job maps, route guidance, ETAs, and vehicle/driver locations where permitted. Evaluate providers based on documented API access, licensing, coverage, accuracy, cost, and data retention. Map/routing services must be abstracted so providers can be changed.

### 5.11 Billing and accounting
Support estimates, invoices, line items, tax handling, payment status, partial payments, refunds/credits, disputes, account billing, statements, AR aging, and exports/integrations such as QuickBooks where authorized. Financial imports and payment events must be idempotent and auditable.

### 5.12 Reporting
Operational and financial reporting: calls/jobs by day and type, revenue, response/completion time, driver productivity, truck utilization, commissions, paid/unpaid/overdue balances, storage revenue, inventory aging, lien/auction status, expenses, and tax summaries. Reports must respect tenant and role permissions.

## 6. Initial MVP

Deliver a coherent end-to-end workflow before attempting every advanced module:

1. Create a company tenant and company administrator.
2. Add users, roles, customers, drivers, and trucks.
3. Configure platform defaults and company-specific rates.
4. Create a tow call and customer estimate.
5. Assign a driver and appropriate truck.
6. Let the driver view the job and update its status from a phone.
7. Complete the job with notes and basic evidence.
8. Generate an invoice with an immutable pricing snapshot.
9. View job history and basic operational/financial totals.

The MVP must include tenant isolation, audit events, authentication, backups, and basic security from the start. Do not postpone these foundations.

## 7. Architecture direction

Working proposal:
- Frontend: React + TypeScript.
- API/backend: Python + FastAPI.
- Primary database: PostgreSQL.
- Realtime dispatch updates: WebSockets or managed pub/sub after requirements validation.
- Background work: queue/worker for notifications, integrations, reminders, and reports.
- Private object storage for photos and documents.
- Authentication with secure sessions/tokens, password reset, MFA for privileged roles, and server-side authorization.
- Cloud deployment with separate development, test/staging, and production environments.

This stack is a recommendation, not an implementation commitment. Validate hosting cost, developer workflow, security, operational burden, and expected scale before locking it in.

## 8. Data and tenant rules

Every tenant-owned record must be scoped to a tenant/company. Tenant identity must be derived from the authenticated server-side membership context—not trusted from a client-supplied identifier. Enforce tenant scope in API services and database access. PostgreSQL Row-Level Security may provide defense in depth.

Use explicit tenant membership and role assignments. Model financial snapshots and event histories as durable records. Use foreign keys, unique constraints, indexes, and migrations. Store timestamps consistently (UTC) and display in the company's configured timezone.

## 9. Integration strategy

Use adapters for VIN decoding, maps, email, payment processors, accounting, motor clubs, telematics, and authorized vehicle-status checks. Each adapter needs configuration, credential isolation, validation, timeouts, retries, idempotency, logging, monitoring, and a safe manual fallback. External provider terms, contracts, rate limits, and access must be verified.

## 10. Florida compliance and data integrity

Florida is the first compliance profile, not a hard-coded assumption for every future tenant. Research and verify current requirements for consensual and non-consensual towing, signage, rate disclosures, storage, notices, lien procedures, auctions, law-enforcement requests, records, taxes, privacy, and payment handling. Keep rules configurable and versioned. Obtain qualified Florida legal/compliance review before enabling statutory deadline automation or representing a workflow as compliant.

## 11. Security, privacy, and reliability

- Tenant isolation tested at API, database, file, background-job, and reporting layers.
- Least privilege and deny-by-default authorization.
- MFA for privileged accounts.
- Encrypted transport and managed encryption at rest.
- Secrets in a secret manager, never in Git.
- Audit sensitive access, exports, pricing changes, status overrides, releases, refunds, and administrative actions.
- Secure private file access with tenant-aware authorization and expiring links.
- Backups, restore tests, monitoring, alerting, and incident response.
- Data minimization, retention schedules, and lawful handling of personal and location data.

See [SECURITY.md](SECURITY.md) for baseline controls.

## 12. Development roadmap

| Phase | Focus | Exit criteria |
|---|---|---|
| 0 | Discovery and repository foundation | Decisions documented, stack validated, local dev/CI plan |
| 1 | Multi-tenant foundation | Auth, tenants, membership, roles, audit, isolation tests |
| 2 | Dispatch and pricing MVP | Calls, customers, drivers, trucks, rate rules, quotes, dispatch |
| 3 | Driver portal | Mobile workflow, status, evidence, completion |
| 4 | Fleet and vehicle intelligence | Fleet records, VIN data provenance, suitability |
| 5 | Impounds and compliance | Inventory, storage, notices, release, validated Florida rules |
| 6 | Billing and reporting | Invoices, payments, AR, reporting |
| 7 | Integrations | Approved providers, adapters, monitoring, retry/reconciliation |
| 8 | Commercial readiness | Tenant onboarding, entitlements, support, exports, security/load review |

## 13. Engineering workflow

- Keep `main` stable.
- Use focused feature branches and pull requests.
- Inspect current repository state before editing.
- Make small coherent batches; avoid unnecessary branch proliferation.
- Add or update tests with behavior changes.
- Run formatting, linting, type checks, unit/integration tests, and builds before merge.
- Use database migrations for schema changes.
- Document architecture decisions and meaningful behavior changes.
- Never commit secrets, real customer data, or production records.
- Do not overwrite user work without inspecting it and obtaining approval where needed.

## 14. Open decisions to resolve during discovery

- Exact hosting provider, deployment region, and expected operating budget.
- Authentication/session approach and identity provider.
- Realtime architecture and background queue.
- Mapping, routing, geocoding, and telematics vendors.
- Payment processor and accounting integration.
- Exact Florida towing/lien legal rules and counsel-approved templates.
- Initial company workflow, job categories, required fields, and invoice conventions.
- Data migration scope and licensing/provenance review for Tow-App vehicle data.
- Subscription plans, billing model, tenant onboarding, and support model.

## 15. Definition of success

A dispatcher can create and price a real job, assign a suitable truck and driver, monitor the work, receive completion evidence, and issue a correct invoice without re-entering the same information. A company administrator can manage its own users, rates, and records. A second tenant can operate in the same platform without any ability to view or alter the first tenant's data. Historical financial records remain explainable and unchanged by later configuration edits.

# Data Model — Smarter Tow Management

**Status:** Conceptual model; not a database migration or finalized schema.

## 1. Modeling rules

- Every tenant-owned row carries a non-null `company_id` (or an equivalent explicit tenant key).
- A tenant-owned record is never accessed using an unscoped primary-key lookup.
- Use foreign keys and tenant-aware composite constraints to prevent cross-company relationships.
- Use UTC timestamps; display in the company's configured timezone.
- Use immutable snapshots for quotes, invoices, and statutory calculations.
- Preserve provenance for externally sourced vehicle and compliance data.
- Store sensitive data only when necessary and define retention/access rules.

## 2. Identity and tenancy

| Entity | Purpose | Key relationships |
|---|---|---|
| users | Global identity and login | memberships |
| companies | Tenant/company profile | settings, memberships, jobs |
| company_memberships | User's role and status within a company | user, company, role assignments |
| roles | Named permission bundles | permissions |
| permissions | Atomic actions | roles |
| platform_admin_assignments | Explicit platform-level access | user |
| subscriptions/entitlements | Commercial plan and feature limits | company |

A user may be a member of multiple companies. Tenant context is selected and validated server-side.

## 3. Operations

| Entity | Purpose |
|---|---|
| customers | Private individuals, agencies, businesses, property managers |
| customer_contacts | Contact methods and authorized representatives |
| customer_accounts | Billing relationships and account settings |
| service_agreements | Contract terms, service scope, and effective dates |
| tow_calls | Intake record and original request |
| jobs | Operational work order |
| job_events | Append-only status and action history |
| job_assignments | Driver/truck assignment history |
| job_notes | Internal/customer-visible notes with visibility |
| job_locations | Pickup, destination, and intermediate locations |
| job_evidence | Photos, signatures, documents, condition reports |

A call may produce one or more jobs if business rules require it. Define this explicitly before schema implementation.

## 4. Pricing and financial records

| Entity | Purpose |
|---|---|
| rate_schedules | Platform, company, customer, contract, or program schedule |
| rate_rules | Effective-dated rule components |
| quote_records | Estimate and its status |
| pricing_snapshots | Immutable resolved calculation inputs and results |
| invoices | Issued billing documents |
| invoice_lines | Itemized charges/credits |
| payments | Payment events and processor references (built as `invoice_payments`, migration 0021: staff-recorded payments, refunds and voids against one issued invoice; no processor; append-only) |
| payment_allocations | Payment-to-invoice application (not needed yet: each recorded entry belongs to exactly one invoice) |
| refunds_credits | Reversals and account credits (refunds and voids built in `invoice_payments`; account credits not built) |
| tax_configurations | Jurisdiction-specific tax settings |
| adjustments | Authorized job/invoice changes and reasons |

Never recompute an issued invoice from today's rate table. Retain the exact rule/version and line-item snapshot used.

## 5. Drivers and fleet

| Entity | Purpose |
|---|---|
| driver_profiles | Company-specific driver details |
| driver_availability | Availability and clock events |
| trucks | Company fleet vehicles |
| truck_capabilities | Capacity and supported service/equipment types |
| equipment | Dollies, skates, winches, straps, tools, etc. |
| truck_equipment | Installed/assigned equipment |
| inspections | Inspection results and evidence |
| maintenance_records | Service and repair history |
| expenses | Fuel, tolls, maintenance, and operating costs |

Driver and truck assignment must preserve history. Availability is not equivalent to suitability.

## 6. Vehicle inventory and compliance

| Entity | Purpose |
|---|---|
| vehicles | Normalized vehicle identity and verified attributes |
| vehicle_identifiers | VIN, plate, issuing state, and identifier history |
| vehicle_data_sources | Provider/source, retrieval time, terms/provenance |
| vehicle_measurements | Ground clearance, dimensions, weight, confidence and source |
| suitability_assessments | Vehicle/truck/job fit result and reasoning |
| impound_records | Custody, intake, condition, and lot assignment (built, migration 0020: one per job, vehicle snapshot, append-only) |
| impound_events | Movement, hold, release, and custody timeline (built: moved, hold_placed, hold_lifted, note, released; one release per vehicle, one lift per hold; append-only) |
| job_parties | Owner, lienholder, insurer or other party on a call with postal address and source (built, issue #67; corrections supersede, removals are withdrawn rows; append-only) |
| storage_charges | Effective-dated storage accrual and adjustments |
| lien_cases | Case status and relevant parties |
| notice_records | Notice content, recipients, dispatch, and delivery evidence (groundwork built, migration 0023: one notice or letter to one current call party with a mailing address, the recipient's name and address copied at the time, kind, method, subject, staff reference; no wording; append-only) |
| notice_events | What happened to a notice (built, migration 0023: mailed with date and optional tracking number, delivered, returned with a reason, cancelled before mailing, notes; one mailed and one ending per notice; append-only) |
| legal_deadline_events | Rule version, trigger, calculated date, review state |
| auction_events | Scheduling, sale outcome, proceeds, and records |
| law_enforcement_checks | Authorized source, time, actor, result, and follow-up |

Legal deadlines must be tied to a versioned, reviewed rule—not buried as unexplained constants.

## 7. Integration and audit

| Entity | Purpose |
|---|---|
| integration_connections | Tenant/provider configuration and credential reference |
| integration_events | Incoming/outgoing event metadata |
| external_id_mappings | Provider ID to internal ID mapping |
| webhook_receipts | Signature/validation and duplicate tracking |
| integration_failures | Retry state and operator review |
| audit_events | Actor, tenant, action, target, timestamp, request ID |
| file_objects | Private storage key, hash, MIME type, uploader, retention |
| notification_events | Email/SMS/push status and provider reference |

Secrets should live in a secret manager; database rows should store secret references, not plaintext credentials.

## 8. Key constraints and indexes

- Tenant-scoped uniqueness for business identifiers (for example, company-local job number).
- Composite foreign keys where necessary to guarantee related records belong to the same company.
- Index `company_id` on tenant-owned tables and combine it with common filters (status, created_at, job date).
- Unique idempotency key per tenant and operation/provider.
- Immutable issued invoice and pricing snapshot records; corrections use credit/adjustment events.
- Restrict hard deletion of financial, legal, audit, and custody records; use documented retention and redaction policies.

## 9. Questions before migrations

- Should a tow call always map one-to-one to a job?
- How are split jobs, multi-truck recoveries, and subcontractors represented?
- Which fields are required for each service type?
- What are the company's job-number and invoice-number rules?
- How are storage rates accrued (calendar day, partial day, grace periods) under the applicable legal rules?
- Which financial events must be immutable versus correctable through reversals?
- What personal data can be retained, for how long, and who can export it?

This document must be translated into reviewed entity definitions and migrations before implementation.

## 10. Implemented foundation status

The first versioned migration (`0001_tenant_identity`) establishes:
- `companies`, `users` (email stored trimmed/lower-cased; enforced by a CHECK constraint)
- `company_memberships` (status limited by a CHECK constraint to invited/active/suspended/removed)
- `role_templates` + `role_template_permissions`: platform-owned built-in role definitions, copied into a company when it is provisioned
- `roles`: every role belongs to exactly one company (`company_id NOT NULL`)
- `permissions` with a `scope` of `company` or `platform`
- `role_permissions`: company roles may hold only `company`-scoped permissions (composite FK to `permissions(id, scope)`)
- `membership_roles` with `company_id` and composite FKs to `company_memberships(id, company_id)` and `roles(id, company_id)`, so PostgreSQL rejects cross-company role assignments
- `platform_admin_assignments`: platform authority, separate from company roles
- `audit_events` (`details` is JSONB; append-only: a trigger rejects UPDATE, DELETE and TRUNCATE)

All `created_at` columns default to `now()` in the database.

SQLAlchemy models and an Alembic migration are present for these identity/tenancy records. This is a schema foundation only: it does not yet provide production authentication, session management, company provisioning, permission enforcement on API routes, PostgreSQL Row-Level Security, or a complete audit-writing service. Those remain explicit implementation work and must be completed before exposing tenant data endpoints.

**Impound storage rate (migration `0027_impound_storage_rate`):** `companies.impound_daily_rate_minor`, nullable cents, checked to be more than 0 and at most 1,000,000 ($10,000 a day). Shown on the impound release screen as rate × days stored; never written to an invoice or pricing snapshot.

**Account email (migration `0022_account_email`, EMAIL_RECOVERY_PLAN.md §5):** `users.email_verified_at`; `account_tokens` (purpose `password_reset` | `email_verify` | `pin_reset`, hashed token, expiry, single use, attempt count, `membership_id` only for `pin_reset`; expired rows purged a day after expiry); `pending_notifications` (the security-notice outbox: kind, non-secret payload, `pending` | `sent` | `failed`, attempts, next attempt). Neither table is append-only; the audit trail stays in `audit_events`.

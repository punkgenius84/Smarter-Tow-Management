# Integration Strategy

**Status:** Discovery plan. No provider integration is represented as active or approved by this document.

## 1. Goals

Connect external systems without making the core dispatch, pricing, and job workflows dependent on one vendor. Every integration must have a documented business purpose, authorized access method, data contract, cost, and failure plan.

## 2. Candidate integration categories

| Category | Possible examples to evaluate | Verification required |
|---|---|---|
| VIN decoding / vehicle data | Authorized VIN data providers; approved reuse of Tow-App data | Source rights, coverage, field provenance, cost, usage terms |
| Maps and routing | Google Maps Platform, Mapbox, alternatives | API terms, billing, geocoding/routing limits |
| Payments | Stripe, Square, or towing-industry processor | Fees, supported payment methods, PCI responsibilities |
| Accounting | QuickBooks and other accounting platforms (a QuickBooks Online **import file** is built, 2026-12-25; no live connection) | API access, mapping, reconciliation, OAuth/security |
| Motor clubs / dispatch networks | AAA, Agero, Allstate, HONK, Urgently, Good Sam, Coach-Net, FleetNet | Contract, API/EDI/email approval, onboarding and certification |
| Telematics / GPS | Samsara, Azuga, Verizon Connect, Webfleet, others | Hardware, API access, location rights, cost, coverage |
| Email / SMS | Transactional email and SMS providers | Consent, opt-out, deliverability, retention, cost |
| Law-enforcement / vehicle status | Only officially authorized channels | Formal authorization, permitted purpose, audit, legal restrictions |

Names are candidates for research only. Listing a provider does not imply a partnership, available API, authorization, or recommendation.

## 3. Adapter contract

Each integration adapter should define:
- Provider identity and version.
- Supported operations and direction (inbound, outbound, sync).
- Authentication method and secret reference.
- Tenant ownership and permission scope.
- Request/response schema and validation.
- Rate limits, timeout, retry policy, and backoff.
- Idempotency and duplicate detection.
- Error categories and operator remediation.
- Data provenance, retention, and deletion rules.
- Health metrics and alerting.

## 4. Safe processing flow

1. Receive or initiate an external event.
2. Authenticate the sender and verify signatures where supported.
3. Store minimal receipt metadata and provider reference.
4. Validate schema, tenant mapping, required fields, and business rules.
5. Detect duplicates using provider IDs/idempotency keys.
6. Convert to an internal command/event.
7. Auto-process only when the mapping and confidence are sufficient.
8. Route ambiguous or incomplete records to a human review queue.
9. Record outcome and allow safe retry without duplicate jobs or charges.

Never invent missing customer, vehicle, location, price, or authorization information to make an integration payload appear complete.

## 5. Email and document intake

Email parsing may assist with dispatch intake only when the company has authorized the mailbox and workflow. Treat message bodies and attachments as untrusted. Extracted data should show source and confidence, with human confirmation for ambiguous fields, rates, or dispatch instructions. Do not automatically accept legal commitments or alter a job's financial terms based solely on an unverified email.

## 6. Payments and accounting

Prefer tokenized or hosted payment flows. Use idempotent payment events and reconcile processor status against internal invoices. Accounting sync must track external IDs, mapping errors, retries, and reconciliation differences. Do not treat a successful API request as proof that funds settled.

## 7. Telematics and location

Confirm driver/employee notice, lawful purpose, provider contract, data ownership, retention, and device/browser behavior. Distinguish last-known location from live tracking and display freshness/accuracy where available.

## 8. Provider onboarding checklist

- [ ] Business need and owner identified.
- [ ] Contract, API terms, and data-use rights reviewed.
- [ ] Test/sandbox credentials obtained securely.
- [ ] Data fields and provenance documented.
- [ ] Tenant mapping and access boundaries tested.
- [ ] Timeouts, retries, idempotency, and duplicate handling tested.
- [ ] Failure queue and manual fallback documented.
- [ ] Monitoring, support owner, and cost limits defined.
- [ ] Privacy, retention, and deletion requirements reviewed.
- [ ] Production approval recorded.

## 9. Existing Tow-App

The separate Tow-App project may provide reusable vehicle intelligence such as VIN decoding, vehicle specifications, ground-clearance records, source references, and truck-suitability logic. Before importing or sharing data/code:
- Inspect the source repository and current schema.
- Preserve source URL/name, retrieval date, confidence, and verification status.
- Review third-party source terms and any licensing constraints.
- Avoid copying stale or lower-confidence values as verified facts.
- Define an import/versioning process and provenance audit.
- Keep the tow-management application functional if the vehicle-data service is unavailable.

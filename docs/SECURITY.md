# Security & Privacy Baseline

**Status:** Required engineering baseline; not a certification or completed security audit.

## 1. Security objectives

Protect tenant confidentiality, operational integrity, financial accuracy, vehicle custody records, employee accounts, customer personal information, documents, and any location data. Security controls are part of the MVP.

## 2. Authentication

- Use a well-maintained authentication implementation; do not invent password cryptography.
- Store passwords only using an approved adaptive password hash.
- Support secure password reset and account recovery.
- Use secure, HttpOnly, SameSite cookies when using browser sessions; protect state-changing requests against CSRF.
- Enforce MFA for platform super-admins and strongly encourage/require it for company administrators.
- Rate-limit login, reset, invitation, and sensitive endpoints.
- Revoke sessions/tokens on logout, password reset, account disablement, and role changes as appropriate.

## 3. Authorization and tenant isolation

- Deny by default.
- Resolve company membership and active tenant context on the server.
- Never trust a client-provided company ID as proof of access.
- Scope every query, mutation, file access, export, report, cache entry, background task, and realtime subscription.
- Enforce object-level permissions in addition to route-level authentication.
- Audit privileged support access and provide no invisible cross-tenant browsing.
- Add automated negative tests: Tenant A cannot read, modify, enumerate, export, or subscribe to Tenant B resources.

The dispatch API (step 6A) applies this per request: the company comes from the URL path, an active membership is resolved for every request, and only then is a `TenantContext` built. Drivers get the same "not found" for writes to jobs that aren't theirs as they do for reads. See [API.md](API.md) §1–3.

Sensitive operations are rate limited in the application (login, PIN approvals, password re-entry, per-user API read/write budgets), with counters shared through PostgreSQL. Network-edge flood protection stays a deployment responsibility. See [API.md](API.md) §6.

Request bodies are capped per route in the application: small forms for sign-in, password reset and invites, 1 MiB for ordinary JSON, and larger caps only for uploads (job photos and signatures, company logo, customer and call imports). A request over its cap gets `413` before its body is read (`app/request_limits.py`). Limiter counters use their own small database connection pool, separate from the pool request sessions use.

The first company and owner are created only by an operator-run, run-once command (`python -m app.bootstrap`); there's no public sign-up or unauthenticated account creation. Company administrators (any role granting `company.members.manage`) must use authenticator-app two-factor; the API enforces it per request for every company they administer. See [API.md](API.md) §7.

PostgreSQL Row-Level Security may be used as defense in depth after connection-pool and transaction-context behavior is carefully designed and tested.

## 4. Data protection

- HTTPS everywhere.
- Encryption at rest for databases, backups, and object storage using managed keys.
- Keep secrets in a secret manager or protected deployment environment; never commit credentials.
- Minimize sensitive personal data and restrict access to legitimate business purposes.
- Use private object storage; verify tenant and role before issuing short-lived download links.
- Avoid sensitive data in logs, analytics, URLs, and error messages.
- Define retention, export, correction, and deletion procedures consistent with legal obligations.

## 5. Audit and integrity

Audit at least:
- Login/security events and role/membership changes.
- Tenant settings and rate schedule changes.
- Quote overrides, invoice issue/void, refunds, credits, and payment reconciliation.
- Job status overrides, assignment changes, cancellations, and completion.
- Vehicle custody, movement, release, lien/notice, and auction events.
- Sensitive record views/exports where warranted.
- Platform support access and tenant administration.

Audit records should be append-only for ordinary application roles and include actor, tenant, action, target, timestamp, request/correlation ID, and reason where applicable. Do not store passwords, tokens, or full payment-card data in audit payloads.

### 5.1 Price-change approval PINs (owner requirement, 2026-11-29)

**What it protects:** publishing a rate schedule (when any rate edit goes live) and applying an invoice discount. Job-level price overrides will use the same gate when they exist. Implementation: `backend/app/price_approval.py`.

- **Personal, never shared.** Each member with `pricing.price_change.approve` sets their own 6-digit PIN (trivial PINs refused). Setting it requires the **account password**. Only an Argon2 hash (`pwdlib`, the account-password hasher) is stored, and PINs never appear in logs, audit details or `repr`.
- **Inline, per change.** The protected call carries the approver and PIN, and the server verifies them in that same call. No token is issued, so nothing can be replayed or left unlocked for other changes, and calling the service or API directly can't skip it.
- **Checked at use.** The approver must be an active member of the same company and hold the permission **at that moment**. Removing the role or revoking the PIN (`company.members.manage`) takes effect immediately. An approver from another company never counts.
- **Throttled.** Per approver in `auth_rate_limits`, committed on a separate connection so a rejected change still counts. Attempts are reserved before hashing, so a parallel burst can't exceed the budget (tested). 5 failures in 15 minutes locks the approver until the window ends. All failures share one generic message.
- **Audited.** The requester, approver, before/after values per changed item, and the reason are recorded.
- **Launch blockers (needs an email/SMS provider):** emailed/texted one-time recovery codes (never the PIN itself), and notifying the account holder when their PIN is set, changed or revoked. Until then, a PIN is reset by setting a new one with the account password, or by an owner/admin revoking it.

## 6. Payments and financial data

Use a reputable payment processor and hosted/tokenized payment components where possible. Do not store raw card security codes. Minimize payment data handled by the application and validate applicable PCI responsibilities with the processor and qualified assessor.

## 7. Driver location and photos

Explain location collection to drivers and request permissions appropriately. Collect only what is needed for dispatch and safety. Account for browser background-location limitations. Restrict access and retention. Photos may contain faces, addresses, license plates, and personal property; protect them as sensitive evidence.

## 8. Integrations and application security

- Validate all external payloads as untrusted.
- Verify webhook signatures where supported.
- Use timeouts, bounded retries, idempotency, and replay protection.
- Apply input validation, output encoding, CSRF protections, and safe file upload checks.
- Prevent SSRF, path traversal, injection, insecure direct object references, and mass assignment.
- Keep dependencies patched and scan them in CI.
- Separate environments and credentials.
- Do not use production customer data in development or test fixtures.

## 9. Operations

- Centralized structured logs with redaction.
- Monitoring and alerting for authentication anomalies, tenant authorization failures, failed jobs, integration queues, and unusual exports.
- Encrypted backups and documented restore drills.
- Incident response and breach-notification procedures reviewed before production.
- Least-privilege access for developers and operators.

## 10. Release gates

Status of each gate, with evidence: [SECURITY_REVIEW_2026-12.md](SECURITY_REVIEW_2026-12.md).

Before production:
- Threat model reviewed.
- Tenant-isolation test suite passes.
- Authorization tests cover all sensitive modules.
- Dependency and secret scans pass.
- Backup restoration demonstrated.
- Logging and alerting verified.
- Data retention and privacy notices approved.
- External integrations and payment scope reviewed.
- Independent security review scheduled at an appropriate stage.
- Price-approval PIN recovery by email/SMS one-time code, and PIN-change notifications (§5.1).

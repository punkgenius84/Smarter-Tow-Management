# Dispatch HTTP API (step 6A)

**Status:** implemented, not production-ready. This is the first HTTP surface over the dispatch, fleet, pricing and invoicing services. The launch blockers listed at the end still stand: the API makes the services reachable, but it doesn't finish authentication.

## 1. Request context: how a request gets a company

ADR-0006 says sessions are tenant-independent and that the company selector is untrusted input. The session doesn't store a "current company". Every company route carries the company in its path:

```
/api/v1/companies/{company_id}/...
```

Each request resolves its tenant on the server, in `app/api/deps.py`:

1. **Authenticate.** `get_authenticated_session` checks the session cookie, the idle and absolute expiry, and that the user is active. No session gets **401**.
2. **Resolve the tenant.** `load_active_membership(user_id, company_id)` must find an *active* membership for this user in that company. It builds the `TenantContext` that every service receives. If it finds none, the answer is **403** `"Company access denied."`. That answer is identical for a company that doesn't exist and one the user doesn't belong to, so company IDs can't be enumerated. The `company_id` in the path is only a request for a company. It is never proof of access.
3. **Writes add CSRF.** Mutating routes depend on `require_csrf`, which checks the trusted `Origin` and the session's `X-CSRF-Token`. Failure is **403**.
4. **Authorize in the service.** Each service checks its own permission against the resolved tenant (`jobs.create`, `pricing.publish`, ...) and scopes every lookup with `scope_to_company`. Object IDs from another company are **404**: they don't exist from this tenant's point of view.

A user who belongs to several companies picks one per request by its path. Nothing is defaulted and no tenant is picked silently. A missing or malformed company ID is a 422 from routing, before any data is touched.

Route handlers stay thin. Each one authenticates, resolves the tenant, validates the body (pydantic, `extra="forbid"`), calls one service function, commits, and serializes the result. Lifecycle, assignment, pricing and measurement rules live only in the services.

## 2. Driver visibility

Drivers (`jobs.view`, without `jobs.view_all`) reach only jobs assigned to them, whether active or queued. That holds for writes as well as reads. A status change, odometer reading or on-scene report against any other job is **404**, the same answer the read routes give. A rejected update therefore can't reveal another job's status or version (`jobs._field_job`). The assigned driver is the only one who can accept a job (DD1). Once a job is completed it leaves the driver's view.

## 3. Error contract

| Status | Meaning | Body |
|---|---|---|
| 401 | No valid session | `{"detail": ...}` |
| 403 | No active membership in the path's company, a missing permission, CSRF/Origin failure, or a failed PIN approval | `{"detail": ...}` |
| 404 | The row doesn't exist in this company, or isn't visible to this actor | `{"detail": "... not found in this company."}` |
| 409 | Stale `expected_version`, or an idempotency key reused for a different request | `{"detail": ...}` |
| 429 | Over a rate limit (see §6) | `{"detail": ...}` plus a `Retry-After` header (seconds) |
| 422 | Invalid input or a domain rule: pydantic errors, `JobError`/`FleetError` messages | `{"detail": ...}` |
| 422 | Status change refused by the state machine | adds `"code"` (for example `quote_required`, `invalid_transition`) |
| 422 | Assignment refused | adds `"problems"`: every reason, not just the first |

Service messages are written for end users and contain no secrets. Unexpected exceptions fall through to a generic 500.

Money and measurements travel as **decimal strings** (`"12.5"`). JSON numbers are refused for those fields, so no float ever reaches the pricing engine. Totals come back as integer minor units (`total_minor`).

Event history leaves out the internal `request_hash` and idempotency keys.

## 4. Routes

All routes below sit under `/api/v1/companies/{company_id}`.

- **Customers:** `GET/POST /customers`, `GET/POST /customers/{id}/contacts`
- **Jobs:** `GET/POST /jobs` (`?status=`, `?limit=` ≤ 500), `GET/PATCH /jobs/{id}`, `GET/PUT /jobs/{id}/vehicle`, `POST /jobs/{id}/notes`, `POST /jobs/{id}/status`, `GET /jobs/{id}/history`
- **Fleet:** `GET/POST /trucks`, `POST /trucks/{id}/status`, `GET/POST /drivers`, `POST /drivers/{id}/duty`, `GET/PUT /drivers/{id}/queue`, `GET /me/jobs`
- **Assignment:** `GET /jobs/{id}/trucks/{truck_id}/suitability`, `POST /jobs/{id}/assignment`, `.../assignment/unassign`, `.../assignment/truck`, `POST /assignments/{id}/activate`
- **Rates:** `GET/POST /rate-schedules`, `POST /rate-schedules/revisions`, `POST /rate-schedules/{version_id}/publish` (PIN approval)
- **Pricing:** `POST /jobs/{id}/price-preview`, `POST /jobs/{id}/estimates`, `POST /jobs/{id}/quote`, `GET /jobs/{id}/pricing`
- **Measurements:** `GET /jobs/{id}/measurements`, `POST .../odometer`, `.../odometer/corrections`, `.../routing-estimate`, `.../deadhead`, `.../driver-reports`
- **Invoice:** `POST /jobs/{id}/invoice` (a discount carries a PIN approval)
- **Approval PINs:** `PUT /me/approval-pin` (requires the current password), `POST /members/{membership_id}/approval-pin/revoke`

Writes that clients may retry (job intake, status changes) accept an `idempotency_key`.

## 5. Not solved here (launch blockers)

- Account bootstrap / tenant provisioning, password recovery, and company-admin MFA (ADR-0006 §9).
- Email/SMS PIN recovery and notifications: no provider has been chosen.
- Network-edge limits (connection floods, unauthenticated request floods): the reverse proxy / hosting layer's job at deployment. The application limits are in §6.
- The dispatch board UI (step 6B).

## 6. Rate limits

All limits live in PostgreSQL (`auth_rate_limits`, keys stored only as HMACs), so every API worker shares them. Each update commits on its own connection: a request that fails or rolls back still counts. Over a limit, the answer is **429** with `Retry-After`.

| What | Limit | Key | Notes |
|---|---|---|---|
| Login | per account+IP 10 / 15 min; per IP 30 / 15 min; per account progressive delay after 5 | account, IP | ADR-0006; PR #10. Successful logins don't consume the IP budget. |
| Price-approval PIN | 5 failures / 15 min per approver | company + approver | A lockout returns the same generic 403 as a wrong PIN, by design. |
| Password re-entry (setting a PIN) | 5 failures / 15 min per user | user | Reserved before the Argon2 check; a success clears the count. Separate from login. Passwords over 1,024 bytes are refused before hashing. |
| Company API reads | 300 / minute per user | user | Counted after the session check and **before** the company-membership check, so probing companies or job IDs isn't free. |
| Company API writes | 120 / minute per user | user | A separate budget, so heavy board polling never blocks a status change. |

Requests with no valid session get 401 and touch no counter. `GET /auth/csrf` has no application limit: it reads no database, so a database-backed counter would cost more than it protects, and cheap unauthenticated floods belong to the edge.

The API budgets add one small committed write per request. They're constants in `app/api/deps.py`.

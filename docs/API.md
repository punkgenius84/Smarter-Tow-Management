# Dispatch HTTP API (step 6A)

**Status:** implemented, not production-ready. This is the HTTP surface over dispatch, fleet, pricing and invoicing services, with browser sessions and company-admin MFA. Account provisioning, password recovery, deployment controls, and other launch blockers listed below remain.

## 1. Browser authentication and company selection

The browser signs in through `POST /api/v1/auth/login`, preceded by `GET /api/v1/auth/csrf` and the `X-Pre-Auth-CSRF` header. The server sets an HttpOnly session cookie and returns a session-bound CSRF token. The client should keep that CSRF token in memory and reacquire it from `GET /api/v1/auth/me` after a page reload.

- `GET /api/v1/auth/me` returns the signed-in user and a current CSRF token.
- `GET /api/v1/auth/companies` returns only active companies in which the signed-in user has an active membership. It returns company ID, membership ID, name, and timezone; it does not grant access to any company.
- Company requests still resolve membership and authorization on every request using the company ID in the route. A browser-selected company ID is a selector, never proof of access.
- `POST /api/v1/auth/logout` revokes the current session and requires CSRF.

When login returns `mfa_required: true`, the password-only session is pending and must call `POST /api/v1/auth/mfa/verify` with an authenticator code or one-time recovery code. Success rotates the session cookie and CSRF token.

### Request context: how a request gets a company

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
| 403 + `code` | A company admin without a verified second factor: `mfa_enrollment_required` (turn on two-factor) or `mfa_verification_required` (sign in again and enter a code). See §7 | `{"detail": ..., "code": ...}` |
| 429 | Over a rate limit (see §6) | `{"detail": ...}` plus a `Retry-After` header (seconds) |
| 422 | Invalid input or a domain rule: pydantic errors, `JobError`/`FleetError` messages | `{"detail": ...}` |
| 422 | Status change refused by the state machine | adds `"code"` (for example `quote_required`, `invalid_transition`) |
| 422 | Assignment refused | adds `"problems"`: every reason, not just the first |

Service messages are written for end users and contain no secrets. Unexpected exceptions fall through to a generic 500. If the database can't be reached, the API returns `503` with `Retry-After` instead; the write's outcome is then unknown, so retry only with the same `idempotency_key` (see below and `docs/OPERATIONS.md`).

Money and measurements travel as **decimal strings** (`"12.5"`). JSON numbers are refused for those fields, so no float ever reaches the pricing engine. Totals come back as integer minor units (`total_minor`).

Event history leaves out the internal `request_hash` and idempotency keys.

## 4. Routes

All routes below sit under `/api/v1/companies/{company_id}`.

- **Customers:** `GET/POST /customers`, `GET/POST /customers/{id}/contacts`
- **Customer history:** `GET /customers/{id}/history?limit=` (1 to 200, default 100) lists the jobs where the customer is the job's customer or billing customer, newest first, with date received, service, status, tow authority, pickup and `roles` (`customer`, `billing`). Needs `customers.view` plus `jobs.view_all` (dispatch) or `payments.view` (billing). With `payments.view` each row also has the latest issued invoice's date, `total_minor`, net `paid_minor`, `balance_minor` and `payment_status` (`paid`, `partial`, `unpaid`, `not_invoiced`), and `owed_minor` totals the balances; without it those fields are `null`. Read-only.
- **Route miles:** `GET /jobs/{id}/routes` (read) says whether routing is set up, the quoted loaded miles, any recorded routed miles and `needs_approval` (routed and quoted miles differ by more than 0.2 mi). `POST /jobs/{id}/routes/lookup` (body `{}`) asks the configured provider for up to three driving routes from pickup to destination and returns each with miles, minutes, a summary and a signed `token` (30 minutes, bound to the job and company). `POST /jobs/{id}/routes/choose` with `{token}` records that route's miles once as the job's `routing_estimate` measurement; the miles come from the token, never from the browser. Tow jobs with a destination only. Lookup and choose need `jobs.dispatch`, or the job's active driver while accepted through at destination. Lookups are limited to 30 an hour per user (`429`). With no provider set up, lookup returns `503` `routing_unavailable`. Provider: `ROUTING_PROVIDER` = `ors` (OpenRouteService, free key) or `google` (Routes API), with the key in `ROUTING_API_KEY`; `demo` gives made-up routes in development only; unset turns routing off.
- **Map points:** `POST /jobs/{id}/locate` with `{expected_version}` looks up each address on the job that has no map point yet and saves `pickup_lat`/`pickup_lng` and `destination_lat`/`destination_lng` through the normal job correction (old and new values in the job history, version bumped, a fixed reason after dispatch). Returns `{job, located, not_found, geocoder_label}`; an address the geocoder can't match is listed in `not_found` and left empty. Needs `jobs.edit`; closed jobs are refused; 120 lookups an hour per user (`429`). Job responses now include the four coordinates (decimal strings or `null`). Geocoder: `GEOCODER` = `census` (U.S. Census Bureau, free, no key, U.S. street addresses), `nominatim` (OpenStreetMap; set `GEOCODER_USER_AGENT`, and `GEOCODER_URL` for your own server), `demo` (made-up points, development only), unset or `off` for none (`503` `geocoding_unavailable`). The address is sent to that service.
- **Company branding (issue #69):** `GET /branding` (any member) returns the company's own `name`, `phone` (E.164), `email`, `address` (up to 300 characters, line breaks kept), `website` (stored without `https://`) and `logo_sha256`. `PATCH /branding` with `{changes: {phone?, email?, address?, website?}}` sets or clears lines (empty or `null` clears); `PUT /branding/logo` with `{content_type, data_base64}` (PNG, JPEG or WebP, at most 2 MB, at least 16 px) stores the logo re-encoded as PNG without metadata, at most 600 px on a side; `DELETE /branding/logo` removes it. Changes need `company.settings.manage` (owner) and are audited (`company.branding_changed`, `company.logo_changed`, `company.logo_removed`). `GET /branding/logo` serves the PNG to members of that company only (`404` if none), with `nosniff` and a sandbox CSP. Every route reads the signed-in company's own row, so one company's branding never reaches another's documents.
- **Jobs:** `GET/POST /jobs` (`?status=`, `?limit=` ≤ 500), `GET/PATCH /jobs/{id}`, `GET/PUT /jobs/{id}/vehicle`, `POST /jobs/{id}/notes`, `POST /jobs/{id}/status`, `GET /jobs/{id}/history`
- **Price-affecting corrections after dispatch:** `PATCH /jobs/{id}` and `PUT /jobs/{id}/vehicle` take `reprice` (default `false`). Once a job is dispatched, a change to service type, tow authority, requested time or vehicle class under an accepted quote that still matches the job is refused (`422`) unless `reprice` is `true`, which also needs `pricing.quote.create` and a reason. The correction event records `repricing: {superseded_quote_id, fields}`; that quote stops counting, the job can then get a new estimate and accepted quote while it's open (not cancelled; accepting never changes its status), and it can't be invoiced until it has one. Jobs with no accepted quote correct as before.
- **Company profile:** `PATCH /profile` `{name}` (`company.settings.manage`, owner): renames the company shown in the app's top left; audited as `company.renamed` with old and new values.
- **Fleet:** `GET/POST /trucks`, `POST /trucks/{id}/status`, `GET/POST /drivers`, `PATCH /drivers/{id}` (phone, license class and expiry, truck classes; reason required, audited as `fleet.driver_updated` with old and new values), `POST /drivers/{id}/duty`, `GET/PUT /drivers/{id}/queue`, `GET /me/jobs`
- **Truck VIN:** `POST /trucks` checks a VIN's shape (17 characters, no I/O/Q) and check digit, like a job's vehicle; `allow_unverified_vin: true` saves one whose check digit doesn't match after a person confirms it.
- **Truck upkeep (Milestone 4):** `GET /trucks/for-inspection` returns the checklist and every truck with its open and out-of-service defect counts, for a member with a driver profile or `fleet.manage`. `POST /trucks/{id}/inspections` `{kind: pre_trip|post_trip, items: [{item, ok, note?, severity?}], odometer?, notes?}` must answer every checklist item once; each failed item needs a note and a severity (`minor` or `out_of_service`) and becomes a defect. `POST /trucks/{id}/defects` `{description, severity}` reports one outside an inspection. **An out-of-service defect takes an in-service truck out of service at once** (audited with `automatic: true`), and `POST /trucks/{id}/status` refuses `in_service` while any out-of-service defect is open. `POST /defects/{id}/resolve` `{note}` (`fleet.manage`, once per defect). `POST /trucks/{id}/maintenance` `{performed_on, work, odometer?, vendor?, cost_minor?, notes?, next_due_on?, next_due_odometer?}` and `POST /trucks/{id}/documents` `{kind: insurance|registration|other, reference, expires_on, label? (required for other)}` (`fleet.manage`; the newest document per kind is current). `GET /trucks/{id}/upkeep` (`fleet.view`) returns the truck's inspections, defects with resolutions, maintenance and documents. `GET /fleet/reminders?within_days=30` (0 to 365, `fleet.view`) lists current documents expiring in the window, each truck's latest next service date, driver licenses and open out-of-service defects, overdue first, using the company's own time zone for "today". All five tables are append-only (trigger + grants). The checklist is an operational starting point, not any legal inspection form.
- **Impound lot (Milestone 5):** `GET /impounds?state=in_custody|released|all` (`impound.view`) lists vehicles with their current spot, active hold count and a calendar day count (company time zone, for reference only; no storage charges). `GET /impounds/{id}` returns the record: the vehicle as recorded at intake, holds (active or lifted, with who and why), every event, the call's current parties and `can_manage` / `can_release`. `GET /jobs/{id}/impound` returns `{impound_id}` or `null`. `POST /jobs/{id}/impound` `{location, condition_notes?, keys_present?}` (`impound.manage`) takes the vehicle in: only a tow, transport or accident recovery at its destination or completed, with a VIN or plate on the job, once per job; the vehicle details are copied so later job corrections don't rewrite them. `POST /impounds/{id}/move` `{location, note?}`, `POST /impounds/{id}/holds` `{kind: law_enforcement|insurance|owner_dispute|unpaid|other, reason, requested_by?, reference?}` and `POST /impounds/{id}/notes` `{note}` need `impound.manage`. `POST /impounds/{id}/holds/{hold_id}/lift` `{reason}` and `POST /impounds/{id}/release` `{released_to_name, released_to_role: owner|agent|lienholder|insurer|other, id_checked: true, note?}` need `impound.release`. **Release fails closed:** `409` while any hold is active or once released, `422` unless `id_checked` is `true` (ID numbers are never stored). Release doesn't check the balance yet; staff can see it on the job's payments panel and place an `unpaid` hold. Every change locks the job row, is audited (`impound.*`) and writes to append-only tables.
- **Parties on a call (issue #67):** `GET /jobs/{id}/parties` (`impound.view`) lists the current owner, lienholder, insurer and other parties. `POST /jobs/{id}/parties` `{role, name, source, address_line1?, address_line2?, city?, state?, postal_code?, phone?, email?}` (`impound.manage`): `source` (where the details came from) is required; a mailing address needs street, city, two-letter state and ZIP together. `POST /parties/{id}/change` (same body plus `change_reason`) adds a row that replaces the old one, and `POST /parties/{id}/withdraw` `{reason}` removes a party; the history keeps both (append-only, one replacement per row). Milestone 6 letters may go only to current parties with a mailing address.
- **Notices and letters (Milestone 6 groundwork):** records only; nothing writes, mails, times or looks anything up. `GET /jobs/{id}/notices` (`notices.view`) returns each notice with its derived `status` (`prepared`, `mailed`, `delivered`, `returned`, `cancelled`), the recipient as copied when it was recorded, the mailing date and tracking number, every event and `can_manage`. `POST /jobs/{id}/notices` `{party_id, kind: notice|letter, method: certified_mail|first_class_mail|hand_delivered|other, subject, reference?, idempotency_key}` (`notices.manage`): the party must be a current party on that job (not replaced or removed) with a mailing address (`409` otherwise; another job's party is `404`). `POST /notices/{id}/events` `{kind: mailed|delivered|returned|cancelled|note, happened_on?, tracking_number?, note?, idempotency_key}` (`notices.manage`): mailed, delivered and returned need a date (not in the future; delivered and returned not before the mailing date); returned, cancelled and note need a note; a tracking number goes only with mailed. Mailed once; delivered or returned only after mailed; cancelled only before mailed; after an ending only notes (`409`). Unknown fields such as a deadline are refused (`422`). Every write locks the job row, is idempotent (same key and body replays; a different body is `409`), is audited (`notice.prepared`, `notice.mailed`, ...) and goes to the append-only `notice_records` and `notice_events` tables.
- **Recorded payments (Milestone 7):** records only; nothing charges a card or moves money. `GET /jobs/{id}/payments` (`payments.view`) returns the latest issued invoice's `total_minor`, `paid_minor`, `refunded_minor`, `balance_minor` (total − payments + refunds, voided entries excluded), `status` (`unpaid`, `partial`, `paid`, or `not_invoiced` with no issued invoice), every entry (with `voided` and the void reason) and `can_record` / `can_adjust`. `POST /jobs/{id}/payments` `{amount, method: cash|check|card_terminal|ach|motor_club|account|other, reference?, payer_name?, received_on?, note?, idempotency_key}` (`payments.record`): `amount` is dollars as text with at most two decimals (for example `"125.50"`), never more than the balance; `received_on` defaults to today in the company time zone and can't be in the future. `POST /jobs/{id}/refunds` (same body, `note` required, `payments.adjust`) can't exceed what was paid. `POST /payments/{entry_id}/void` `{reason, idempotency_key}` (`payments.adjust`) cancels an entry once; a void can't be voided, a payment can't be voided while it would leave refunds larger than payments, and voiding a refund can't overpay. Text that looks like a card number is refused (`422`). `GET /receivables?as_of=` (`receivables.view`) lists invoices with a balance, the customer, calendar days since issue and their aging bucket (`0_30`, `31_60`, `61_90`, `over_90`) with bucket totals; no late fees or interest. Every write locks the job row, is idempotent (same key and body replays; a different body is `409`), is audited (`payment.recorded`, `payment.refunded`, `payment.voided`) and goes to the append-only `invoice_payments` table.
- **Assignment:** `GET /jobs/{id}/trucks/{truck_id}/suitability`, `POST /jobs/{id}/assignment`, `.../assignment/unassign`, `.../assignment/truck`, `POST /assignments/{id}/activate`
- **Rates:** `GET/POST /rate-schedules`, `POST /rate-schedules/revisions`, `POST /rate-schedules/{version_id}/publish` (PIN approval)
- **Rate sheets (starting points):** `GET /rate-sheets` lists only sheets marked `"public": true` (neutral examples; a company's own sheet is never listed). `POST /rate-schedules/from-sheet` `{name, effective_from}` drafts one for this company through the normal schedule service (`pricing.schedule.edit_draft`); publish it separately with a PIN.
- **Team:** `GET /members`: the company's active, invited and suspended members with role keys and `driver_id` (`company.members.view`). Removed members are hidden. `GET /roles` lists the company's roles with descriptions (`company.members.view`).
- **Member roles and status:** `POST /members/{membership_id}/roles` `{role}` grants a role and `POST /members/{membership_id}/roles/remove` `{role}` removes one (`company.roles.assign`, never above the actor's own permissions, never the last owner, never your own membership; returns `{changed}`). `POST /members/{membership_id}/status` `{status: active|suspended, reason}` (`company.members.manage`): a reason is required; you can't change your own status, suspend someone whose access you don't fully hold, suspend the last owner, or suspend a driver who still has assigned or queued jobs. Suspension takes effect on the member's next request. Both are audited (`company.member_suspended` / `company.member_reactivated` with the reason).
- **Field evidence (Milestone 3):** `POST /jobs/{id}/attachments` `{kind: photo|signature, content_type: image/jpeg|png|webp, data_base64, caption?, signer_name? (required for signatures)}`: dispatch staff on any company job; drivers only on jobs assigned to them (otherwise 404). Content is checked by its magic bytes against the declared type (8 MiB maximum), then **decoded server-side with Pillow, bounded to 8000 px a side and 40 MP, and re-encoded without metadata** (photos as JPEG, signatures as PNG). EXIF/GPS never reaches storage, even from a client that bypasses the web app. The size and SHA-256 are those of the stored, re-encoded bytes. `GET /jobs/{id}/attachments` (metadata) and `GET /jobs/{id}/attachments/{aid}/content` (bytes, with `nosniff`, `no-store` and a sandbox CSP) for anyone who can read the job. Append-only (trigger + grants); every upload is audited with its SHA-256.
- **Live locations (Milestone 3):** `POST /me/location` `{latitude, longitude, accuracy_m?, recorded_at}`. Accepted only from a driver with an **active** assignment on an unfinished job (otherwise 422); the driver is resolved from the session. At most one stored point per 10 s (`{stored:false}` otherwise). Clock skew is limited to ±10 min. `GET /fleet/locations` (`fleet.view`) returns each driver's latest point from the last 30 minutes. Points are kept 30 days; `python -m app.locations purge` deletes older ones. **Launch gate:** don't collect locations in any long-running environment until that purge runs on a monitored schedule with a failure alert. Reports are serialized per driver (driver-row lock), so parallel requests can't bypass the 10 s interval. Collection is foreground-only (browser geolocation), not background tracking.
- **Invites (single-use links, owner decision 2026-12-08):** `GET /invites` (pending; `company.members.view`), `POST /invites` `{email, display_name, role, ttl_hours 1–168}` (`company.members.manage` + `company.roles.assign`, and only roles whose permissions the inviter holds) returns the token **once**; only its SHA-256 is stored. `POST /invites/{id}/revoke`.
- **Public, before the invitee has an account** (prefix `/api/v1/invites`): `POST /preview {token}` and `POST /accept {token, password, display_name?}`. Same pre-auth CSRF pair and trusted-Origin check as login, plus a per-client budget (30 per 10 minutes). Unknown, used, revoked and expired links all return the same `410 invite_unavailable`. A new account sets a 12+ character password; an existing account must give its current password (the shared re-auth budget). The web app carries the token in the URL fragment (`/#invite=…`), never in a path or query the server logs.
- **Pricing:** `POST /jobs/{id}/price-preview`, `POST /jobs/{id}/estimates`, `POST /jobs/{id}/quote`, `GET /jobs/{id}/pricing`
- **Measurements:** `GET /jobs/{id}/measurements`, `POST .../odometer`, `.../odometer/corrections`, `.../routing-estimate`, `.../deadhead`, `.../driver-reports`. When office staff relay a driver report (`method` phone/radio/in_person) without `reported_by_user_id`, it is credited to the job's assigned driver; a job with no driver is refused.
- **Invoice:** `POST /jobs/{id}/invoice` (a discount `{percent, reason, approval: {approver_user_id, pin}}` carries a PIN approval and needs `pricing.quote.adjust`). `GET /approvers` lists active members who can approve price changes, with `has_pin` (needs `invoice.issue` or the approve permission); it never returns PIN data.
- **Approval PINs:** `PUT /me/approval-pin` (requires the current password, plus an emailed code when mail is on: see §9), `POST /me/approval-pin/code`, `GET /me/approval-pin/requirements`, `POST /members/{membership_id}/approval-pin/revoke`

Writes that clients may retry accept an optional `idempotency_key` (8–80 of `A-Z a-z 0-9 . _ : -`): job intake (`POST /jobs`), status changes, assignments, invoice issue, and, since issue #52, **customer create (`POST /customers`), job notes (`POST /jobs/{id}/notes`) and sent estimates (`POST /jobs/{id}/estimates`)**. Keys are unique per company and bound to the requesting user and a canonical hash of the request:

- Same key, same user, same request → the original record (same `201` body), with no second customer, note, estimate or audit entry.
- Same key with a different payload, job or user → `409`.
- Concurrent retries with one key create at most one record.
- Different companies never share keys.

A replayed estimate is the one originally sent, not a re-priced one. Price previews store nothing and take no key. The web app sends a key for every one of these writes and keeps it until the request succeeds or is rejected, so a retry after a lost response reuses it.

## 5. Not solved here (launch blockers)

- Password recovery by email is implemented (§8) but stays off until a host sets `MAIL_PROVIDER=resend` (docs/EMAIL_RECOVERY_PLAN.md §6). Company-admin MFA is in §7. The first company and owner are created offline by `python -m app.bootstrap` (`backend/README.md`); there's still no self-service sign-up (deferred with billing).
- PIN recovery by email (Phase B of EMAIL_RECOVERY_PLAN.md) is not built yet. SMS is out of scope.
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
| Password reset links (§8) | 3 / hour per email, 20 / hour per IP; completing: 10 / 15 min per IP | email, IP | Over a request budget the answer is the same 202 and nothing is sent. |
| Two-factor codes (sign-in, setup, recovery codes, turning off) | 5 failures / 15 min per user | user | Reserved before checking. A lockout applies even to the right code. |

Requests with no valid session get 401 and touch no counter. `GET /auth/csrf` has no application limit: it reads no database, so a database-backed counter would cost more than it protects, and cheap unauthenticated floods belong to the edge.

The API budgets add one small committed write per request. They're constants in `app/api/deps.py`.

**Client address.** The app takes the client IP only from the connection's peer address (`request.client.host`). It never reads `X-Forwarded-For`, `Forwarded` or `X-Real-IP` itself, so a client can't forge headers to spread guesses across fake addresses (`test_spoofed_forwarded_headers_dont_change_the_client_address`). Behind a reverse proxy, the server must be told which proxy to trust, or every request appears to come from the proxy and shares one per-IP budget. With uvicorn, set `--forwarded-allow-ips` (or `FORWARDED_ALLOW_IPS`) to the proxy's address **only**. Never set it to `*`, which would let any client choose its own address. uvicorn trusts only `127.0.0.1` by default.

**Concurrency and cleanup.** Every limiter decides inside the transaction that holds the counter row's lock, so a parallel burst can't overshoot a limit (`test_parallel_burst_*`: 20 simultaneous calls, exactly 5 admitted). Stale rows are purged after one day on every login attempt. Every limiter window is shorter than that, so the purge never resets a live lockout (`test_every_limiter_window_is_shorter_than_the_shared_cleanup_horizon`).

## 7. Two-factor authentication (company admins)

ADR-0006 §9 requires MFA for company administrators. It uses an authenticator app (TOTP, RFC 6238: Google Authenticator, Microsoft Authenticator, 1Password and the like). No text messages or email are involved.

**Who must use it:** anyone whose role grants `company.members.manage` in the company a request is for. Today that means owners, plus any custom role given that permission. The check runs on the server for **every** company-API request for a company they administer, reads included. Dispatchers, drivers and billing staff aren't affected, but anyone may turn it on.

**Enrolling** (routes under `/api/v1/auth/mfa`, all needing the session's CSRF token):
1. `POST /totp/setup` `{current_password}` returns `secret` and `otpauth_uri`; show the URI as a QR code. The password check shares the per-user re-entry budget with PIN setup.
2. `POST /totp/confirm` `{code}` turns it on and returns **ten one-time recovery codes, shown only this once**. The current session counts as verified.

**Signing in when enrolled:**
1. `POST /auth/login` answers `"mfa_required": true` and sets a **pending** session cookie that lasts 5 minutes. Every other route refuses it with 401 `"Two-factor verification required."`.
2. `POST /auth/mfa/verify` takes `{code}` or `{recovery_code}`. On success the pending session is revoked and a **new** verified session is issued (new cookie, new CSRF token), so there's no session fixation.

**Managing:** `GET /auth/mfa` (status), `POST /recovery-codes` `{code}` (replaces all recovery codes), `POST /totp/disable` `{current_password, code}`. Turning it off ends admin access at once, until the admin enrolls again.

**Protections:**
- Each code works once, even within its own 30 seconds (the last-used step is tracked under a row lock).
- Clock drift of ±30 s is accepted.
- Every code check counts against 5 failures per 15 minutes per user.
- The secret is encrypted at rest (AES-GCM, key derived from `AUTH_MFA_KEY`, bound to the user id).
- Recovery codes are kept only as keyed hashes.
- Setup, enabling, each verification and failure, regeneration and disabling are audited.
- Sessions from before enrollment must sign in again to manage the company.

**Not covered yet:**
- An admin who loses both their phone **and** every recovery code is reset by an operator with `python -m app.support_mfa_reset`, after verifying identity out of band (`backend/README.md`, "Support: reset a user's two-factor"). That signs them out everywhere and requires a new enrollment. A self-service or platform-admin web flow would need platform-admin accounts first.
- There's no "remember this device": a verified session lasts as long as any session (30 min idle / 12 h maximum).

## 8. Password reset by email

Routes under `/api/v1/auth/password-reset`, with the same `GET /auth/csrf` + `X-Pre-Auth-CSRF` pair and trusted-Origin check as login. Design and review findings: [EMAIL_RECOVERY_PLAN.md](EMAIL_RECOVERY_PLAN.md) §2.

- `POST /request` `{email}` always answers **202** `{"detail": "If that address has an account, we've sent a link to reset the password."}`, whether the account exists, is inactive, or the budget is spent. The response path only checks the origin and token and charges the budgets; looking up the account, creating the token and sending run in a background task afterwards. The link is `APP_BASE_URL/reset-password#token=…` (the token after `#`, never in a query), valid for 30 minutes, single use, and a new request cancels older links. Only the token's SHA-256 is stored.
- `POST /complete` `{token, new_password}`: one conditional UPDATE consumes the token, so two parallel uses can't both succeed. The new password needs 12+ characters, at most 1,024 bytes, and can't be the email (`422`, and the link still works). An unknown, used, expired or cancelled link, or an inactive account, gets one `400`. On success the password is changed, **every session is signed out**, trusted devices stop working (they're bound to the password hash), the account's login throttle is cleared (the per-IP one stays), the email is marked verified, `auth.password_reset` is audited, and a "password changed" notice is queued in the outbox. Two-factor is still required at the next sign-in.
- **Mail settings:** `MAIL_PROVIDER` = `disabled` (default), `resend`, `console` (development) or `memory` (tests). In staging and production, `console` and `memory` are refused, and `resend` needs `RESEND_API_KEY`, `RESEND_FROM_EMAIL` and an https `APP_BASE_URL` that is one of `TRUSTED_ORIGINS`. With mail off, requests still answer 202 and no link is created.
- **Outbox:** security notices are written to `pending_notifications` in the same transaction as the change. A sender thread in the API process (started only when a real mailer is configured) delivers them with `FOR UPDATE SKIP LOCKED`, retrying after 1, 5, 15 and 60 minutes, then marks them `failed` and audits `mail.delivery_failed`. Notices older than two days are not sent.

## 9. Email verification, PIN codes and security notices

Design: [EMAIL_RECOVERY_PLAN.md](EMAIL_RECOVERY_PLAN.md) §3–§4 (Phase B).

- `GET /auth/me` now also returns `email_verified` (true or false).
- `POST /auth/email/verify-request` (signed in, `X-CSRF-Token`) emails the account's own address a link `APP_BASE_URL/verify-email#token=…`, valid 24 hours, single use; a new request cancels older links. **202** when sent, `{"detail": "Your email address is already verified."}` if it is, **409** when mail is off, **429** after 3 in an hour per account.
- `POST /auth/email/verify` `{token}` (pre-auth CSRF, like a password reset; no session needed) consumes the link and sets the email as verified (`auth.email_verified`). Bad, used or expired links get one **400**; 10 tries per 15 minutes per IP.
- `GET /companies/{id}/me/approval-pin/requirements` → `{"email_code_required": bool}`: true whenever this server sends mail.
- `POST /companies/{id}/me/approval-pin/code` (needs `pricing.price_change.approve` and a **verified** email; mail on) emails an 8-digit code: 10 minutes, 5 tries, bound to this user and membership, stored only as a keyed HMAC; a new code cancels the older one; 3 per hour per membership (`422` with the reason otherwise).
- `PUT /companies/{id}/me/approval-pin` `{pin, current_password, email_code}`: when mail is on, **both** the password and the code are required (`403` without either). A wrong, used or expired code is a `403`, and that try still counts. When mail is off, the password alone sets a PIN, as before; the audit row's `via` says which (`password` or `password_and_email_code`).
- **Security notices** (outbox, §8) now also go out when a PIN is set, changed or **revoked by an owner** (naming who), when two-factor is turned on or off, when recovery codes are regenerated, and when support resets two-factor (the operator CLI only queues the notice and never needs the mail key).

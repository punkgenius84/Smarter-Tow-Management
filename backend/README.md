# Backend API

Python 3.12+, FastAPI, SQLAlchemy 2, Alembic, and PostgreSQL.

## Local setup

From `backend/`:

    python -m venv .venv
    # Activate the virtual environment, then:
    python -m pip install -e ".[dev]"
    alembic upgrade head
    uvicorn app.main:app --reload

Set `DATABASE_URL` for a non-default database. The repository Compose file provides a local PostgreSQL instance; its fallback password is for local development only.

Authentication configuration:
- `TRUSTED_ORIGINS`: comma-separated exact origins, including scheme and port where applicable (required for login and state-changing authenticated requests).
- `MAIL_PROVIDER`: `disabled` (default), `resend`, `console` (development; set `MAIL_DEV_SHOW_LINKS=1` to see reset links in the log) or `memory` (tests). `resend` also needs `RESEND_API_KEY`, `RESEND_FROM_EMAIL` and `APP_BASE_URL` (the web app's address, used in emailed links). See `docs/API.md` §8.
- `COOKIE_SECURE=true`: production default; requires HTTPS. For local HTTP-only development, explicitly set false (the cookie name then changes and is not production-safe).
- `SESSION_IDLE_MINUTES=30` and `SESSION_ABSOLUTE_HOURS=12`: bounded sliding idle and absolute session lifetimes.
- `AUTH_RATE_LIMIT_KEY`: at least 32 random characters in production; HMAC key for privacy-preserving login throttle identifiers.
- `AUTH_CSRF_KEY`: a separate, independent 32+ character random secret in production; HMAC key for session-bound CSRF tokens.
- Do not put secrets in source control. Use deployment secret/configuration management.

The authentication foundation exposes:
- `POST /api/v1/auth/login` — verifies an existing user's Argon2id password hash, issues an opaque HttpOnly cookie, and returns a CSRF token.
- `GET /api/v1/auth/me` — returns the authenticated user's basic identity and current CSRF token. Not read-only: after a CSRF key rotation it updates the session's stored CSRF verifier.
- `POST /api/v1/auth/tenant` — validates active membership for the requested company; requires `X-CSRF-Token`.
- `POST /api/v1/auth/logout` — revokes the server-side session; requires `X-CSRF-Token`.

There is deliberately no public signup, password-reset, invitation, or initial administrator bootstrap endpoint. User credentials must be provisioned through a separately reviewed administrative process. Authentication does not imply authorization: operational endpoints must resolve a server-side `TenantContext` and enforce explicit permissions. Do not treat the tenant-selection response as a durable authorization grant.

**Production launch blockers:** MFA for company administrators and platform super-admins, password recovery, deployment-specific CSRF/CORS review, cleanup/retention for expired sessions and rate-limit counters, and a full authorization policy layer are not implemented by this foundation. Shared PostgreSQL failed-attempt throttling is included: successful logins do not consume the source-IP failure budget, and account-wide progressive delays apply across source IPs without a permanent account lockout. The rate-limit and CSRF HMAC keys are independent. Login attempts reserve account/IP budgets atomically before Argon2; successful credentials refund the reservations and clear only account-specific failure state. The account-wide delay is decided under the account row's lock and each admission is timestamped, so concurrent attempts from many IPs queue instead of passing together. A signed, user-bound, HttpOnly trusted-device cookie bypasses only the account-wide progressive delay; its 30-day lifetime is enforced server-side from a signed issue time, and changing the password revokes every trusted device. Account/IP and source-IP ceilings still apply. Bounded per-process Argon2 concurrency is also included, but production proxy/IP handling and operational thresholds still need review. The API uses the direct ASGI client address and intentionally does not trust arbitrary `X-Forwarded-For`; configure trusted proxy handling at the deployment boundary before relying on per-IP limits. Do not expose production tenant data until these controls and the security release gates in `docs/SECURITY.md` are satisfied.

## Checks

Tests require a PostgreSQL database migrated to head (they fail fast otherwise):

    export DATABASE_URL=postgresql+psycopg://USER:PASSWORD@localhost:5432/DBNAME
    ruff check .
    alembic upgrade head
    alembic check
    pytest

Each test runs in a transaction that is rolled back, so tests can share one database.

## Pricing engine core

`app/pricing/` is a pure calculation package (no database, network, or clock access) implementing the proposed design in `docs/PRICING_ENGINE.md` (ADR-0005): Decimal money with half-up per-line rounding, rule computation types, quantity rounding, timezone/DST-aware time windows, per-charge-code layer resolution, minimum/maximum charges, adjustments, and hashed snapshots with replay verification. Regulatory rate ceilings and tax are intentionally not implemented yet (pending owner decisions D4/D7). Its tests (`tests/pricing/`) need no database.


### Authentication throttling secrets

Production deployments must configure three independent random secrets, each at least 32 characters:

- `AUTH_RATE_LIMIT_KEY` — HMAC key for privacy-preserving login throttle identifiers.
- `AUTH_CSRF_KEY` — HMAC key for deriving session-bound CSRF tokens and signing trusted-device cookies.
- `AUTH_MFA_KEY` — encrypts authenticator-app (TOTP) secrets and keys recovery-code hashes. **Rotating it invalidates every enrolled authenticator** (admins must enroll again), so set it once and keep it in the secrets manager.

Keep the values separate; the app refuses to start in production if they're missing, short, or equal. Rotating the rate-limit key must not invalidate active CSRF tokens; rotating the CSRF key invalidates previously cached CSRF tokens; active clients can obtain a token derived from the new key through `GET /api/v1/auth/me`, which refreshes the stored verifier without revoking the session.
### Rate limits

`app/rate_limits.py` is the shared PostgreSQL limiter (the `auth_rate_limits` table, HMAC-keyed with `AUTH_RATE_LIMIT_KEY`, updates committed on their own connection). It covers the price-approval PIN, password re-entry when setting a PIN, and per-user read/write budgets on the company API. Login keeps its own throttle in `app/auth.py`. The full table of limits is in [docs/API.md §6](../docs/API.md).

## First owner (bootstrap, run once)

A new installation has no accounts, and there is deliberately **no public sign-up and no HTTP endpoint** that creates one. The first company and its owner are created by an operator, once, with a command-line tool:

    # after: python -m app.db_roles bootstrap → alembic upgrade head → python -m app.db_roles grant
    DATABASE_URL=postgresql+psycopg://stm_app:...@db-host:5432/smarter_tow \
      python -m app.bootstrap \
        --company-name "Acme Towing" --company-slug acme-towing \
        --timezone America/New_York \
        --owner-email owner@example.com --owner-name "Pat Owner"

**What it does,** in one transaction under a PostgreSQL advisory lock:
- syncs the permission catalog;
- creates the company and copies every role template into it (`provision_company_roles`);
- creates the owner user, with the email normalized and the password hashed with Argon2;
- creates the active owner membership with the `owner` role;
- writes an audit event (`platform.first_owner_bootstrapped`, recording the operator's OS user name).

It creates **no platform admin**.

**Safety:**
- **Runs once.** It refuses (exit code 2) if the database already has any company, user or platform-admin assignment, and it never modifies existing data. Any failure rolls back completely.
- **The password is never a command-line argument.** It's prompted for twice with no echo. For scripted setups, `--password-stdin --yes` reads one line from standard input, for example from a secrets manager pipe; never `echo` it on a shared shell. It's at least 12 characters and never printed.
- **Confirmation:** it prints the target `host/database` and asks you to type the company slug, unless you pass `--yes`, which is required when there's no terminal.
- **Two-factor on first login.** The owner role grants `company.members.manage`, so the owner must set up an authenticator app before using any company route (`docs/API.md` §7).

**Run it only during controlled setup, only against the intended database:**
- Use the runtime role (`stm_app`), from a trusted machine with direct database access.
- **Take a database backup first.** There's no undo command. If you entered something wrong, restore that backup, or drop and recreate the still-empty database, and run it again.
- Exit codes: `0` created, `1` invalid input or no confirmation, `2` refused because the database isn't empty.

## Support: reset a user's two-factor

For an admin who has lost **both** their phone and every recovery code. This is a **privileged, offline operation** run by an operator with direct database access. There's no HTTP endpoint, and it creates no platform-admin account. **Back up the database first**, and run it only against the intended database.

**First, verify the person's identity out of band.** For example, a call-back to a number already on file, confirmed by a second owner of the company. Anyone who can talk an operator into a reset gets past two-factor, so this check is the real control.

    DATABASE_URL=postgresql+psycopg://stm_app:...@db-host:5432/smarter_tow \
      python -m app.support_mfa_reset --email owner@example.com \
        --reason "Lost phone and recovery codes; identity confirmed by co-owner call-back" \
        --ticket SUP-1234

In one transaction it:
- removes the authenticator and all recovery codes;
- revokes **every** session of that user;
- writes an audit event `support.mfa_reset` with the reason, the ticket and the **operating-system-verified** operator account (the process's effective user, not the caller-controlled `USER` / `SUDO_USER`; any such names are recorded separately as unverified claims).

The password is unchanged. The user signs in and must set up a new authenticator; admin access is blocked until they do.

**Concurrency:** it locks the user's enrollment row first, the same lock every sign-in code check takes. A verification already in progress finishes first, and the reset then revokes the session it just created. A verification that starts during a reset waits, then finds no authenticator. Both orders are tested.

**Guards:**
- **It shows who you're about to reset before confirming:** display name, email, user id, account state, two-factor state, companies and memberships, and live sessions. Check it against the person you verified.
- It refuses (exit 2) an unknown email, or a user without two-factor.
- It requires a 10-500 character reason saying how identity was verified (exit 1 otherwise).
- It asks you to retype the email, or `--yes` when there's no terminal.
- It never accepts secrets as arguments, and unrecognized arguments aren't echoed. It never changes the password, PIN, account status, memberships or roles.
- Exit codes: `0` reset, `1` invalid input or no confirmation, `2` nothing to reset (or a usage error).

## Authorization service

`app/authz.py` enforces permissions on top of the tenant schema (no HTTP routes yet; FastAPI wiring follows browser authentication):

- `effective_permissions(db, tenant)` / `require_permission(db, tenant, key)`: company-scoped keys from the member's roles, re-checking that the membership, user, and company are still active. Unknown or platform-scoped keys raise `UnknownPermission`, so typos fail loudly.
- `require_platform_admin(db, user_id)`: platform authority comes only from `platform_admin_assignments`, never from company roles.
- `sync_permission_catalog(db)` and `provision_company_roles(db, company_id=..., actor_user_id=...)`: load `app/permission_catalog.py` and copy role templates into a company (idempotent, audited). The catalog's role templates are **starter defaults** for the project owner to adjust.
- `assign_role` / `remove_role`: same company only; require `company.roles.assign`; **no privilege escalation** (an actor can only grant roles whose permissions they already hold); the last active owner can't be removed; audited.

Functions flush but don't commit, so the caller's transaction commits the change and its audit event together.

## Database roles (ADR-0007 Phase 1)

The app must **not** connect as a superuser or as the schema owner; otherwise PostgreSQL row-level security (planned in ADR-0007) is silently bypassed and the app role could tamper with the audit trail. Two roles:

| Role (default name) | Used by | Privileges |
|---|---|---|
| `stm_migrator` | Alembic only (`MIGRATION_DATABASE_URL`) | Owns the schema and tables |
| `stm_app` | The running API and the test suite (`DATABASE_URL`) | DML only; `SELECT`/`INSERT` only on `audit_events`; no DDL; `NOBYPASSRLS` |

    # once per environment, as a PostgreSQL admin; passwords come from env/secrets, never git
    STM_DB_ADMIN_URL=... STM_MIGRATOR_PASSWORD=... STM_APP_PASSWORD=... python -m app.db_roles bootstrap
    # after every migration, as the migrator
    MIGRATION_DATABASE_URL=... alembic upgrade head
    MIGRATION_DATABASE_URL=... python -m app.db_roles grant
    # verify the runtime connection (the API also runs this at startup when APP_ENV=production)
    DATABASE_URL=... python -m app.db_roles check

CI runs exactly this flow and the whole test suite as `stm_app` (`STM_EXPECT_APP_ROLE=1` enables the role guard tests in `tests/test_db_roles.py`). A single-role local database still works for development (`alembic` falls back to `DATABASE_URL`); the guard tests are then skipped. Role names can be overridden with `STM_MIGRATOR_ROLE` / `STM_APP_ROLE`.

## Fleet (dispatch step 1)

`app/fleet.py` with models in `app/fleet_models.py` (migration `0005_dispatch_fleet`): trucks (unit number unique per company, class, body type, winch/dollies/go-jacks/low-clearance capabilities, max tow weight, status) and driver profiles (one per company membership; Florida license class A/B/C/E; which truck classes they can operate; on/off duty). Every function takes a `TenantContext`, requires `fleet.view` / `fleet.manage` (drivers may change only their **own** duty status), returns "not found in this company" for other tenants' rows, and writes audit events. Composite foreign keys make PostgreSQL reject a driver profile pointing at another company's member. New permissions: `fleet.view`, `fleet.manage`, `jobs.view_all` (dispatcher template gains `fleet.view` + `jobs.view_all`).

## Jobs (dispatch step 2)

`app/jobs.py`, with models in `app/job_models.py` (migration `0006_dispatch_jobs`), covers customers and contacts, jobs, the vehicle on each job, and the append-only job history (`job_events`). Same rules as fleet: every function takes a `TenantContext`, checks a permission, pins queries to the company, and answers "not found in this company" for other tenants' rows. Composite foreign keys make PostgreSQL reject a job that points at another company's customer, or a vehicle or event attached to another company's job.

- **Customers and contacts:**
  - Customer types: individual, commercial, agency, motor club.
  - Phones are stored as E.164. Bare 10-digit numbers are read as US/Canada.
  - Emails are stored lower-cased.
  - An SMS-consent flag is recorded, but nothing sends SMS yet (Milestone 6).
  - Audit events keep IDs and counts, not contact details.
- **Jobs:**
  - Numbered per company (1, 2, 3, …) under a counter row lock.
  - Fields: source, service type, tow authority (required for tow, transport and accident recovery), urgency, customer and billing customer, pickup and destination with optional coordinates, and requested time.
  - Jobs are created `new`. Status changes come in step 3 and assignments in step 4. The `held_from_status` and `version` columns and their CHECKs are already in place.
- **Vehicle:** one per job.
  - The VIN is validated for shape and for the North American check digit. A VIN that fails the check digit can be accepted on purpose; it's then flagged `vin_check_digit_overridden`, since some non-North American VINs have none.
  - Also recorded: year, make, model, color, plate and state, drivable, keys, and condition notes.
  - No clearance or vehicle-intelligence data yet (Milestone 4).
- **History:** `job_events` records every change in the same transaction.
  - Corrections record old and new values plus a reason. A reason is required once a job is past `new`/`quoted`.
  - Closed jobs can't be edited.
  - Notes append without changing the job.
  - Append-only is enforced twice: by a trigger that also blocks admins, and by `db_roles` granting the app role SELECT/INSERT only.
- **Concurrency:**
  - Edits take `expected_version` and raise `JobConflict` when it's stale.
  - `create_job(idempotency_key=...)` stores the actor and a canonical request hash. A matching retry, even a concurrent one, returns the original job. A different request with the same key raises `IdempotencyConflict`.
  - A rejected request doesn't use up its key.
- **New permissions:** `jobs.edit`, `customers.view`, `customers.manage`.
  - The dispatcher template gains all three; billing gains `customers.view`.
  - Existing companies' roles are copied from templates when the company is provisioned, so they need re-provisioning to pick these up.

## Job lifecycle (dispatch step 3)

`app/job_lifecycle.py` is the job status state machine from `docs/DISPATCH.md` §3, written as pure functions. `change_job_status` in `app/jobs.py` applies it. No migration was needed: the `status`, `held_from_status` and `version` columns and their CHECKs came in `0006`.

- **Profiles:**
  - Tow, transport and accident recovery go `on_scene → loaded → en_route_to_dest → at_dest → completed`.
  - Roadside services go `on_scene → completed`.
  - Before that, every job goes `new → quoted → dispatched → accepted → en_route → on_scene`.
- **Leaving the normal path:**
  - Any open job can be put **on hold**. It records exactly what it paused and can only resume there; hold-on-hold is rejected.
  - Any open job can be **cancelled**, with a reason.
  - **Unable to service** (with a reason) is possible on scene, loaded, or en route to the destination.
  - A dispatched or accepted job can be **returned to the queue** (with a reason).
  - Completed, cancelled and unable-to-service jobs are final.
- **Who can do what:**
  - Office steps (quote, dispatch, return to queue, hold, resume, cancel) need `jobs.dispatch`.
  - Field steps need `jobs.update_status` *and* being the assigned driver. A dispatcher can do a field step on the driver's behalf only with a reason; the event records `on_behalf_of_driver`. **Accepting a job is the exception:** only the assigned driver can accept, never a dispatcher on their behalf (DD1).
- **Guards fail closed:** dispatching needs an assignment that's ready, quoting needs a priced estimate, dispatching from `new` without a quote needs the billing customer account to be configured for it (owner decision DD2: off by default for every customer type, set per account, never by type), and field steps need the assignee. These are `TransitionFacts` that steps 4 and 5 will supply. Until then they're False, so in practice **only hold, resume and cancel work today**. Field steps are reachable only by a dispatcher on a driver's behalf, on a job already in a field state.
- **Every change:**
  - requires `expected_version` (stale → `JobConflict`);
  - locks the job row;
  - bumps the version;
  - writes exactly one `status_changed` event (from/to, transition, reason, on-behalf flag, and the device's `reported_at` stored as-is).
- **Idempotency:** an optional key carries a request hash, the same as job creation. Retries return the job without applying the change twice, including concurrent retries that queued on the row lock. A different change with the same key raises `IdempotencyConflict`. Rejected changes don't use up the key.
- **Acceptance:** drivers always accept jobs explicitly; there's no auto-accept (owner decision DD1).
- **Rejections** raise `StatusChangeRejected`, with a stable `code` such as `quote_required`, `assignment_required`, `not_assignee`, `reason_required`, `resume_mismatch`, `job_closed` or `invalid_transition`.
- **Service-type corrections:** changing a job's service type is refused if its current (or held) status isn't part of the new type's profile. For example, a loaded tow can't become a lockout.

## Assignments (dispatch step 4)

`app/assignments.py` handles driver and truck assignments, and `app/suitability.py` is the pure truck-suitability check. Migration `0007_dispatch_assignments` adds them.

- **States:** `queued` → `active` → `ended`, with an end reason: completed, cancelled, unable to service, declined, returned or unassigned.
  - PostgreSQL allows one **active** assignment per job, per **truck** and per **driver**, and one live assignment per job (partial unique indexes). Composite foreign keys keep everything within one company.
  - A driver has at most one active job plus a queue (DD3). Queued jobs record a planned truck **without reserving it**.
- **Activation:** a new assignment is made active straight away, or later by hand, or automatically when the driver's active job ends. It needs all of:
  - the driver's membership active and the driver on duty;
  - the driver set up to operate the truck's class (`can_operate_light/medium/heavy` on the driver profile). This can't be overridden;
  - the truck in service, with no other active job;
  - a **suitable** truck, or an override with a reason.
  If the driver's next queued job can't be activated, it **stays queued** and a `promotion_blocked` event records why. Nothing auto-picks a different truck.
- **Suitability:** compares the truck's class, body type, winch, low-clearance capability and max tow weight with the vehicle facts the dispatcher recorded on the job (`vehicle_class`, `weight_lbs`, `low_clearance`). The result is `suitable`, `unsuitable(reasons)` or `unknown(missing)`. Missing facts are never guessed. Roadside jobs need no vehicle facts; a winch-out needs a winch.
- **Lifecycle wiring:**
  - The step 3 guards now get real facts: dispatch needs a ready active assignment, and field steps need the assignee.
  - Completing, cancelling, unable-to-service, returning to the queue, or a **driver decline** (dispatched → new/quoted, with a reason) ends the assignment and promotes the driver's next job, all in the same transaction.
  - Hold keeps the assignment.
- **Other operations:** unassign (before dispatch), change the truck on an active assignment (with a reason, e.g. a breakdown), reorder a driver's queue, preview a truck's suitability, the driver queue view, and `my_jobs`.
- **Driver access:** with `jobs.view`, drivers can read only jobs assigned to them (active or queued), including history and vehicle. Everything else is "not found".
- **Off duty:** a driver can't go off duty while holding an active job.
- **Concurrency:** rows are locked in a fixed order, **job → driver → truck**, so concurrent dispatchers serialize; the loser gets `JobConflict` or `AssignmentRejected`, not a deadlock. `assign_job` takes an optional idempotency key. Every change writes one `assignment_changed` event.
- **Still closed until step 5:** quoting needs a priced estimate, and dispatching from `new` needs the per-account setting (DD2). In practice a job reaches `dispatched` only from `quoted`, and `quoted` needs pricing.

## Job pricing (dispatch step 5a)

`app/job_pricing.py`, with models in `app/pricing_models.py` (migration `0008_dispatch_pricing`), handles rate schedules, estimates and accepted quotes. It uses the pure engine in `app/pricing`.

- **Schedules:**
  - Drafted (`pricing.schedule.edit_draft`) for an **explicit list of service types**, validated against the engine, then published (`pricing.schedule.publish`).
  - Published versions are immutable (trigger); a draft can only be published, never edited. New prices mean a new version.
  - The schedule used is the latest published version in effect that **names the job's service type**. There's no fallback, so a lockout is never priced from a tow schedule.
- **Estimates:**
  - `price_job` previews a price without storing anything.
  - `send_estimate` stores an append-only, hashed `estimate_sent` snapshot: rules copied in full, with `ceiling_evaluation: not_evaluated` (D4) and `taxes: []` (D7).
  - Loaded miles are a Decimal (never a float) with a recorded source (`dispatcher_entered` / `routing_estimate`), billed exactly (D8).
- **Accepted quote:** `accept_quote`
  - copies the accepted estimate into a `quote_accepted` snapshot;
  - makes it the job's current quote (a re-quote before dispatch supersedes the old one, which stays in history);
  - moves a `new` job to `quoted` in the same transaction.
- **Fails closed** with `PricingUnavailable`: no applicable published schedule, a missing measurement, a malformed schedule, or a result with no charge or a $0 total. A $0 quote is never issued.
- **Quotes must stay current.** Every snapshot records its `pricing_basis`: service type, tow authority, vehicle class, requested service time (rate windows) and company timezone. A quote counts only while that basis still matches the job, and dispatching from `quoted` requires a current, matching quote. **Service time:** an estimate is priced at the job's `requested_for`, or for an ASAP job (no requested time) at the moment it's sent. An ASAP quote stays current only while re-pricing its own stored rules at the current time gives the same lines and totals; crossing into another rate window means a new estimate. `priced_at` is for `price_job` previews only; `send_estimate` refuses it.
- **Lineage is enforced by the database.** A quote's source estimate, and every price link, must belong to the same job (composite `(id, company_id, job_id)` FKs). An accepted quote must copy a sent estimate, and a link's role must match its snapshot type (triggers).
- **Roadside services have no rates** in the system, by owner direction. They can't be quoted, and so can't be dispatched, until a company publishes a schedule that names them.
- **Append-only:** `pricing_snapshots` is protected by a trigger and by `db_roles` (the app role gets SELECT/INSERT only).
- `tests/pricing_fixtures.py` holds a **fictitious** $125 + $7.00/mi test schedule. It isn't anyone's price, and nothing seeds it. Real company rates are rate sheets (step 5c, below).

## Company pricing configuration (dispatch step 5c)

- **Rate sheets** (`app/rate_sheets/`): one company's agreed rates in the engine's rule format, e.g. `big_jays.json` (owner-confirmed 2026-11-29; see `docs/PRICING_ENGINE.md` §6). A sheet is **never** a platform default. `python -m app.rate_sheets apply big_jays --company <slug> --as <email> --effective-from <ISO time> [--publish]` drafts it for exactly that company, through the normal schedule service (permission checked and audited).
- **Per-item changes, no code:** `revise_schedule_item(schedule_key, rule_id, amount= | rate= | included_qty=, effective_from, reason)` drafts the next version from the latest published one with only that item changed (audited with before/after values and the reason). It takes effect when published. Accepted quotes and invoices keep their own version.
- **Distinct measurements** on quotes (`measurements={"deadhead_miles": {"value", "source"}, ...}`): `loaded_miles`, `deadhead_miles`, `service_distance_miles` (dispatcher-entered or routing estimate), `winch_feet` and `skates_dollies` (0/1, dispatcher-entered). Exact decimals, no floats; none substitutes for another.
- **Optional add-ons:** a rule can apply only when a measurement is recorded and positive (engine 0.2.0, `AppliesWhen.measurements`). Winching and skates/dollies use it; required quantities (loaded, deadhead, distance from the shop) still fail closed when missing.
- **Roadside invoices:** issued without a miles source; billed on the quoted distance from the shop.
- **Percentage discount on an invoice:** `issue_invoice(..., discount_percent=, discount_reason=)` needs `pricing.quote.adjust`. It is recorded as its own adjustment line, with the subtotal, percentage, amount (half-up, once), total, actor and reason; it's audited and checked by `verify_invoice`. Must be more than 0% and less than 100%, at most 2 decimals. Needs a manager/owner PIN approval (see below); no amount threshold (D6 open).
- **Tax:** Marion County 7.5% is recorded on the rate sheet, but none of Big Jay's current charges are taxable under Florida rules (separately stated towing, labor-only roadside), so invoices carry `taxes: []`. The rate sheet's `tax` block holds the determination for each charge; jump starts still need the accountant's confirmation.
- **Actual add-ons on the final bill** (migration `0012_onscene_measurements`):
  - dispatch records deadhead (`record_deadhead_miles`, with its source);
  - the job's driver reports winch feet and skates/dollies (`record_driver_report`), in the app or relayed by dispatch, with `reported_by` and `report_method` kept apart from the recorder;
  - `issue_invoice` requires every add-on the quote's rates use (explicit 0 included) and bills the recorded values, never the quoted ones. `verify_invoice` checks them against the rows.

## Price-change approval (manager PIN)

`app/price_approval.py` (migration `0011_price_approval_pins`; design in `docs/SECURITY.md` §5.1). `publish_schedule(..., approval=PinApproval(approver_user_id, pin))` and `issue_invoice(..., discount_approval=...)` verify a manager's or owner's personal PIN in the same call: one approval, one change.
- Members with `pricing.price_change.approve` set their own 6-digit PIN with their account password (`set_approval_pin`). Owners/admins can revoke one (`revoke_approval_pin`).
- Throttled (5 failures / 15 minutes) and audited with requester, approver, before/after values and the reason.
- Emailed recovery codes and change notifications wait for an email/SMS provider (launch blocker).

## Job invoicing (dispatch step 5b)

`app/job_invoicing.py` (migration `0009_dispatch_invoices`) records final measurements and issues the invoice for a completed tow.

- **Measurements** (`job_measurements`, append-only; one per job and kind; exact decimals, at most 3 places, never rounded):
  - **Odometer:** `record_odometer_reading(stage="loaded" | "at_dest")`, recorded by the job's active driver while the job is at or past that stage. Dispatch staff (`jobs.dispatch`) can record it on the driver's behalf, or after completion as a late entry, **with a reason**.
  - **Routing estimate:** `record_routing_estimate`, loaded miles from a **named** routing source, recorded by dispatch or billing staff.
  - The two sources are stored separately and **never substituted for each other**. A second, different reading for the same stage is refused; it has to be a correction.
  - **Corrections** (owner decision 2, migration `0010_measurement_corrections`): `correct_odometer_reading(stage, corrects_id, reading, reason)` needs `jobs.measurements.correct` (the owner role has it; a company can grant it to a supervisor role). It **never overwrites**: it adds an append-only row that supersedes the current reading, with the value, reason, user and time, and writes a `measurement_corrected` job event plus an audit event. `corrects_id` must be the stage's current reading, so a stale correction is a conflict. The database keeps it to one chain per stage: same job and kind, superseded at most once, odometer only. Not allowed once the job is invoiced. The invoice uses the latest reading and lists the earlier values in `history`, which `verify_invoice` checks.
- **Issuing:** `issue_invoice(miles_source="odometer" | "routing_estimate")` needs `pricing.invoice.issue` and a `completed` job. It:
  - re-prices the current accepted quote with the **quote's own stored context, rules and schedule versions** (never whatever schedule is published today), replacing only the loaded-miles measurement with the named source;
  - stores one append-only `invoice_issued` snapshot per job, with the measurement provenance and quote-vs-final deltas per line and in total;
  - writes the snapshot, the `invoice` link, an `invoice_issued` event and the job version bump in one transaction;
  - is idempotent with a key and race-safe (job row lock, `expected_version`, and a one-invoice-per-job unique index).
- **Fails closed:** the job isn't completed; there's no current accepted quote, or its pricing basis no longer matches the job; the quote doesn't replay exactly; the named source's readings are missing or inconsistent (e.g. the odometer ran backwards); or the result is $0.
- **Lineage in the database:** an invoice must come from an accepted quote of the same job on the same schedule version (composite FK plus trigger); its link role must be `invoice`.
- `verify_invoice` checks an invoice end to end: hash and exact replay, its quote's replay, unchanged rules and context apart from loaded miles, provenance against the recorded rows, and recomputed deltas.
- **Not included:** tax (`taxes: []`), ceilings (`not_evaluated`), adjustments, wait time, after-hours re-pricing, storage, payments, credit notes, routes/UI.

# Dispatch MVP — Design

**Status:** Proposed (for review by the project owner and ChatGPT). Not implemented. See [ADR-0008](DECISIONS/ADR-0008-dispatch-job-lifecycle.md).
**Author:** Claude (2026-11-25) · **Milestone:** 2 (`docs/ROADMAP.md`)
**Builds on:** tenant schema + `TenantContext` (ADR-0004), authorization service (`app/authz.py`, PR #6), pricing engine + snapshots (`app/pricing/`, `docs/PRICING_ENGINE.md`), browser sessions (ADR-0006).
**Skill applied:** `towing-domain`, `tenant-safety`.

**Milestone 2 exit criteria (ROADMAP):** a company can create a customer and call, estimate a price, assign a suitable driver/truck, progress the job, complete it, and retain a reproducible financial record.

---

## 1. Actors and permissions

| Actor | Can | Permission keys (catalog in `app/permission_catalog.py`) |
|---|---|---|
| Dispatcher | Take calls, edit job details before dispatch, quote, assign/reassign, hold/cancel, update status on behalf of a driver (with reason) | `jobs.create`, `jobs.view`, `jobs.dispatch`, `jobs.update_status`, `pricing.quote.create` |
| Driver | See **only jobs assigned to them**; accept/decline (if enabled); advance their job's status; add notes/photos (Milestone 3) | `jobs.view` (scoped to own assignments), `jobs.update_status` (own assignment only) |
| Owner/Manager | Everything above plus configuration (service types, lifecycle options, trucks, drivers) | `company.settings.manage` + the above |
| Billing | Read jobs; invoice completed jobs (pricing flow) | `jobs.view`, `pricing.invoice.issue` |

**Object-level rule:** a driver's `jobs.view` / `jobs.update_status` applies only to jobs where they are the **current assignee**. This is enforced in the job service, not only the UI. A new permission `jobs.view_all` separates dispatcher-wide visibility from driver-scoped visibility (catalog addition; owner to confirm role templates).

## 2. Core records (all tenant-owned: `company_id NOT NULL` + composite FKs)

| Record | Purpose | Key fields / notes |
|---|---|---|
| `customers` | Person or business that requested/pays | name, type (individual/commercial/agency/motor_club), billing account link (D2 pricing), optional `idempotency_key` + `request_hash` (unique per company; #52) |
| `customer_contacts` | Phone/email per customer | normalized phone (E.164), consent flags for SMS (Milestone 6) |
| `trucks` | Company fleet | unit number (unique per company), class (light/medium/heavy), type (rollback/wheel-lift/integrated/heavy wrecker), capabilities (`winch`, `dollies`, `go_jacks`, `low_clearance_ok`), max tow weight, status (in_service/out_of_service) |
| `drivers` | Driver profile **for a company membership** | `(membership_id, company_id)` composite FK; license class, endorsements, availability (`on_duty`/`off_duty`), can-operate truck classes |
| `jobs` | One service request through completion | number (per-company sequence), source (phone/walk_in/police/motor_club/commercial/web), service_type, tow_authority (consent/private_property_nonconsent/law_enforcement/rotation), pickup + destination (address, lat/lng, notes), requested time, urgency, **status**, `version` (optimistic lock), customer, billing party |
| `job_vehicles` | The vehicle on the job, **as recorded on this job** | VIN (optional; validated check digit), year/make/model/color/plate/state, drivable/keys, condition notes, and later the vehicle-intelligence reference with **source + confidence** (Milestone 4; never invent clearance) |
| `job_assignments` | Driver + truck assigned to a job | `driver_id`, `truck_id` (nullable while queued), `state` (`queued`/`active`/`ended`), `queue_position`, assigned_by, assigned_at, activated_at, ended_at, end_reason (reassigned/declined/cancelled/completed). Partial unique indexes `WHERE state = 'active'` on **`job_id`**, **`truck_id`** and **`driver_id`**, plus `WHERE state <> 'ended'` on `job_id` (one live assignment per job). See §4.1 |
| `job_events` | **Append-only** history: status changes, assignments, edits, notes | `type`, `from_status`, `to_status`, actor, `occurred_at` (server), `reported_at` (device-supplied, optional), `idempotency_key`, payload JSONB; UPDATE/DELETE blocked by trigger (same pattern as `audit_events`) |
| `job_price_links` | Job ↔ pricing snapshots | estimate/quote/invoice snapshot IDs (`pricing_snapshots`, `docs/PRICING_ENGINE.md` §10) |

**Corrections never overwrite history:** editing a dispatched job's pickup address updates `jobs` *and* writes a `job_events` row with old/new values and the actor (towing-domain rule: preserve original facts and a full event trail).

## 3. Job status state machine

Statuses follow `PROJECT_CONTEXT.md` §5.1. **Not every service type goes through every step.**

```
NEW ──quote──► QUOTED ──dispatch──► DISPATCHED ──accept──► ACCEPTED ──► EN_ROUTE ──► ON_SCENE
                                         │                                              │
                                (drivers always accept              ┌─────── tow ───────┴─────── roadside ───────┐
                                 explicitly; DD1)                   ▼                                            ▼
                                                                LOADED ──► EN_ROUTE_TO_DEST ──► AT_DEST ──► COMPLETED ◄── (service done)

Any non-terminal ──► ON_HOLD ──► (back to the prior status)
Any non-terminal ──► CANCELLED (terminal, reason required)
ON_SCENE / LOADED / EN_ROUTE_TO_DEST ──► UNABLE_TO_SERVICE (terminal, reason required; may become a new job)
DISPATCHED / ACCEPTED ──decline/reassign──► back to QUOTED or NEW (assignment ended, event recorded)
```

**Service-type profiles** (configurable per company; defaults):

| Profile | Path after `ON_SCENE` |
|---|---|
| `tow`, `transport`, `accident_recovery` | `LOADED → EN_ROUTE_TO_DEST → AT_DEST → COMPLETED` |
| `jump_start`, `lockout`, `tire_change`, `fuel_delivery`, `winch_out` | `→ COMPLETED` |

**Transition rules (enforced server-side, one pure function plus the service):**
- `NEW → QUOTED` requires a priced estimate (pricing snapshot).
- `NEW → DISPATCHED` (skipping the quote) is allowed only when the job's **billing customer account** is explicitly configured to allow dispatch without a quote (DD2). It's off by default for every customer type, and never implied by a type such as motor club or police.
- `→ DISPATCHED` requires an active assignment with a driver **on duty** and a truck **in service**. The truck must be suitable (§4) or carry a dispatcher override with a reason.
- Driver-initiated transitions require the actor to be the current assignee. A dispatcher acting on a driver's behalf must supply a reason, recorded in the event.
- `COMPLETED`, `CANCELLED`, `UNABLE_TO_SERVICE` are terminal. Corrections after a terminal state are events plus a supervisor permission, never status rewinds.
- Every transition writes exactly one `job_events` row in the same transaction.
- **ON_HOLD stores the status it paused.** `jobs.held_from_status` is set on `→ ON_HOLD` (and its event records `from_status`), and cleared on resume. Resume returns exactly to `held_from_status`. `ON_HOLD → ON_HOLD` is rejected, so repeated holds can't nest or lose the original status. A CHECK keeps `held_from_status` non-null if and only if `status = 'ON_HOLD'`, and never terminal or `ON_HOLD`. Cancelling from hold is allowed and clears it.

## 4. Assignment and suitability

- **Conflicts:** a truck with another **active** job can't be activated on a second one; the database enforces this (§4.1). A driver may hold one active job plus queued ones (owner decision **DD3**); the board shows the queue and any planned-truck conflicts before activation.
- **Driver qualification:** the driver profile's `can_operate_light` / `can_operate_medium` / `can_operate_heavy` flags are authoritative for dispatch. Activating a driver on a truck class they aren't set up for is refused on every path (assign, manual activation, queue promotion, truck change), and **the suitability override doesn't apply**. A queued assignment may name such a truck and simply waits.
- **Suitability check (MVP):** the truck's class and type cover the job's vehicle class; required capabilities match (e.g. `low_clearance_ok` for a flagged low vehicle); the vehicle weight, if known, is ≤ truck capacity. The result is `suitable` / `unsuitable(reasons)` / `unknown(missing data)`. An unknown or unsuitable truck needs a dispatcher override with a reason, recorded in the event. *"A truck being available does not mean it is suitable."*
- Vehicle dimensions and clearance come from Milestone 4 vehicle intelligence (the Tow-App data, after licensing/provenance review), shown **with source and confidence**. Until then the dispatcher records known facts manually and nothing is guessed.

### 4.1 Active vs queued assignments (DD3)

- **States:** `queued` → `active` → `ended`. Only `active` assignments count as "the driver/truck is on this job". A driver may have one `active` plus any number of `queued` (DD3); a truck has at most one `active` and is **not reserved** by queued jobs. A queued assignment may name a planned truck, but it is checked and locked only at activation.
- **Database guarantees:** one `active` per job, per truck and per driver (three partial unique indexes); one non-ended assignment per job. All are composite-FK'd within the company.
- **Activation is atomic.** When a driver's active job ends (completed/cancelled/declined/reassigned), the same transaction:
  1. locks the driver row (`FOR UPDATE`),
  2. ends the current assignment,
  3. picks the lowest `queue_position` queued assignment for that driver,
  4. locks its truck row, checks that the truck is in service, has no other active job, and is suitable (or has an override),
  5. marks it `active` and writes the `job_events` for both.
  If the truck check fails, the queued job stays queued and the dispatcher is alerted. Nothing auto-picks a different truck.
- **Activation by hand:** a dispatcher can activate a specific queued assignment or reorder the queue. The same locks and indexes apply.

## 5. Concurrency and idempotency (busy dispatch, flaky phones)

- **Optimistic locking:** every job mutation sends the `version` it read and the server updates `WHERE id = :id AND version = :v`. A stale write gets `409 Conflict` with the current job, so two dispatchers can't silently overwrite each other.
- **Assignment races:** serialized by the database, not by `jobs.version` alone (that only protects one job). The partial unique indexes in §4.1 make a second **active** assignment for the same job, truck or driver impossible, even across two different jobs, and the service also takes `SELECT … FOR UPDATE` on the driver and truck rows so the loser gets a clean `409` instead of a constraint error. Two-connection PostgreSQL tests: (a) same job, two dispatchers; (b) **two different jobs, same truck**; (c) two different jobs, same driver, both trying to activate → exactly one wins each time.
- **Idempotency (driver status and every other mutation with a key):** the client sends a UUID `idempotency_key`. Unique `(company_id, idempotency_key)` on `job_events`; the event stores the actor and a **canonical request hash** (SHA-256 of the canonical JSON of the endpoint, job ID and normalized body).
  - Same key, same actor, same hash → return the **original result** (`200` with the original event/job state); nothing is applied twice.
  - Same key with a different actor, job or payload → **`409 Conflict`** (`idempotency_key_reused`), never a silent replay.
  - A request that failed validation writes no event, so its key isn't consumed and the client can retry.
- **Time:** `occurred_at` is server time (authoritative). The device's `reported_at` is stored as-is for offline/late uploads and never used for ordering or pricing without review.

## 6. Pricing linkage (Milestone 2 exit criterion)

- Estimate: the dispatcher prices the job with the pricing engine using the company schedule (e.g. Big Jay's $125 including 5 loaded miles, then $5.00/mi, exact miles; `PRICING_ENGINE.md` §6). A sent estimate is snapshotted.
- On customer acceptance → `QUOTED` with an accepted-quote snapshot. On `COMPLETED`, the final calculation uses the quote's schedule versions plus actual measurements (odometer loaded miles, with source) → invoice snapshot with quote-vs-final deltas.
- **Service time for pricing (step 5a).** An estimate is priced at the job's effective service time: `requested_for` when set, otherwise the moment the estimate is sent (an ASAP call). The snapshot records which (`pricing_basis.service_time_basis`) and the exact time (`context.service_time`). A quote counts toward quoting and dispatch only while it still prices the job: with `requested_for`, the recorded time must equal it (changing it makes the quote stale); for an ASAP job, re-pricing the snapshot's own stored rules at the current time must give exactly the same lines and totals, so crossing into a different rate window (e.g. day → night) requires a new estimate. A `priced_at` override is for previews only and is never stored.
- Loaded miles come from the driver's recorded `LOADED` and `AT_DEST` odometer readings or a routing estimate, **source recorded**, exact decimals (D8).
- **Final invoice (step 5b).** Only a `COMPLETED` job is invoiced, from its current accepted quote, which must still match the job's pricing basis and replay exactly. The final calculation reuses the quote's own stored context, rules and schedule versions; only loaded miles change. The issuer names the miles source explicitly, either `odometer` (`AT_DEST − LOADED` readings) or `routing_estimate` (a named routing source), and one is never substituted for the other. The `invoice_issued` snapshot (one per job, append-only) stores the measurement provenance and quote-vs-final deltas. Odometer readings come from the job's active driver, or from dispatch staff with a reason (on the driver's behalf, or after completion).
- **Step 5b billing decisions (owner, 2026-11-29):**
  1. **Invoice time.** The final invoice keeps the accepted quote's priced time. An accepted price isn't changed because the tow happened later.
  2. **Odometer corrections.** A wrong odometer reading can be corrected, but never overwritten. A correction is a new append-only row that supersedes the reading it fixes, recording the corrected value, the reason, who made it and when. It needs `jobs.measurements.correct` (supervisor or owner), and it is also written to the audit log. The invoice uses the latest reading and lists the correction history.
  3. **Late readings.** Dispatch staff can record a missing reading after completion, with a reason; no supervisor approval is needed for an ordinary late entry.
  4. **Dispatcher-entered miles** stay out of final billing. Only actual odometer readings or a named routing estimate can be used.
- **Step 5c (company pricing):** Big Jay's rates are a company rate sheet (`PRICING_ENGINE.md` §6). Quotes carry distinct measurements: loaded miles, deadhead miles, distance from the shop, winch feet, skates/dollies. A roadside invoice needs no miles source and is billed on its quoted distance from the shop. An invoice can carry an audited percentage discount (`pricing.quote.adjust`, with a reason; no threshold while D6 is open).
- **On-scene measurements (owner decision, 2026-11-29; checkpoint 2):**
  - **Deadhead miles:** dispatch records them after drop-off, with the source (dispatcher-entered or routing estimate).
  - **Winch footage and skates/dollies (0 = not used, 1 = used):** reported by the **job's driver**. Either the driver enters them in the driver app (`report_method = driver_app`), or dispatch enters what the driver told them (`phone` / `radio` / `in_person`). The record keeps the driver as `reported_by` and the dispatcher as the recorder, so a dispatcher entry is never attributed to the driver.
  - **Invoice guard:** the invoice requires every one of these that the accepted quote's rates use (an explicit 0 included), bills the recorded values with their provenance, and fails closed when one is missing. Quoted estimates are never billed as actual usage. A roadside call's distance from the shop is still billed as quoted.

## 7. Tenant isolation and audit

**Request-scoped tenant context.** `POST /auth/tenant` only validates a choice; nothing about the company is trusted from the session or client between requests. Every tenant API request runs this dependency chain:
1. Authenticate the opaque session cookie (ADR-0006): it must be active, not expired, and belong to an active user.
2. Read the **requested company** from the route (`/companies/{company_id}/…`) or a header. This is only a *candidate*.
3. Call `load_active_membership(user, candidate)` on **every request**. That checks an active membership, an active company and an active user, and builds `TenantContext` server-side. If it fails, return `404`/`403` without revealing whether the company exists.
4. `require_permission(...)`, then object scope (driver = current assignee) in the service.
5. Mutations also require the session-bound CSRF token and a trusted `Origin` (ADR-0006).
6. When ADR-0007 Phase 2 lands, the same dependency sets the tenant with **transaction-local** `set_config(..., true)` for RLS. It is never session-level, because pooled connections leak it.

A client-supplied company ID selects a candidate and never establishes authority by itself.

- Every table has `company_id`, with composite FKs for cross-references (job ↔ customer, job ↔ assignment ↔ driver/truck), so a job can't point at another company's truck. Same pattern as `membership_roles` (ADR-0004).
- All reads go through `TenantContext` + `scope_to_company()`, plus driver-assignee filtering. RLS (ADR-0007, PR #8) adds the database backstop when approved.
- Audit events (`audit_events`) for: job create, assignment/reassignment, dispatcher overrides (suitability, on-behalf status), cancellation, and post-terminal corrections. `job_events` is the operational timeline; `audit_events` is the security/compliance trail.

## 8. Exceptions

| Case | Behavior |
|---|---|
| Driver declines | Assignment ended (`declined`), event recorded, job back to `QUOTED`/`NEW`, dispatcher notified |
| Driver goes off duty mid-job | Blocked unless the job is handed off (reassign) or completed; supervisor override with reason |
| Truck breaks down en route | Dispatcher reassigns the truck; event chain preserved; truck → `out_of_service` |
| Customer cancels after dispatch | `CANCELLED` with reason; any cancellation fee only via a configured rule (no hardcoded fee) |
| Wrong vehicle or address discovered on scene | Edit with event (old/new values); re-price if the quote basis changed (new estimate snapshot, permission) |
| Police/rotation or non-consent tow | Captured via `tow_authority`; affects pricing ceilings (D4) and later impound/notice workflows (Milestone 5). **No legal deadlines are encoded here.** |

## 9. Test plan (for the implementation PRs)

- State machine: every allowed transition per profile; every disallowed transition rejected; terminal states immutable; on-hold returns exactly to `held_from_status`, including after hold → resume → hold again; hold-on-hold rejected.
- Object-level: a driver can't view or advance another driver's job; a dispatcher on-behalf transition requires a reason.
- Concurrency (PostgreSQL, two connections): double-assign the same job → exactly one wins; **two jobs racing for one truck** → exactly one active; two jobs racing to activate for one driver → exactly one active; queued→active promotion on job end is atomic; stale `version` → 409.
- Idempotency: same key + same request → original result, single event; same key + different payload/actor/job → 409.
- Request context: a request naming a company without an active membership → denied; a suspended membership mid-session → denied on the next request; a mutation without CSRF → rejected.
- Tenant: company A can't reference company B's truck, driver, or customer (composite FK + service tests).
- History: `job_events` UPDATE/DELETE rejected; corrections produce events.
- Pricing: complete job → invoice snapshot replays exactly (`replay()`), with quote-vs-final deltas.

## 10. Open decisions for the owner

| # | Decision | Recommendation |
|---|---|---|
| DD1 | Driver accept/decline step: on or off by default? | **Decided by owner (2026-11-29): drivers always explicitly accept jobs. No automatic acceptance in this implementation.** (Supersedes the 2026-11-25 note "company can disable for auto-accept".) |
| DD2 | Can a job be dispatched without a quote? | **Decided by owner (2026-11-29): a quote is required by default for every customer type** (customer-pay, motor club, police/government, contracted commercial). Skipping the quote is a deliberate **per-customer-account** setting, never inferred from the customer type and never a company-wide switch, to avoid unexpected billing or authorization problems. (Supersedes the 2026-11-25 "on for motor-club/police".) Implementation: the step 3 guard `dispatch_without_quote_allowed` stays False until the account setting exists. |
| DD3 | Driver active jobs: exactly one, or one active + queued? | **Decided (2026-11-25): one active + queued** |
| DD4 | Job number format | **Decided (2026-11-25): per-company sequence, e.g. `2027-000123`** |
| DD5 | Which service types are in the MVP? | **Decided (2026-11-25): tow, jump start, lockout, tire change, fuel delivery, winch-out** |

## 11. Proposed implementation sequence (each a reviewed PR)

1. Trucks + driver profiles (with composite FKs) + `jobs.view_all` permission.
2. Customers/contacts + jobs + job_vehicles + append-only `job_events`.
3. State machine (pure, table-driven tests) + job service with optimistic locking and idempotency.
4. Assignment + suitability check + concurrency tests.
5. Pricing linkage (estimate/quote/invoice snapshots on jobs).
6. API routes (after auth launch blockers) and the dispatch board UI.

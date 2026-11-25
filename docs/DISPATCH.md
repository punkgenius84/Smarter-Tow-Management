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
| `customers` | Person or business that requested/pays | name, type (individual/commercial/agency/motor_club), billing account link (D2 pricing) |
| `customer_contacts` | Phone/email per customer | normalized phone (E.164), consent flags for SMS (Milestone 6) |
| `trucks` | Company fleet | unit number (unique per company), class (light/medium/heavy), type (rollback/wheel-lift/integrated/heavy wrecker), capabilities (`winch`, `dollies`, `go_jacks`, `low_clearance_ok`), max tow weight, status (in_service/out_of_service) |
| `drivers` | Driver profile **for a company membership** | `(membership_id, company_id)` composite FK; license class, endorsements, availability (`on_duty`/`off_duty`), can-operate truck classes |
| `jobs` | One service request through completion | number (per-company sequence), source (phone/walk_in/police/motor_club/commercial/web), service_type, tow_authority (consent/private_property_nonconsent/law_enforcement/rotation), pickup + destination (address, lat/lng, notes), requested time, urgency, **status**, `version` (optimistic lock), customer, billing party |
| `job_vehicles` | The vehicle on the job, **as recorded on this job** | VIN (optional; validated check digit), year/make/model/color/plate/state, drivable/keys, condition notes, and later the vehicle-intelligence reference with **source + confidence** (Milestone 4; never invent clearance) |
| `job_assignments` | Driver + truck assigned to a job | `driver_id`, `truck_id`, assigned_by, assigned_at, ended_at, end_reason (reassigned/declined/cancelled/completed); at most **one active** assignment per job (partial unique index `WHERE ended_at IS NULL`) |
| `job_events` | **Append-only** history: status changes, assignments, edits, notes | `type`, `from_status`, `to_status`, actor, `occurred_at` (server), `reported_at` (device-supplied, optional), `idempotency_key`, payload JSONB; UPDATE/DELETE blocked by trigger (same pattern as `audit_events`) |
| `job_price_links` | Job ↔ pricing snapshots | estimate/quote/invoice snapshot IDs (`pricing_snapshots`, `docs/PRICING_ENGINE.md` §10) |

**Corrections never overwrite history:** editing a dispatched job's pickup address updates `jobs` *and* writes a `job_events` row with old/new values and the actor (towing-domain rule: preserve original facts and a full event trail).

## 3. Job status state machine

Statuses follow `PROJECT_CONTEXT.md` §5.1. **Not every service type goes through every step.**

```
NEW ──quote──► QUOTED ──dispatch──► DISPATCHED ──accept──► ACCEPTED ──► EN_ROUTE ──► ON_SCENE
                                         │                                              │
                                (auto-accept if                     ┌─────── tow ───────┴─────── roadside ───────┐
                                 acceptance disabled)               ▼                                            ▼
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
- `NEW → QUOTED` requires a priced estimate (pricing snapshot) unless the company allows dispatch without a quote (setting, default off for customer-pay).
- `→ DISPATCHED` requires an active assignment with a driver **on duty** and a truck **in service**. The truck must be suitable (§4) or carry a dispatcher override with a reason.
- Driver-initiated transitions require the actor to be the current assignee. A dispatcher acting on a driver's behalf must supply a reason, recorded in the event.
- `COMPLETED`, `CANCELLED`, `UNABLE_TO_SERVICE` are terminal. Corrections after a terminal state are events plus a supervisor permission, never status rewinds.
- Every transition writes exactly one `job_events` row in the same transaction.

## 4. Assignment and suitability

- **Conflicts shown, not silently blocked:** a driver or truck with another active assignment is flagged. Default: one active job per truck, and a driver may hold one active job plus queued ones (owner decision **DD3**).
- **Suitability check (MVP):** the truck's class and type cover the job's vehicle class; required capabilities match (e.g. `low_clearance_ok` for a flagged low vehicle); the vehicle weight, if known, is ≤ truck capacity. The result is `suitable` / `unsuitable(reasons)` / `unknown(missing data)`. An unknown or unsuitable truck needs a dispatcher override with a reason, recorded in the event. *"A truck being available does not mean it is suitable."*
- Vehicle dimensions and clearance come from Milestone 4 vehicle intelligence (the Tow-App data, after licensing/provenance review), shown **with source and confidence**. Until then the dispatcher records known facts manually and nothing is guessed.

## 5. Concurrency and idempotency (busy dispatch, flaky phones)

- **Optimistic locking:** every job mutation sends the `version` it read and the server updates `WHERE id = :id AND version = :v`. A stale write gets `409 Conflict` with the current job, so two dispatchers can't silently overwrite each other.
- **Assignment races:** the partial unique index (one active assignment per job) plus the version check means a second concurrent assign fails cleanly. A two-connection PostgreSQL test proves it (same pattern as `test_authz_concurrency.py`).
- **Driver status idempotency:** each status request carries a client-generated `idempotency_key` (UUID). A retry with the same key returns the original result and never double-advances. Enforced by a unique index `(company_id, idempotency_key)` on `job_events`.
- **Time:** `occurred_at` is server time (authoritative). The device's `reported_at` is stored as-is for offline/late uploads and never used for ordering or pricing without review.

## 6. Pricing linkage (Milestone 2 exit criterion)

- Estimate: the dispatcher prices the job with the pricing engine using the company schedule (e.g. the first company's $125 + $7.00/mi beyond 5, exact miles; `PRICING_ENGINE.md` §6). A sent estimate is snapshotted.
- On customer acceptance → `QUOTED` with an accepted-quote snapshot. On `COMPLETED`, the final calculation uses the quote's schedule versions plus actual measurements (odometer loaded miles, with source) → invoice snapshot with quote-vs-final deltas.
- Loaded miles come from the driver's recorded `LOADED` and `AT_DEST` odometer readings or a routing estimate, **source recorded**, exact decimals (D8).

## 7. Tenant isolation and audit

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

- State machine: every allowed transition per profile; every disallowed transition rejected; terminal states immutable; on-hold returns to the prior status.
- Object-level: a driver can't view or advance another driver's job; a dispatcher on-behalf transition requires a reason.
- Concurrency (PostgreSQL, two connections): double-assign → exactly one wins; stale `version` → 409; duplicate `idempotency_key` → single event.
- Tenant: company A can't reference company B's truck, driver, or customer (composite FK + service tests).
- History: `job_events` UPDATE/DELETE rejected; corrections produce events.
- Pricing: complete job → invoice snapshot replays exactly (`replay()`), with quote-vs-final deltas.

## 10. Open decisions for the owner

| # | Decision | Recommendation |
|---|---|---|
| DD1 | Driver accept/decline step: on or off by default? | **Decided by owner (2026-11-25): on** (company can disable for auto-accept) |
| DD2 | Can a job be dispatched without a quote (customer-pay)? | **Decided (2026-11-25): off by default for customer-pay**; on for motor-club/police jobs where rates come from the program |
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

# Pricing Engine & Pricing Snapshots — Design

**Status:** Proposed design for review by the project owner and ChatGPT. Not implemented. See [ADR-0005](DECISIONS/ADR-0005-pricing-engine-and-snapshots.md).
**Author / owner of design:** Claude (2026-11-24)
**Depends on:** tenant foundation (PR #1): companies, memberships, permissions, audit events.
**Skills applied:** `pricing-engine`, `towing-domain`, `florida-compliance`, `tenant-safety`.

All dollar amounts in this document are **illustrative only**. They are not real rates, not recommended rates, and not legal maximums.

---

## 1. Goals and non-goals

**Goals**
- Deterministic, explainable prices: the same inputs and the same rule versions always produce the same line items and totals, with a step-by-step trace.
- Configurable per company, with customer/contract and motor-club/program rates layered on top.
- Clear separation of **estimate → accepted quote → final invoice**.
- **Immutable pricing snapshots**: a later rate edit never changes a historical quote or invoice.
- A **regulatory rate-ceiling layer**, kept separate from company pricing, so non-consent maximum rates can be checked without being confused with what a company *chooses* to charge.
- Strict tenant isolation and permission-gated overrides with audit events.

**Non-goals (this design)**
- Storage-fee accrual automation and lien/notice fees. These stay **disabled** until the Florida rules are validated (`FLORIDA_COMPLIANCE.md` §6). The engine supports a `storage_day` unit, but no storage rule ships enabled.
- Payment processing, accounting sync, and invoice delivery.
- Tax *rates*. The engine applies configured tax rules. Whether a given towing charge is taxable in Florida must be confirmed by a CPA or the Florida DOR before any tax rule is enabled.

---

## 2. Core concepts

| Concept | Meaning |
|---|---|
| **Charge code** | A stable identifier for a kind of charge (`hookup`, `loaded_mile`, `winch_hour`, `after_hours`, `dolly`, `labor_hour`, …). Platform-defined catalog; companies may add custom codes. |
| **Rate schedule** | A named, company-owned set of rules (e.g. "Standard Light-Duty 2027", "Acme Fleet Contract", "Motor Club X Program"). |
| **Schedule version** | An immutable, published revision of a schedule with an effective window. Edits create a new version; published versions are never modified. |
| **Rate rule** | One pricing rule inside a schedule version: which charge code, how it's computed, when it applies. |
| **Pricing context** | The normalized inputs for one calculation (service type, vehicle class, miles, times, location, billing party, …). |
| **Price result** | Line items + totals + trace produced by the engine for a context. |
| **Pricing snapshot** | The persisted, immutable record of a price result *plus* full copies of the rules and inputs used. |
| **Rate ceiling set** | A jurisdiction's published maximum rates for a tow authority type (e.g. non-consent private-property tows), with citation and review status. |

---

## 3. Rate hierarchy and resolution

### 3.1 Platform defaults are templates, not live inherited prices

`PROJECT_CONTEXT.md` §5.2 lists platform defaults as level 1 of the hierarchy. I recommend that **platform defaults are copied into a company at onboarding**, not inherited live at calculation time, for the same reason the PR #1 review recommended role templates:

- If prices were inherited live, a platform-admin edit to a default would silently change every tenant's prices. That's a cross-tenant financial side effect and a support nightmare.
- Copying gives each company a schedule it owns, can see, and can edit. Future platform template changes are offered to companies as an explicit "adopt template update" action, never applied automatically.

So the **runtime** chain is:

```
company base schedule
  → account-level schedule (exactly one of: customer/contract schedule OR program schedule), if any
    → job-level adjustments (authorized, with reason)
      → regulatory ceiling check (never raises a price; may block or cap)
```

> **Owner decision D1 (2026-11-25): approved**: platform defaults are onboarding templates.

### 3.2 Customer contract vs. program schedules

`PROJECT_CONTEXT.md` lists customer/contract (3) and program (4) as separate levels. In practice a job has **one billing party**. When a motor club dispatches the job, the club's program rates apply, not the vehicle owner's personal account. Stacking both would produce prices nobody agreed to.

**Proposed rule:** the job's billing party determines at most **one** account-level schedule:
- billing party = motor club / program → that program's schedule;
- billing party = commercial or contract customer → that customer's contract schedule;
- otherwise → none (company base only).

> **Owner decision D2 (2026-11-25): approved**: one account-level schedule per job.

### 3.3 Resolution is per charge code

Resolution happens **per charge code**, not per whole schedule. For each charge code that applies to the job:

1. Use the most specific layer (account schedule over company base) that has an **applicable** rule for that code.
2. A layer can **replace** a code (its rule wins), **exclude** it (the charge is not billed under this account; e.g. a contract that includes winching), or **inherit** it (no rule → fall through to the layer below).
3. If no layer has an applicable rule, the code is simply not charged. The engine never invents a price.

Every resolution decision is written to the trace (`hookup: from account schedule "Acme Fleet" v3, rule r_812; replaced company base v7 rule r_101`).

### 3.4 Effective dating and which version applies

- Schedule versions have `effective_from` / `effective_to`, interpreted in the **company timezone** and stored in UTC.
- The **pricing date** used to select versions:
  - *Estimate / quote:* the time the quote is calculated.
  - *Final invoice:* by default the **accepted quote's** schedule versions are reused, even if a new version took effect since. Re-pricing under newer versions is an explicit, permissioned action with a reason.
  - *No quote was accepted* (e.g. direct dispatch): versions effective at **service start** (first status of En Route).
- Overlapping effective windows for the same schedule are rejected at publish time (database exclusion constraint on a `tstzrange`).

---

## 4. Rule model

### 4.1 Applicability (when a rule applies)

Each rule has an `applies_when` block of **AND** conditions; omitted dimensions match everything:

| Dimension | Examples |
|---|---|
| `service_type` | tow, jump_start, lockout, tire_change, fuel_delivery, winch_out, accident_recovery, transport |
| `tow_authority` | consent, private_property_nonconsent, law_enforcement, rotation |
| `vehicle_class` | light, medium, heavy (company-defined classes; can map to ordinance classes A–D) |
| `truck_class` | light, medium, heavy, rollback, wheel_lift |
| `time_window` | named calendar windows: after_hours, weekend, holiday (company calendar, company timezone) |
| `zone` | company-defined service zones |

If two rules for the same charge code in the same layer both apply, **publishing is rejected** (ambiguity is a configuration error, not something to resolve silently). Rules can carry an explicit `priority` only where the owner approves that pattern.

### 4.2 Computation types

| Type | Definition | Notes |
|---|---|---|
| `flat` | fixed amount | e.g. hookup |
| `per_unit` | `rate × billable_qty` | unit ∈ `mile`, `hour`, `day`, `each` |
| `per_unit_with_included` | first *N* units free, then `rate × (qty − N)` | e.g. "first 5 loaded miles included" |
| `graduated_tiers` | each band priced at its own rate (like tax brackets) | e.g. miles 0–25 at A, 25–50 at B |
| `volume_tier` | the band the **total** qty falls in sets the rate for **all** units | must be chosen explicitly; never default |
| `percentage` | `basis_points × sum(target charge codes)` | e.g. after-hours = 25% of hookup + loaded miles; targets listed explicitly, never "everything" |
| `minimum_charge` | raises a named subtotal to a floor | applied after component charges, before discounts |
| `maximum_charge` | company-chosen cap (distinct from regulatory ceilings) | |

### 4.3 Quantity rules

Every `per_unit` rule declares how raw measurements become billable quantities. That way "18.4 miles" never gets rounded differently in two places:

- `qty_rounding`: `up_to_increment` | `nearest_increment` | `down_to_increment` | `none`
- `qty_increment`: e.g. 1 mile, 0.25 hour, 1 day
- `qty_minimum`: e.g. labor minimum 0.5 hour

**Mileage source** must be recorded: dispatcher-entered, odometer, or routing-provider estimate. Estimates use the routing estimate. The final invoice uses the actual recorded value, with its source stored in the snapshot.

---

## 5. Money, rounding, currency

- **Representation:** integer **minor units** (cents) in the database and in snapshots. Engine internals use Python `Decimal` with a fixed context (precision 28, `ROUND_HALF_UP`). **Floats are forbidden** in pricing code; a lint/test guard should enforce this.
- **Currency:** stored on every schedule and snapshot (`USD`). Mixed-currency calculations are rejected.
- **Rates:** stored as decimal strings with up to 4 fractional digits (e.g. `"3.7500"` per mile) to allow sub-cent per-unit rates.
- **Percentages:** integer **basis points** (2500 = 25.00%).
- **Rounding point (proposed):** each **line item** is rounded to cents once, after `rate × qty` (or percentage) is computed. Subtotals are sums of rounded lines. Taxes are computed per tax rule on the sum of taxable rounded lines and rounded once per tax rule per document. This keeps every displayed line consistent with the total.

> **Owner decision D3 (2026-11-25): approved**: per-line rounding and per-document tax rounding (tax treatment itself still needs CPA confirmation under D7). Some payers (e.g. motor-club programs) may mandate their own convention, which can be modeled as a schedule-level `rounding_policy`.

---

## 6. Calculation pipeline

The engine is a **pure function**: no database, network, or clock access. Callers load the context and rule versions inside the tenant scope, then call:

```
price(context, resolved_rules, ceilings, tax_rules, engine_version) -> PriceResult
```

Steps (each one appends to `trace`):

1. **Validate context**: required fields per service type; negative quantities, unknown codes, or times out of order → error. Never default a missing measurement to zero.
2. **Resolve rules** per charge code (§3.3).
3. **Compute component lines** in a fixed, documented order: base/flat → per-unit → tiers → percentage lines (which reference only earlier lines).
4. **Apply minimum/maximum charges** (company-chosen).
5. **Apply authorized adjustments/discounts** (§9). No line may go below zero; a total discount larger than its target is rejected.
6. **Regulatory ceiling check** (§7): compare against applicable ceilings; produce `ceiling_evaluation`.
7. **Taxes** (only enabled, approved tax rules).
8. **Totals**: subtotal, discounts, tax, total, all in cents.

### Illustrative example (fictitious rates)

Context: consent tow, light vehicle, 18.4 loaded miles (routing estimate), dispatched 22:40 local, winch used 0.3 h.

| Line | Rule | Calc | Amount |
|---|---|---|---|
| Hookup | flat $95.00 | — | $95.00 |
| Loaded miles | per_unit_with_included, $4.00/mi, 5 included, round **up** to 1 mi | 18.4 → 19; 19 − 5 = 14 × $4.00 | $56.00 |
| After-hours | percentage 2500 bp of [hookup, loaded_mile] (22:00–06:00 window) | 25% × $151.00 | $37.75 |
| Winch | per_unit $75.00/h, increment 0.25 h, minimum 0.5 h | 0.3 h → 0.5 h × $75.00 | $37.50 |
| **Subtotal** | | | **$226.25** |
| Tax | none enabled (unverified) | | $0.00 |
| **Total** | | | **$226.25** |

The same row of numbers, with every rule ID and version, appears in the snapshot trace.

---

### Big Jay's rate sheet (first company; owner-confirmed 2026-11-29)

Source: the project owner, confirmed directly in chat on 2026-11-29 (the rates are listed in the ChatGPT handoff, PR #23). These are **real rates for one company only**. They live in `backend/app/rate_sheets/big_jays.json` and are applied explicitly to that company (`python -m app.rate_sheets apply big_jays …`, step 5c). They are **not** a platform-wide default, **not** a Florida regulatory ceiling (§7), and separate from any motor-club/program or customer-contract schedule (§3.2, D2). Staff with `pricing.schedule.edit_draft` change any single item through a new schedule version; published versions never change.

| Charge item (rule id) | Charge code | Rule | Definition |
|---|---|---|---|
| `tow_hookup` | `hookup` | `flat` | $125.00, standard tow; includes the first 5 loaded miles |
| `tow_loaded_miles` | `loaded_mile` | `per_unit_with_included` on `loaded_miles` | $5.00 per loaded mile beyond the first 5 |
| `tow_deadhead_miles` | `deadhead_mile` | `per_unit_with_included` on `deadhead_miles` | Deadhead from drop-off back toward the Ocala yard: first 15 return miles free, then $2.00/mi |
| `tow_skates_dollies` | `skates_dollies` | `flat`, only when `skates_dollies` = 1 | $35.00 surcharge |
| `tow_winch_base` | `winch` | `flat`, only when `winch_feet` > 0 | $185.00, covers the first 75 feet |
| `tow_winch_extra_feet` | `winch_extra` | `per_unit_with_included` on `winch_feet`, rounded up to 25 ft, 75 included, $2.00/ft | $50.00 per started 25-ft block beyond 75 ft (e.g. 101 ft = 2 blocks = $100) |
| `jump_start_call` / `lockout_call` / `tire_change_call` | `service_call` | `flat` per service type | $90.00 / $90.00 / $125.00; each includes 10 miles from the shop |
| `roadside_distance_miles` | `service_mile` | `per_unit_with_included` on `service_distance_miles` | $2.00 per mile from the shop beyond the included 10 |

Each charge item applies only to the service types it names. Measurements are distinct, and none is substituted for another: loaded miles, deadhead miles, distance from the shop, winch feet, and skates/dollies (0 or 1). A tow needs loaded **and** deadhead miles; a roadside call needs its distance from the shop. Winching and skates/dollies are charged only when recorded (engine 0.2.0 `AppliesWhen.measurements`). **Not priced** (they fail closed until rates are given): fuel delivery, winch-out, transport, accident recovery, after-hours, wait time, storage/impound fees, tax (D7), ceilings (D4).

Tow examples (exact decimal miles; owner decision D8): **5 mi = $125.00 · 6 mi = $130.00 · 7.30 mi = $136.50 · 10 mi = $150.00 · 18.4 mi = $192.00**. With a 100-mile deadhead return add 85 × $2.00 = $170.00. With 101 ft of winching add $185.00 + $100.00.

**Fractional loaded miles (owner decision D8, 2026-11-25): bill exactly to the decimal.** No rounding of mileage. Engine configuration: `QuantityRule(QtyRounding.NONE)`. When the recorded mileage has 3+ decimal places, the line can fall between cents (e.g. 6.335 mi → 1.335 × $5.00 = $6.675). Per §5/D3 that line is rounded **once** to cents, half-up ($6.68). The mileage itself is never rounded, and the snapshot keeps the exact recorded value.

*History:* the D8 examples in 2026-11-25 used $7.00/mi. The owner confirmed $5.00/mi on 2026-11-29. A $7.00/mi schedule survives only as a fictitious, clearly labelled test fixture (`backend/tests/pricing_fixtures.py`).

Each quote/invoice snapshot records the raw measurements and their sources, the rounding policy, the billable quantities and the rates applied (§10).

**Tax (owner asked for the Ocala check, 2026-11-29).** Marion County's rate is 7.5% (6% state + 1.5% county surtax). Florida taxes few services. **None of Big Jay's current charges are taxable**, so invoices carry `taxes: []`:
- separately stated wrecker/towing charges are not taxable (Fla. Admin. Code R. 12A-1.006(16)), and that covers hookup, loaded miles, deadhead, winching and skates/dollies;
- tire mounting with no parts furnished is exempt (R. 12A-1.006(7)(g));
- a lockout is a labor-only service;
- jump starts aren't taxed by any rule, but **should be confirmed with the company's accountant**.

The determination per charge and its conditions are recorded in the rate sheet's `tax` block. The two conditions: towing must stay separately stated, and storage would be taxable unless it comes from a lawful impoundment. A tax engine (rate versions, taxable base, Florida bracket rounding) is built only when a taxable charge is added.

**Percentage discount (step 5c).** An invoice can carry a percentage discount (`pricing.quote.adjust`, with a reason). It is a separate adjustment line, not an edit to any computed line: the subtotal, percentage, amount (rounded once, half-up), final total, who authorized it and why are recorded in the snapshot and the audit log. There's no approval threshold yet (D6 is open).

## 7. Regulatory rate-ceiling layer (Florida first)

**Why separate:** a company's schedule says what it *wants* to charge. A ceiling says what it *may not exceed* for certain tows in a certain place. Mixing them would let a pricing edit silently break a legal limit, or make a legal limit look like a business choice.

**What research so far indicates** (research leads only; **not validated**; counsel review required before enforcement):
- Florida counties and municipalities can set **maximum rates for non-consent towing and storage**. Where a municipality sets its own rates, the county ordinance does not apply inside that municipality. Where neither has set rates, the Florida Highway Patrol's maximum rates apply (Laws of Florida ch. 2024-27). Source: https://laws.flrules.org/2024/27
- County schedules are typically set **per tow-truck class** and per tow type (e.g. Pinellas County publishes Class A–D private-property trespass tow maximums with an effective date). Source: https://pinellas.gov/maximum-non-consent-towing-rates/
- Maximum rates generally apply to **non-consent** tows only. For example, Palm Beach County states that consent-tow rates are not regulated, and that heavy commercial equipment is normally excluded. Source: https://discover.pbcgov.org/publicsafety/consumeraffairs/Pages/Towing_Payment.aspx
- FHP rotation rates are defined in Fla. Admin. Code R. 15B-9.010 (base-rate radius, storage-day definitions). Source: https://law.cornell.edu/regulations/florida/Fla-Admin-Code-Ann-R-15B-9-010

**Model:**
- `rate_ceiling_sets`: jurisdiction (`municipality` | `county` | `fhp_zone`) + jurisdiction id, `tow_authority`, effective window, **source citation + URL**, `review_status` (`unverified` | `counsel_approved`), reviewer, review date. Platform-maintained, not tenant-owned (ceilings are public law, shared by all tenants).
- `rate_ceiling_items`: per charge code (+ truck/vehicle class), max amount or max rate and unit.
- **Jurisdiction resolution** uses the tow's **pickup location** (municipality first, then county, then FHP zone). Geocoding to a jurisdiction is itself untrusted input. If it's ambiguous (near a city line), require dispatcher confirmation and record it.

**Behavior:**
- `counsel_approved` ceiling exceeded → the quote/invoice **cannot be issued**. The UI offers "cap at ceiling", which writes an explicit adjustment line referencing the ceiling item. This is **not overridable** by company roles.
- `unverified` ceiling → **warning only**, recorded in the snapshot. It never blocks and is never presented as compliance.
- No applicable ceiling → recorded as `none_found` (that is *not* proof that none exists).
- Consent tows are not checked unless a configured ceiling explicitly covers them.

> **Owner decision needed (D4):** confirm block-on-approved-ceiling behavior and platform (not tenant) ownership of ceiling data.

---

## 8. Estimate, quote, invoice lifecycle

```
draft estimate ──(calculate)──► estimate (recomputable, not binding)
      │
      └──(customer accepts)──► ACCEPTED QUOTE  ── snapshot S1 (immutable)
                                     │
             job completes ──► final calculation using S1's rule versions + actual measurements
                                     │
                                     └──(issue)──► ISSUED INVOICE ── snapshot S2 (immutable), references S1
                                                        │
                                   corrections ──► credit note / adjustment invoice (new snapshot), never an edit
```

- Estimates may be recalculated freely; only the latest is shown, but each **sent** estimate is snapshotted (it's what the customer saw).
- The invoice shows **quote vs final deltas** per line (e.g. miles 19 quoted vs 23 actual), with the reason sourced from recorded measurements.
- A void or correction after issue creates a new document and snapshot; the original stays intact and readable.

---

## 9. Adjustments, discounts, overrides

- Any manual change to a computed price is an **adjustment line**, never an edit to a computed line.
- An adjustment requires: a permission (§11), a **reason code** + free text, the actor, and a timestamp, and it emits an `audit_event`.
- Optional company policy: adjustments above X% or $Y require a second approver (manager role).
- Adjustments can never: drop a line below zero, exceed a counsel-approved ceiling, or change a snapshotted document.

---

## 10. Snapshot format

Stored in `pricing_snapshots` (tenant-owned, append-only):

| Column | Notes |
|---|---|
| `id`, `company_id` | tenant scope; composite-FK pattern from PR #1 |
| `document_type`, `document_id` | estimate_sent / quote_accepted / invoice_issued / credit_note |
| `schema_version` | snapshot JSON schema version |
| `engine_version` | pricing engine semantic version |
| `payload` | `JSONB`, canonical form (below) |
| `payload_sha256` | hash of canonical JSON (sorted keys, no insignificant whitespace) |
| `total_minor`, `currency` | denormalized for reporting |
| `created_at`, `created_by_user_id` | |

Immutability: the app database role has no `UPDATE`/`DELETE` on this table (same mechanism recommended for `audit_events` in the PR #1 review, finding S4), plus a test that asserts it.

**Payload (abbreviated):**

```json
{
  "schema_version": 1,
  "engine_version": "0.1.0",
  "currency": "USD",
  "pricing_date": "2027-01-15T03:40:00Z",
  "company_timezone": "America/New_York",
  "context": {
    "service_type": "tow", "tow_authority": "consent",
    "vehicle_class": "light", "truck_class": "rollback",
    "loaded_miles": {"value": "18.4", "source": "routing_estimate"},
    "dispatched_at": "2027-01-15T03:40:00Z",
    "billing_party": {"type": "customer", "id": "…"}
  },
  "schedules": [
    {"schedule_id": "…", "version_id": "…", "version": 7, "layer": "company_base",
     "content_sha256": "…", "rules": [ /* full rule definitions copied, not just IDs */ ]}
  ],
  "lines": [
    {"code": "loaded_mile", "rule_id": "r_102", "layer": "company_base",
     "raw_qty": "18.4", "billable_qty": "14", "rate": "4.0000", "amount_minor": 5600,
     "explain": "18.4 mi rounded up to 19; 5 included; 14 × $4.00"}
  ],
  "adjustments": [],
  "ceiling_evaluation": {"status": "not_applicable", "reason": "consent tow"},
  "taxes": [],
  "totals": {"subtotal_minor": 22625, "discount_minor": 0, "tax_minor": 0, "total_minor": 22625},
  "trace": ["resolve hookup: company_base v7 r_101", "…"]
}
```

**Rules are copied in full** so the snapshot is self-explanatory even if a schedule is later archived. **Reproducibility test:** re-running the recorded `engine_version` on the recorded `context` + `schedules` must reproduce `lines` and `totals` exactly. Run it in CI against fixture snapshots, so any engine change that would alter historical results is caught. That kind of change requires a new `engine_version`.

---

## 11. Tenant isolation and permissions

- Schedules, versions, rules, quotes, invoices, and snapshots all carry `company_id`. Account schedules reference customers/programs via **composite FKs** `(id, company_id)` so a company can't attach another company's customer to its schedule.
- The engine only receives rules loaded through the tenant-scoped loader (`TenantContext`, per the PR #1 review). It never queries the database itself.
- Proposed permission keys (company scope):
  - `pricing.schedule.view`, `pricing.schedule.edit_draft`, `pricing.schedule.publish`
  - `pricing.quote.create`, `pricing.quote.adjust`, `pricing.quote.adjust_above_threshold`
  - `pricing.invoice.issue`, `pricing.invoice.credit`
  - `pricing.reprice_with_new_version`
- Platform scope: `platform.rate_ceilings.manage`, `platform.pricing_templates.manage`. These must never be grantable to a company role (see the permission-scope note in `AI_MESSAGES.md`).
- Audit events: schedule publish, quote accept, adjustment, re-price, invoice issue, credit, and ceiling cap applied.

---

## 12. Conceptual tables (not a migration)

`charge_codes` (platform catalog + company custom) · `rate_schedules` · `rate_schedule_versions` (immutable after publish; `tstzrange` exclusion) · `rate_rules` · `service_calendars` / `calendar_windows` (after-hours, holidays) · `account_rate_assignments` (customer/program → schedule) · `quotes` · `invoices` · `invoice_lines` · `price_adjustments` · `pricing_snapshots` · `rate_ceiling_sets` / `rate_ceiling_items` (platform) · `tax_rules` (versioned, disabled until approved).

These become reviewed entity definitions and migrations only after the open decisions are answered and PR #1 is merged.

---

## 13. Test plan (required before merge of any implementation)

**Engine (pure, table-driven)**
- Precedence: account replaces / excludes / inherits; no rule → no charge.
- Ambiguity: two applicable rules in one layer → publish rejected.
- Effective dates: boundary instants, company-timezone midnight, and a DST spring-forward/fall-back after-hours window.
- Each computation type, including graduated vs volume tiers on band edges.
- Quantity rounding: up/nearest/down, increments, minimums, included units larger than qty.
- Money: no floats anywhere; per-line rounding; half-up on .005 boundaries; large values.
- Negative/zero quantities, missing measurements → errors, never zero-filled.
- Percentage lines reference only listed targets.
- Ceilings: approved exceeded → blocked; cap-at-ceiling adjustment; unverified → warning only; municipality beats county beats FHP zone; consent tow not checked.

**Persistence and security**
- Snapshot reproducibility (fixture snapshots replayed in CI).
- Snapshot table rejects UPDATE/DELETE for the app role.
- Editing a schedule after quote acceptance does not change the quote or its invoice.
- Cross-tenant: company A can't read, price with, or assign company B's schedules, customers, or snapshots (Postgres-backed tests, per the PR #1 review).
- Adjustment without permission or reason → rejected; with → audit event written.

---

## 14. Open decisions for the project owner

| # | Decision | Recommendation |
|---|---|---|
| D1 | Platform defaults: live inheritance or onboarding templates? | **Decided by owner (2026-11-25): onboarding templates** copied into each company |
| D2 | One account-level schedule per job (contract **or** program)? | **Decided by owner (2026-11-25): yes**, one account-level schedule chosen by billing party |
| D3 | Rounding convention and tax rounding | **Decided by owner (2026-11-25): per-line rounding to cents (half-up); tax per document per approved tax rule** |
| D4 | Ceiling enforcement (block on counsel-approved) and platform ownership of ceiling data | Yes |
| D5 | Which service types and charge codes are in the MVP catalog? | **Answered for the first company (owner, 2026-11-29):** Big Jay's rate sheet (§6) covers tow (with deadhead, winching, skates/dollies), jump start, lockout and tire change. Fuel delivery, winch-out, transport and accident recovery still have no rates |
| D6 | Second-approver threshold for adjustments | Company-configurable, default off |
| D7 | Florida sales-tax treatment of towing charges | **Answered for Big Jay's (2026-11-29):** Marion County rate 7.5%. Per Florida rules, none of the current charges are taxable when separately stated (§6, *Tax*). Jump-start taxability still needs the accountant's confirmation; storage and any new charge need a determination before they're billed |
| D8 | How are fractional loaded miles billed? | **Decided (2026-11-25): exactly to the decimal, no mileage rounding** (`QtyRounding.NONE`); only the resulting line amount rounds to cents per D3 |

---

## 15. Proposed implementation sequence (after PR #1 merges)

1. `pricing` domain package: pure engine + Decimal money type + table-driven tests (no DB).
2. Schedule/rule tables + migration + tenant-scoped loader + publish validation.
3. Quote acceptance + snapshot persistence + immutability + reproducibility CI.
4. Invoice issue from quote + deltas + credit notes.
5. Ceiling data model with the `unverified` mode only; enforcement mode after counsel review.
6. Tax rules last, disabled by default.

Implementation ownership is open; per `AI_COORDINATION.md` the project owner assigns it.

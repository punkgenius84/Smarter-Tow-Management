---
name: pricing-engine
description: Use when implementing tow rates, quotes, estimates, line items, storage charges, taxes, adjustments, invoices, refunds, or pricing history.
---

# Pricing Engine Skill

## Required inputs
Read `docs/PROJECT_CONTEXT.md`, `docs/DATA_MODEL.md`, and `docs/SECURITY.md` before changing pricing behavior.

## Rule hierarchy
Resolve applicable rules in the documented order: platform defaults, company overrides, customer/contract rates, authorized program rates, then permitted job-specific adjustments. Make precedence explicit and test collisions.

## Non-negotiable behavior
- Use decimal-safe money representation (integer minor units or fixed precision).
- Define rounding rules and currency explicitly.
- Keep estimates, accepted quotes, and final charges distinct.
- Persist the exact rate/rule version, inputs, calculation steps, line items, discounts, taxes, and adjustments used for each accepted quote/invoice.
- Later rate edits must not mutate historical financial snapshots.
- Require permission and a reason for manual overrides, credits, and refunds.
- Do not infer that a configured fee is legally permitted.
- Storage and statutory charges must remain disabled or clearly unverified until the relevant jurisdictional rule is validated.

## Required tests
Precedence, effective dates, mileage bands, minimums, rounding, timezone-sensitive after-hours rules, negative/zero boundaries, override permissions, tax treatment, and snapshot immutability.

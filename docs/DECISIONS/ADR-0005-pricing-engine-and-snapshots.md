# ADR-0005: Pricing Engine and Immutable Pricing Snapshots

- **Status:** Proposed (awaiting project-owner decisions D1–D7 in `docs/PRICING_ENGINE.md` §14)
- **Date:** 2026-11-24
- **Author:** Claude

## Context
Pricing is a high-risk domain (`AGENTS.md` §2, `pricing-engine` skill). Prices must be deterministic, explainable, configurable per company and per account, and historically immutable. Florida local governments may cap non-consent towing rates, and those caps differ by municipality, county, tow type, and truck class.

## Decision
1. Implement pricing as a **pure calculation engine** (no DB, network, or clock access) that takes a validated context and tenant-scoped rule versions and returns line items, totals, and a trace.
2. **Platform defaults are onboarding templates** copied into each company, not live-inherited prices.
3. Runtime resolution is **per charge code** across: company base schedule → one account-level schedule (contract *or* program, chosen by billing party) → authorized adjustments.
4. Schedule versions are **immutable once published**, with non-overlapping effective windows in company time.
5. Money is **integer minor units**; engine math uses `Decimal` with a fixed context; floats are forbidden. Lines round to cents once.
6. Accepted quotes, issued invoices, and credit notes each persist a **self-contained, hashed, append-only pricing snapshot**, with rules copied in full, verified by a CI reproducibility test.
7. **Regulatory rate ceilings** are a separate, platform-maintained layer with citations and review status. Counsel-approved ceilings block issuance when exceeded (with an explicit cap-at-ceiling adjustment). Unverified ceilings only warn.
8. Storage-fee automation and tax rules ship **disabled** until compliance and tax review.

## Consequences
- Historical financial records stay explainable and unchanged by configuration edits.
- More tables and an explicit publish step; configuration ambiguity becomes a publish-time error instead of silent behavior.
- Engine changes that alter results require a new `engine_version` and are caught by replaying fixture snapshots.
- Ceiling data needs ongoing legal maintenance and review dates; the product must never present unverified ceilings as compliance.

## Security impact
All pricing records are tenant-owned with composite FKs. The engine receives only rules loaded via the tenant-scoped context. Overrides and re-pricing are permission-gated and audited. Platform-scope permissions (`platform.rate_ceilings.manage`, `platform.pricing_templates.manage`) must not be grantable to company roles.

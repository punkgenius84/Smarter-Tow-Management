# Subscription billing: owner decisions

**Status:** decided by the owner on 2026-11-29. **Nothing is built yet, and it isn't scheduled:** the owner wants it noted for later, not built now. This is the spec for the future self-service sign-up and billing work. Live charging needs explicit owner authorization (CLAUDE.md).

## Plans

| Plan | Price charged | Term | Effective monthly |
|---|---|---|---|
| Monthly | $100.00 | 1 month | $100.00 |
| 6 months upfront | $500.00 | 6 months | ≈ $83.33 ($100 off) |
| 1 year upfront | $1,000.00 | 12 months | ≈ $83.33 ($200 off) |

Prices are per company (tenant). Per-truck or per-user pricing has not been decided and is not part of this.

## Free trial

- Every plan starts with a **7-day free trial**.
- A **valid card on file is required at sign-up** to start the trial.
- If the company hasn't cancelled by the end of day 7, the card is **charged automatically** for the chosen plan.
- **One trial per company and per card.** A repeat sign-up with the same card or company gets no second trial.

## Renewal

- Every plan **auto-renews for the same term at the same price** ($100 monthly, $500 every 6 months, $1,000 yearly) until the company cancels.
- A reminder email is sent before each 6-month or yearly renewal.

## Cancellation and refunds

- Cancelling stops the **next** renewal. The company keeps access until the end of the term it has paid for.
- **No refunds** for unused time on a 6-month or yearly plan.
- Cancellation must be available online, from the account, without contacting support.

## Failed payments

- The payment processor retries the card and emails the company.
- After a **7-day grace period** with no successful payment, the account becomes **read-only**.
- **No data is deleted.** A successful payment unlocks the account immediately.

## Implementation notes (for whoever builds it)

- Payment processor: **Stripe** (confirmed by the owner, 2026-11-29): Checkout, Billing, Customer Portal. Card data never touches our servers.
- **Stablecoins (optional, owner-approved):** Stripe can take USDC, settled to us in dollars. One-off stablecoin payments fit the 6-month and yearly plans. Recurring stablecoin subscriptions are a Stripe preview that needs an access request, and stablecoin payments have no dispute support. Cards stay the default and remain required for the trial.
- Email/SMS (owner: use free tiers where possible): see the provider note in the BBS entry; the code sends through one interface so the provider can be swapped.
- The subscription state is enforced **server-side** per tenant. A read-only tenant's write routes are refused by the API, never just hidden in the UI.
- Stripe keys and webhook secrets live in server configuration, never in Git. Webhooks are verified by signature and processed idempotently.
- Build and test entirely in **Stripe test mode** first.
- **Legal check before launch:** Florida's automatic-renewal statute (Fla. Stat. 501.165) covers service contracts that renew for periods longer than one month, which includes the 6-month and yearly plans. A violation can make the renewal clause unenforceable. Whether it reaches business customers must be confirmed before launch. Either way, the sign-up page must show the trial length, the price charged after the trial, the renewal terms and how to cancel, clearly and before the card is collected.

## Related decision: sales tax on jump starts

Jump starts stay **not taxed** (owner, 2026-11-29) unless the accountant or the Department of Revenue says otherwise. The Big Jay's rate sheet already treats them this way.

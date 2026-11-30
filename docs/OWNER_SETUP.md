# Owner setup guide: outside accounts and keys

**Two-factor login is needed now** (no account to open). **Everything else is for later:** sign-up, billing and email/text recovery are decided but not scheduled (owner, 2026-11-29). Open those accounts when that work starts.

This is the owner's checklist for the outside services Smarter Tow Management depends on, and the rules for handling their keys. Developer setup (database, running the API) is in [backend/README.md](../backend/README.md).

## Ground rules (read first)

1. **You open every account yourself, in the company's name.** Stripe, the email service and the texting service belong to the business, not to a developer or an AI assistant.
2. **Nobody needs your card number, bank details, passwords or login codes.** Not Claude, not ChatGPT, not a contractor. If anyone asks for them, the answer is no. The software only ever needs **API keys**, and only in the server settings described below.
3. **Keys go into the server's settings (environment variables / the hosting provider's secrets manager), never into GitHub,** chat messages, email, screenshots or documents. A key pasted anywhere public must be treated as stolen: revoke it in that service's dashboard and create a new one.
4. **Test mode first.** Billing is built and tested entirely with Stripe's test-mode keys, which move no real money. Switching to live keys is an owner decision, made only after the test run is reviewed (CLAUDE.md: no billing actions without explicit owner authorization).
5. **Give each key the least access it needs.** Use restricted keys where the service offers them, and turn on two-factor login for every one of these accounts.

## Creating your owner account (once, at installation)

There's no sign-up page yet. Whoever installs the server creates the first company and your owner account with a one-time setup command (`backend/README.md`, "First owner").

- [ ] Have them **back up the database first**, and run it only against the real production database, at setup time.
- [ ] **Type the password yourself** when it asks. Nobody else needs to know it, and it's never put on the command line or shown on screen.
- [ ] Sign in, then set up two-factor straight away. The app won't open company pages until you do.

## Two-factor login for owners and admins (needed now, no account to open)

Company owners and admins sign in with their password **and** a 6-digit code from an authenticator app on their phone (Google Authenticator, Microsoft Authenticator, 1Password, Authy...). It's free and works without cell service.

- [ ] When you first sign in as an owner, set it up: scan the QR code, enter a code, and **save the ten recovery codes somewhere safe** (printed in the office safe, or a password manager). They're shown only once, and they're the only way back in if the phone is lost.
- [ ] Where possible, have a second owner account, so one lost phone can't lock the company out of admin settings.
- [ ] If an owner loses the phone **and** the recovery codes: whoever runs the server can reset their two-factor after confirming who they are (a call-back, ideally confirmed by the other owner). The owner then signs in with their password and sets up a new authenticator. Steps are in `backend/README.md`, "Support: reset a user's two-factor".
- [ ] At deployment, the server needs its own `AUTH_MFA_KEY` secret (a long random value, different from the other keys). Changing it later forces every admin to set up two-factor again.

## Stripe (payments): needed for sign-up and billing

Decisions: [BILLING.md](BILLING.md) (7-day trial with a card, $100/month, $500 for 6 months, $1,000 for a year, optional USDC stablecoins).

- [ ] Create a Stripe account for the business and complete its business verification (Stripe asks for the business details and a bank account for payouts; that information goes to Stripe only).
- [ ] Turn on two-factor login for the Stripe account.
- [ ] Stay in **test mode** for now. Copy the **test-mode** publishable key (`pk_test_…`) and secret key (`sk_test_…`) into the server settings when the billing code is ready to try. The setting names will be listed here when that code lands.
- [ ] Later, when billing code exists: the webhook signing secret (`whsec_…`) also goes into the server settings, the same way.
- [ ] Optional: to accept USDC stablecoins, enable stablecoin payments in the Stripe Dashboard's payment-methods settings. Recurring stablecoin subscriptions need a separate access request to Stripe. Cards stay the default either way.
- [ ] **Do not** add live keys (`pk_live_…` / `sk_live_…`) until you've decided to start charging real customers.

## Email (password and PIN resets, renewal reminders)

Plan: a transactional email service on its free tier (for example Resend; about 3,000 emails a month free).

- [ ] Create the account with a business email address and turn on two-factor login.
- [ ] Add and verify the company's sending domain (the service shows DNS records to add at your domain registrar). Email from a verified domain lands in inboxes instead of spam.
- [ ] Create an API key limited to sending, and put it in the server settings when the email code is ready.

## Text messages (later)

There's no free US texting service, but it costs about a penny per text plus a small one-time carrier registration. Recovery starts email-only; texting gets added once there are paying customers.

- [ ] When it's time: open an account (for example Twilio or Telnyx), register the business for US business texting (10DLC), and put the API credentials in the server settings.

## What the software collects from your users (not from you)

When a manager, owner or dispatcher account is created, the app asks for that person's **cell number and email** and confirms both with a code. Password and PIN resets go only to those confirmed contacts, and **the PIN itself is never sent**.

## Where things stand

| Service | Owner action | Status |
|---|---|---|
| Stripe | Open account, test-mode keys | Waiting on owner; billing code not built yet |
| Email | Open account, verify domain, sending key | Waiting on owner; recovery code not built yet |
| Texting | Later | Not started |

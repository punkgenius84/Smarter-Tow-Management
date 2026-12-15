# Account email: password reset, PIN recovery, security notices (plan)

**Status:** **Phase A (password reset, mail layer, outbox) implemented on branch `feat/pin-recovery-email` (PR #101), and Phase B (email verification, PIN changes needing password plus emailed code, all security notices) on branch `feat/pin-email-code` (stacked on #101); both await ChatGPT's review.** Phase B needed no new migration: `account_tokens` and `email_verified_at` from Phase A already cover it. Plan revised with the owner's decisions and Claude's review findings (H1-H2, M1-M5, L1-L4 on PR #39).

**Second deliberate change, §3 (for review):** with mail off, an emailed code can't be sent, so setting a PIN still needs only the password, as before Phase B. The code becomes required the moment a real mail provider is configured, and the audit row records `via`. Requiring it with mail off would leave no way to set a PIN on the Azure PoC or in development.

**One deliberate change from §1 (for review):** a strict environment with `MAIL_PROVIDER` unset or `disabled` still starts, with email recovery simply off. Refusing to start would break the existing Azure PoC, which has no mail settings. `console` and `memory` are refused there, and `resend` must be fully configured.

**Owner decisions (2026-11-30):**
- the secret's name is **`RESEND_API_KEY`** (confirmed);
- the sending domain is **verified in Resend**;
- **hosting is not decided yet**;
- PIN recovery uses **the most secure option: account password AND an emailed code**.

## 0. Where things stand (checked, not assumed)

- **No deployment exists yet.** The repo's only workflow is `ci.yml` (tests), which uses no secrets. The only container file is `docker-compose.yml`, a local development database. There's no hosting config, deploy job or runtime secret wiring.
- **A GitHub Actions repository secret doesn't reach the app.** It's only available to GitHub workflow jobs. The running API reads its configuration from its own server's environment, which doesn't exist yet. Email isn't "configured" until a host exists and the key is set there (§6).
- **The secret's name is `RESEND_API_KEY`** (confirmed by the owner). Its value is never read or requested by Claude.
- **Resend's test sender only reaches the account owner.** `onboarding@resend.dev` delivers only to the email address of the Resend account itself; sending to anyone else is refused (403). Real recovery emails need the owner's own domain verified in Resend, with `RESEND_FROM_EMAIL` on that domain. **The owner has verified a domain**; the exact from-address is set as `RESEND_FROM_EMAIL` at deployment.
- **Today's recovery paths:**
  - password: none; an operator can only reset two-factor (#37), not passwords;
  - PIN: set a new one with the account password, or an owner revokes it;
  - two-factor: recovery codes, or the operator reset.
- **Emails aren't marked as verified anywhere.** `users` has an `email` but no "verified" flag. The SECURITY.md §5.1 requirement says PIN recovery codes go to a **verified** email.

## 1. Mail layer (all phases)

- **`app/mail.py`:** a small `Mailer` interface, `send(to, subject, text, html=None, idempotency_key)`, with three implementations:
  - **`ResendMailer`:** one HTTPS POST to Resend's API with a short timeout (5 s connect, 10 s total), `Authorization: Bearer` from `RESEND_API_KEY`, and an `Idempotency-Key` per message.
  - **`ConsoleMailer`:** local development only. It logs the recipient and subject, and replaces links and codes with `[redacted]` unless `MAIL_DEV_SHOW_LINKS=1` is set on a developer machine.
  - **`MemoryMailer`:** tests only; captures an outbox.
- **Selection:** `MAIL_PROVIDER=resend|console|memory`.
- **Fail closed in production:** the app refuses to start unless `MAIL_PROVIDER=resend` and `RESEND_API_KEY`, `RESEND_FROM_EMAIL` and `APP_BASE_URL` (https) are all set, **and `APP_BASE_URL` is one of `TRUSTED_ORIGINS`** (M2). This matches the existing guard for the auth keys.
- **Links are built only from `APP_BASE_URL`, never from the request's `Host` or `X-Forwarded-Host`** (M2: host-header poisoning of reset links).
- **The key never reaches logs:** requests, exceptions and logs never include the `Authorization` header. httpx errors are wrapped so only the HTTP status and Resend's error *type* survive. Resend's idempotency header name is confirmed against its docs when implementing (L2).
- **Delivery failures never change the user-facing answer** (that would reveal whether an account exists). They're logged without links or tokens, and audited as `mail.delivery_failed` with the message type and an internal id.
- **Security notices go through an outbox (M3):** a `pending_notifications` row is written **in the same transaction** as the change it reports, by the API or by an operator CLI. A sender loop in the API process delivers it (`SELECT … FOR UPDATE SKIP LOCKED`, bounded retries with backoff, then `failed` plus an audit row). So the #37 operator CLI never needs the Resend key, and a crash after commit can't lose a notice.
- **Transactional links and codes** (reset, verify, PIN code) are sent directly from a background task: one attempt with a timeout, since the user can simply ask again.
- **Dependency:** `httpx` moves from dev-only to a runtime dependency (it's already used by the tests).
- **Content:** plain text plus simple HTML, no tracking pixels, and no secrets beyond the one link or code that message exists to deliver.

## 2. Phase A: password reset

**Endpoints:** new routes under `/api/v1/auth/password-reset`, using the pre-auth CSRF pattern from login.

1. **`POST /request {email}`** always returns **202** with the same body: "If that address has an account, we've sent a link."
   - **The response path does only:** the CSRF/Origin checks, the per-email and per-IP `rate_limits.hit` (the per-email limit is charged **before** any user lookup), and enqueueing a background task. **User lookup, token creation and the send all happen in that background task**, so response timing can't reveal whether the account exists (M1).
   - For an active user the task creates a token: 32 random bytes, URL-safe. **Only its SHA-256 hash is stored**, in a new `account_tokens` table (§5). Plain SHA-256 is enough here because the token has 256 bits. It's purpose-bound to `password_reset`, expires in **30 minutes**, and is single-use. Issuing a new one revokes older unused ones. Anyone could spam requests to cancel a victim's pending link, but the 3/hour per-email limit bounds that (L1).
   - The email link is `APP_BASE_URL/reset-password#token=…`. Putting the token after `#` keeps it out of server logs and `Referer` headers.
   - **Enumeration:** identical status, body and headers whether the account exists or not. The send happens after the response (a background task), so timing doesn't depend on it. Unknown and inactive accounts get the same dummy work.
   - **Rate limits** (the shared limiter): 3 requests per hour per email (HMAC-keyed, counted whether or not the account exists), 20 per hour per client IP. Over the limit, the answer is still the same 202, and the email is simply not sent, so the limit can't be used to probe either. The per-IP limit only works behind a proxy if `FORWARDED_ALLOW_IPS` names that proxy, the same requirement as #33 (M5).
2. **`POST /complete {token, new_password}`:**
   - **Consumed atomically (H1)** in one statement: `UPDATE account_tokens SET used_at = now() WHERE token_hash = :h AND purpose = 'password_reset' AND used_at IS NULL AND expires_at > now() RETURNING user_id`. The password change happens in the same transaction. Zero rows, or an inactive user, gives one generic error. Two parallel requests with one link: exactly one succeeds.
   - Limited to 10 attempts per 15 minutes per IP.
   - The new password follows the bootstrap policy (12+ characters, at most 1,024 bytes, not the email).
   - **In one transaction:** set the Argon2 hash, mark the token used, **revoke every session** of the user, clear the trusted-device binding, **clear that email's `account` and `account_ip` login-throttle rows** (as a successful login does; the per-IP row stays) (M4), and audit `auth.password_reset`.
   - **It never bypasses two-factor:** enrolled users still need their authenticator at the next sign-in.
   - **Notification:** "Your password was changed" goes to the account email.
   - **Verification side effect:** completing a reset proves control of the inbox, so it sets `email_verified_at` (§4).
3. **Frontend** (ChatGPT, Step 6B follow-up): "Forgot password?" on sign-in, a request page, and a `/reset-password` page that reads the fragment, clears it with `history.replaceState`, and never puts it in a query string, log or analytics (L3).

## 3. Phase B: PIN recovery and security notices

**PIN recovery** (SECURITY.md §5.1: a one-time code to a verified email, never the PIN itself). **Owner decision: the most secure option, which needs the account password *and* an emailed code.**

- **`POST /api/v1/companies/{id}/me/approval-pin/recovery`:** a signed-in member with `pricing.price_change.approve` and a **verified** email gets an 8-digit code by email.
  - Admins need their two-factor-verified session, as for every company route.
  - The code is stored with a **keyed hash** (HMAC-SHA256 under an HKDF-derived server key, new label `stm/pin-reset-code/v1`, the same construction as `mfa._recovery_hash`), **not plain SHA-256**. An 8-digit code has only 10⁸ values, so a leaked table must not reveal it (H2).
  - It's bound to the **user and the membership**, expires in **10 minutes**, and allows **5 tries**.
  - Requests are limited to 3 per hour per membership.
  - A new request burns any older unused code for that membership.
- **Setting a PIN after launch** (`PUT /me/approval-pin`) requires **both**: `{pin, current_password, email_code}`.
  - The password check uses the shared `reauth` budget.
  - The code is **consumed atomically**: `UPDATE … SET attempts = attempts + 1 WHERE … AND used_at IS NULL AND expires_at > now() AND attempts < max_attempts RETURNING …`. The code is compared only on a returned row, and a match sets `used_at` in the same transaction (H1).
  - On success it replaces the PIN, burns the code, audits `pricing.approval_pin_changed` (with `via: email_code`), and queues a notice.
- **First-time PIN setup** uses the same rule. The email must be verified first, so an owner on first sign-in verifies email, then enrolls two-factor, then sets a PIN.
- **An owner revoking someone's PIN** (`company.members.manage`) stays as it is, with a notice to the holder.
- **Why both:** a stolen session plus a guessed or reused password isn't enough without the inbox, and inbox access alone isn't enough without the password.

**Security notices.** These are best-effort: a failed send never blocks or rolls back the change, and is audited. They go to the account holder when:
- a password is changed or reset;
- a PIN is set, changed, recovered or **revoked by an owner** (who revoked it, and when);
- two-factor is turned on or off, recovery codes are regenerated, or an **operator reset** happens (#37's CLI);
- (later) a sign-in comes from a new device.

Each notice says what happened and when, says "if this wasn't you, contact your company owner", and contains no links that act on the account. All notices go through the outbox in §1, written in the same transaction as the change.

## 4. Verified email

- **New column:** `users.email_verified_at` (nullable).
- **Set** when a password reset completes, or through `POST /api/v1/auth/email/verify-request` (signed in) → an emailed link (`account_tokens`, purpose `email_verify`, 24 hours) → `POST /auth/email/verify {token}`.
- **The first-owner bootstrap** leaves it null. The owner verifies on first sign-in, alongside two-factor setup. The UI shows one banner covering **both** "verify your email" and "set up two-factor" until both are done (L4).
- **PIN recovery needs a verified email.** Password reset doesn't, because the reset link itself proves inbox control.
- **Changing an email address** isn't in this plan; there's no email-change flow today. When one is added, it must re-verify and notify the old address.

## 5. Data model (one migration per phase)

- **`account_tokens`:**
  - `id`, `user_id` (FK), `membership_id` (nullable, for `pin_reset`);
  - `purpose` (check: `password_reset` | `email_verify` | `pin_reset`);
  - `token_hash` (unique, SHA-256 hex);
  - `created_at`, `expires_at`, `used_at`, `attempts`, `max_attempts`;
  - `requested_ip_hash` (HMAC, for abuse review).
  - **Hashing:** `token_hash` is SHA-256 for 256-bit link tokens, and HMAC for `pin_reset` codes (H2).
  - Expired rows are purged the same way limiter rows are.
- **`pending_notifications`** (M3): `id`, `user_id`, `kind`, `payload` (non-secret facts only: what, when, by whom), `status` (`pending` | `sent` | `failed`), `attempts`, `next_attempt_at`, `created_at`, `sent_at`, `last_error_type`.
- **`users.email_verified_at`.**
- Nothing new is append-only, and the audit trail stays in `audit_events`.

## 6. What the owner needs to do (before email works anywhere but locally)

1. ~~Confirm the secret's name~~: **done, `RESEND_API_KEY`.**
2. ~~Verify a sending domain in Resend~~: **done.** Choose the from-address on that domain, e.g. `no-reply@yourdomain.com`; that becomes `RESEND_FROM_EMAIL` at deployment.
3. **Decide where production will run** (pending). Then put `RESEND_API_KEY` into **that host's** secret settings, alongside the existing `AUTH_*` keys and `AUTH_MFA_KEY`. The GitHub repository secret only helps if a deploy workflow passes it along; there isn't one yet. Deployment is a separate decision and task.
4. **Set `APP_BASE_URL`** to the real https address of the app (used in links; it must also be in `TRUSTED_ORIGINS`), and `MAIL_PROVIDER=resend`. Behind a proxy, also set `FORWARDED_ALLOW_IPS` to that proxy (M5).
5. **Rotation:** if the key is ever pasted anywhere public, revoke it in Resend and issue a new one.

## 7. Tests (each phase)

- **Token lifecycle:** expiry; single use (replay refused); **parallel use of one link or code, barrier-started: exactly one succeeds** (H1); **PIN codes stored with a keyed hash, so a plain SHA-256 of the code doesn't match the stored value** (H2); a newer request revokes older tokens; wrong purpose refused; a token for user A never works for user B; tokens stored only as hashes (the raw token never appears in the DB, logs or audit).
- **Enumeration:** identical status, body and headers for existing, unknown, inactive and rate-limited addresses. **No user lookup or token write on the response path** (M1); checked with a slow mailer and a query-count probe.
- **Links:** a poisoned `Host` or `X-Forwarded-Host` never changes the link (M2); production refuses an `APP_BASE_URL` outside `TRUSTED_ORIGINS`.
- **Outbox:** a notice row commits with its change, and a rolled-back change leaves none; delivery retries, then fails with an audit row; the operator CLI queues a notice without any mail key (M3).
- **After reset:** login-throttle rows are cleared for the account, not the IP (M4).
- **Rate limits:** per-email and per-IP budgets, including parallel bursts (the #33 pattern), plus the attempt limits on completion and PIN codes.
- **Session effects:** a password reset revokes every session; two-factor is still required afterwards.
- **Delivery failures:** a mailer that times out or returns 4xx/5xx → same user-facing response, an audit row, nothing leaked; a security notice failing never rolls back the change.
- **Configuration guard:** production refuses to start without provider, key, sender and https base URL.
- **PIN changes:** need **both** the password and an email code (either alone is refused); a verified email is required; code expiry, attempt cap, and user and membership binding; the old PIN stops working; the PIN never appears in any email or log.
- **The Resend client:** request shape and headers (key never logged), an idempotency key per message, timeouts. Tested against a stub. **No test sends real email.**
- **Mutation checks** on every guard, as in previous PRs.

## 8. Delivery plan

- **PR A (Claude):** mail layer and config guard, `account_tokens` and `email_verified_at` migration, password reset, password-changed notice, docs. Frontend pages: ChatGPT.
- **PR A** also adds the `pending_notifications` outbox and its sender loop, since the password-changed notice is its first user.
- **PR B (Claude):** email verification, PIN changes needing password plus email code, all security notices, including the #37 CLI queuing its notice through the outbox. Frontend: ChatGPT.
- **Out of scope:**
  - SMS (later);
  - changing an email address;
  - self-service sign-up and billing (deferred);
  - the deployment itself (separate decision).

**Owner questions:** (1) the secret name, (2) the sending domain and (3) the PIN rule are **answered**. (4) **Hosting is still open**; email stays off (fail-closed) until a host exists and is configured.

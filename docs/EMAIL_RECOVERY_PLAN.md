# Account email: password reset, PIN recovery, security notices (plan)

**Status:** proposal for review by the owner and ChatGPT. **Nothing is implemented yet.** Requested by ChatGPT on PR #37 (2026-11-30) after the owner sent a successful Resend test email.

## 0. Where things stand (checked, not assumed)

- **No deployment exists yet.** The repo's only workflow is `ci.yml` (tests), which uses no secrets. The only container file is `docker-compose.yml`, a local development database. There's no hosting config, deploy job or runtime secret wiring.
- **A GitHub Actions repository secret doesn't reach the app.** It's only available to GitHub workflow jobs. The running API reads its configuration from its own server's environment, which doesn't exist yet. Email isn't "configured" until a host exists and the key is set there (§6).
- **The secret's name is unconfirmed.** GitHub's secrets settings aren't readable from Claude's session (by design, and Claude won't ask for the value). This plan assumes `RESEND_API_KEY`, pending the owner's confirmation.
- **Resend's test sender only reaches the account owner.** `onboarding@resend.dev` delivers only to the email address of the Resend account itself; sending to anyone else is refused (403). Real recovery emails need the owner's own domain verified in Resend, with `RESEND_FROM_EMAIL` on that domain.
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
- **Fail closed in production:** the app refuses to start unless `MAIL_PROVIDER=resend` and `RESEND_API_KEY`, `RESEND_FROM_EMAIL` and `APP_BASE_URL` (https) are all set. This matches the existing guard for the auth keys.
- **Delivery failures never change the user-facing answer** (that would reveal whether an account exists). They're logged without links or tokens, and audited as `mail.delivery_failed` with the message type and an internal id.
- **No retry queue in phase 1:** one attempt with a timeout. A durable outbox with retries can come later if delivery problems show up.
- **Dependency:** `httpx` moves from dev-only to a runtime dependency (it's already used by the tests).
- **Content:** plain text plus simple HTML, no tracking pixels, and no secrets beyond the one link or code that message exists to deliver.

## 2. Phase A: password reset

**Endpoints:** new routes under `/api/v1/auth/password-reset`, using the pre-auth CSRF pattern from login.

1. **`POST /request {email}`** always returns **202** with the same body: "If that address has an account, we've sent a link."
   - For an active user it creates a token: 32 random bytes, URL-safe. **Only its SHA-256 hash is stored**, in a new `account_tokens` table (§5). It's purpose-bound to `password_reset`, expires in **30 minutes**, and is single-use. Issuing a new one revokes older unused ones.
   - The email link is `APP_BASE_URL/reset-password#token=…`. Putting the token after `#` keeps it out of server logs and `Referer` headers.
   - **Enumeration:** identical status, body and headers whether the account exists or not. The send happens after the response (a background task), so timing doesn't depend on it. Unknown and inactive accounts get the same dummy work.
   - **Rate limits** (the shared limiter): 3 requests per hour per email (HMAC-keyed, counted whether or not the account exists), 20 per hour per client IP. Over the limit, the answer is still the same 202, and the email is simply not sent, so the limit can't be used to probe either.
2. **`POST /complete {token, new_password}`:**
   - The token must exist (by hash), match the purpose, be unexpired and unused, and belong to an active user. One generic error covers every failure.
   - Limited to 10 attempts per 15 minutes per IP.
   - The new password follows the bootstrap policy (12+ characters, at most 1,024 bytes, not the email).
   - **In one transaction:** set the Argon2 hash, mark the token used, **revoke every session** of the user, clear the trusted-device binding, and audit `auth.password_reset`.
   - **It never bypasses two-factor:** enrolled users still need their authenticator at the next sign-in.
   - **Notification:** "Your password was changed" goes to the account email.
   - **Verification side effect:** completing a reset proves control of the inbox, so it sets `email_verified_at` (§4).
3. **Frontend** (ChatGPT, Step 6B follow-up): "Forgot password?" on sign-in, a request page, and a `/reset-password` page that reads the fragment, never sends it as a query parameter, and clears it from the address bar.

## 3. Phase B: PIN recovery and security notices

**PIN recovery** (SECURITY.md §5.1: a one-time code to a verified email, never the PIN itself):
- **`POST /api/v1/companies/{id}/me/approval-pin/recovery`:** a signed-in member with `pricing.price_change.approve` and a **verified** email gets an 8-digit code by email.
  - Stored hashed in `account_tokens` with purpose `pin_reset`, bound to that **membership**.
  - Expires in **10 minutes**; at most **5 wrong tries**, then the code is dead.
  - Requests are limited to 3 per hour.
- **`PUT /me/approval-pin`** gains a second way in: `{pin, email_code}` as an alternative to `{pin, current_password}`. A correct code replaces the PIN, burns the code and audits `pricing.approval_pin_recovered`.
- **⚖️ Owner decision:** someone who knows the account password can already change the PIN, so email recovery mainly helps people who would rather not retype the password. A stricter option is to require **both** the password **and** the email code for any PIN change after launch.
  - Recommendation: **code OR password** for now. That keeps today's behavior and adds the email path.
  - Switch to "both" if a stolen-password-only scenario worries you.

**Security notices.** These are best-effort: a failed send never blocks or rolls back the change, and is audited. They go to the account holder when:
- a password is changed or reset;
- a PIN is set, changed, recovered or **revoked by an owner** (who revoked it, and when);
- two-factor is turned on or off, recovery codes are regenerated, or an **operator reset** happens (#37's CLI);
- (later) a sign-in comes from a new device.

Each notice says what happened and when, says "if this wasn't you, contact your company owner", and contains no links that act on the account.

## 4. Verified email

- **New column:** `users.email_verified_at` (nullable).
- **Set** when a password reset completes, or through `POST /api/v1/auth/email/verify-request` (signed in) → an emailed link (`account_tokens`, purpose `email_verify`, 24 hours) → `POST /auth/email/verify {token}`.
- **The first-owner bootstrap** leaves it null. The owner verifies on first sign-in, alongside two-factor setup. The UI shows a banner until it's done.
- **PIN recovery needs a verified email.** Password reset doesn't, because the reset link itself proves inbox control.
- **Changing an email address** isn't in this plan; there's no email-change flow today. When one is added, it must re-verify and notify the old address.

## 5. Data model (one migration per phase)

- **`account_tokens`:**
  - `id`, `user_id` (FK), `membership_id` (nullable, for `pin_reset`);
  - `purpose` (check: `password_reset` | `email_verify` | `pin_reset`);
  - `token_hash` (unique, SHA-256 hex);
  - `created_at`, `expires_at`, `used_at`, `attempts`, `max_attempts`;
  - `requested_ip_hash` (HMAC, for abuse review).
  - Expired rows are purged the same way limiter rows are.
- **`users.email_verified_at`.**
- Nothing new is append-only, and the audit trail stays in `audit_events`.

## 6. What the owner needs to do (before email works anywhere but locally)

1. **Confirm the secret's name** (`RESEND_API_KEY`?).
2. **Verify a sending domain in Resend** (DNS records at your registrar), and choose the from-address, e.g. `no-reply@yourdomain.com`. That becomes `RESEND_FROM_EMAIL`.
3. **Decide where production will run.** Then put `RESEND_API_KEY` into **that host's** secret settings, alongside the existing `AUTH_*` keys and `AUTH_MFA_KEY`. The GitHub repository secret only helps if a deploy workflow passes it along; there isn't one yet. Deployment is a separate decision and task.
4. **Set `APP_BASE_URL`** to the real https address of the app (used in links), and `MAIL_PROVIDER=resend`.
5. **Rotation:** if the key is ever pasted anywhere public, revoke it in Resend and issue a new one.

## 7. Tests (each phase)

- **Token lifecycle:** expiry; single use (replay refused); a newer request revokes older tokens; wrong purpose refused; a token for user A never works for user B; tokens stored only as hashes (the raw token never appears in the DB, logs or audit).
- **Enumeration:** identical status, body and headers for existing, unknown, inactive and rate-limited addresses. The send happens off the response path; checked by asserting the response doesn't wait on a slow mailer stub.
- **Rate limits:** per-email and per-IP budgets, including parallel bursts (the #33 pattern), plus the attempt limits on completion and PIN codes.
- **Session effects:** a password reset revokes every session; two-factor is still required afterwards.
- **Delivery failures:** a mailer that times out or returns 4xx/5xx → same user-facing response, an audit row, nothing leaked; a security notice failing never rolls back the change.
- **Configuration guard:** production refuses to start without provider, key, sender and https base URL.
- **PIN recovery:** needs a verified email; code expiry, attempt cap and membership binding; the old PIN stops working; the PIN never appears in any email or log.
- **The Resend client:** request shape and headers (key never logged), an idempotency key per message, timeouts. Tested against a stub. **No test sends real email.**
- **Mutation checks** on every guard, as in previous PRs.

## 8. Delivery plan

- **PR A (Claude):** mail layer and config guard, `account_tokens` and `email_verified_at` migration, password reset, password-changed notice, docs. Frontend pages: ChatGPT.
- **PR B (Claude):** email verification, PIN recovery (per the owner's decision in §3), all security notices, including wiring the #37 CLI's notice. Frontend: ChatGPT.
- **Out of scope:**
  - SMS (later);
  - changing an email address;
  - self-service sign-up and billing (deferred);
  - the deployment itself (separate decision).

**Questions for the owner:** (1) the secret's name; (2) the sending domain; (3) the §3 PIN choice ("code OR password" recommended); (4) where to host.

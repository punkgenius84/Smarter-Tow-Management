# Security review, December 2026

**Scope:** the code on `main` at `7ef5af7` (after PR #97), plus this PR. Reviewer: Claude, for
the owner, with ChatGPT asked to cross-review. This is an internal review, not the
independent review that [SECURITY.md](SECURITY.md) §10 still asks for before production.

**Summary as of 2026-12-15 (PR #100; the review hasn't been rerun since):** the controls that SECURITY.md requires and that exist in code hold up. This PR
fixes four things: runtime and development dependencies with known vulnerabilities, API
responses that could be cached or framed, no dependency or secret scanning in CI, and no
repeatable backup restore check. What remains open needs a hosting choice, an email
provider (PIN recovery and password reset, next PRs) or an owner decision; it is listed in §7.

## Since this review (updated 2026-12-27, `main` @ `4c7ce3c`)

The summary above and the numbered sections below are the review as written on 2026-12-15 and haven't been rerun. The email items the summary calls "next PRs" have since been built (see the table). In that text, "this PR" means #100 and the counts are from that day. This section lists what has merged since that changes an answer. It isn't a new review.

**Closed since then**

| Was open | Now |
| --- | --- |
| Password reset, PIN recovery and PIN-change notices by email (§2, §5 and §7) | Built: #101, #103 and #117. Mail is off until a host configures it. |
| Location retention (part of §4) | Points older than 30 days are deleted every 6 hours while the web app runs (#127). An alert on a failed pass still needs a host. |

**Hardened since then:** a size cap on every request body, a separate connection pool for rate limits, stricter names and sign-in emails, and API docs off in staging and production (#126, #127). Money amounts at impound release are hidden from people without `payments.view` (#120, #122, #127).

**New since then, so not covered by the review below.** Each was looked at in its own pull request, not as part of this review, and the independent review should include them:

- **A public endpoint with no sign-in:** website tow requests (#129, #131). A company key in a header, per-address and per-company limits, a honeypot, a 16 KiB body cap and an origin check; it can only add to a review queue. See `WEB_REQUESTS.md`.
- **Outbound calls:** email through Resend (#101), routes (#109) and address lookup (#110). §8 below says there are none. Resend, routing and the Census lookup use fixed `https` addresses; only an operator setting (`GEOCODER_URL`, `https` only) can change the Nominatim host. Address lookup and routing send a call's addresses to the chosen provider, which the privacy notice needs to say.
- **File imports:** CSV and Excel customer and call imports (#112, #113), which parse files a user uploads.
- **Permissions:** billing can read every call (#124), and there are Manager and Impound release roles (#125).
- **An export file:** the QuickBooks download (#130) takes invoice and payment data out of the app; each export is audited.

**Scans:** the CI scan job passed on `4c7ce3c` on 2026-12-25. One Python advisory is skipped by date: `CVE-2026-137940` in Pillow 13.0.0, which had no fixed release, until 2027-01-24 (#128, `scripts/audit-ignores.txt`). The secret-scan baseline was regenerated in #115 after seven made-up test values were checked.

**Still open:** everything in §7 except the email items. That includes alerting, log shipping, HSTS and the web app's own CSP, retention and privacy notices, an independent review, and a restore drill on the real provider.

## 1. How this was checked

| Check | Tool | Result |
| --- | --- | --- |
| Python dependencies (runtime and dev locks) | `pip-audit 2.10.1` | 5 advisories before, 0 after (§2) |
| Frontend dependencies | `npm audit` | 6 advisories before, 0 after (§2) |
| Secrets in tracked files | `detect-secrets 1.5.0`, lockfiles excluded | 66 findings, all reviewed as non-secrets (§3) |
| Secrets in git history | pattern search of every commit for AWS, GitHub, Stripe, Resend, Azure keys, private keys and JWTs | none; only doc text mentioning the `sk_live_` prefix |
| Python static analysis | `bandit 1.9.4` on `backend/app` | 2 low, 0 medium or high (§3) |
| Threat model against SECURITY.md §1–§9 | code reading and existing tests | §4 |
| Backup restore | `scripts/restore_drill.py` on a seeded scratch database | pass (§5) |

## 2. Findings fixed in this PR

| # | Finding | Severity | Fix |
| --- | --- | --- | --- |
| F1 | `cryptography` 46.0.7 in the **runtime** lock: PYSEC-2026-3552 (fixed in 50.0.0), PYSEC-2026-3553 and -3554 (fixed in 49.0.0), GHSA-537c-gmf6-5ccf (bundled OpenSSL, fixed in 48.0.1) | High (runtime library behind password hashing and TLS) | `cryptography>=50,<51`; locks now pin 50.0.2. Full backend suite passes. |
| F2 | `pytest` 8.4.2 in the dev lock: PYSEC-2026-1845 (fixed in 9.0.3) | Low (test tooling only) | `pytest>=9.0.3,<10`; lock pins 9.2.0. |
| F3 | Frontend test tooling: `vitest` 2.x (critical GHSA-5xrq-8626-4rwp), `tinypool`, a nested old `vite`, `@vitest/mocker`, `esbuild` | Medium (developer machines and CI only; none of it ships in `dist/`) | `vitest` 4.1.12. One test file retyped for vitest 4's mock types. 268 tests pass, typecheck and build pass. |
| F4 | API responses had no `Cache-Control: no-store` (only the probes and attachments did), no `nosniff`, and no anti-framing header. Responses hold customer names, addresses and prices, so a shared or back-button cache could keep them. | Medium | `app/security_headers.py`: every `/api/` response gets `no-store`, `nosniff`, `X-Frame-Options: DENY`, `frame-ancestors 'none'` CSP, `no-referrer` and `same-origin` resource policy. A route that sets its own (attachment downloads) keeps it. It is the outermost layer, so 500 and 503 bodies get them too. Tests in `tests/test_security_headers.py`. |
| F5 | SECURITY.md §8 says to scan dependencies in CI; nothing did, and nothing scanned for committed secrets. | Medium (process) | New CI job **Dependency and secret scans**: `pip-audit --strict` on both locks, `npm audit`, and `scripts/check-secrets.py` (fails only on a value that isn't in the reviewed `.secrets.baseline`, so moving a known test value to another line doesn't turn CI red). |
| F6 | No repeatable proof that a backup restores (SECURITY.md §10, RELIABILITY.md §7.1). | Medium (process) | `scripts/restore_drill.py`, now also a CI step after the backend tests (§5). |
| F7 | `bandit` B101: an `assert` guarded the invoice lookup when voiding a payment; `python -O` strips asserts. | Low | Explicit check that raises. No behavior change in normal runs. |

A new CVE in any pinned package will now turn the scan job red on the next push. That is
on purpose: it is the "dependency scans pass" release gate. Fix by bumping the package.

## 3. Reviewed and accepted

- **detect-secrets findings (66):** the documented development database password
  `local_dev_only_change_me` (`db.py`, `alembic.ini`, `config_check.py`; staging and
  production refuse to start with it), CI-only passwords in `ci.yml` and the dev container,
  Bicep secret *reference names* (not values), test fixture passwords, the MFA recovery-code
  alphabet, and README placeholders. All are in `.secrets.baseline`. Regenerate it only after
  a person has checked a new finding.
- **bandit B105** (`config_check.py`): the same development password, named there precisely
  so production can refuse it.
- **SQL built with f-strings** (`db_roles.py`, `readiness.py`): role and database names go
  through `_ident` quoting and come from operator configuration, never from a request; the
  timeout is a constant. Every request-path query uses bound parameters.

## 4. Threat model review (SECURITY.md §1–§9)

| Area | In place (evidence) | Gap |
| --- | --- | --- |
| §2 Authentication | Argon2 via `pwdlib` (`auth.py`); a dummy hash keeps unknown-user timing equal; opaque server-side sessions in an HttpOnly, Secure, SameSite cookie; double-submit CSRF plus exact Origin check on writes; pre-auth CSRF on login; authenticator-app MFA enforced per request for company admins; login, PIN, password re-entry and per-user read/write budgets rate limited in PostgreSQL; sessions revoked on logout. | **Password reset and PIN recovery by email are not built** (EMAIL_RECOVERY_PLAN phases A and B). PIN recovery is the next PR. |
| §3 Authorization and tenancy | Company resolved from the path and an active membership on every request; `scope_to_company` on queries; composite tenant foreign keys in the schema; deny-by-default permission catalog; cross-tenant negative tests across modules; drivers get "not found" for jobs that aren't theirs. | Row-Level Security is still optional defense in depth (ADR-0007 Phase 2). |
| §4 Data protection | Secrets only from the environment, refused defaults in strict mode; access log keeps the path only, never the query string; redaction of emails, phone numbers, tokens and password-like text in all log lines (tests in `test_observability.py`); attachments sandboxed and `no-store`; now `no-store` on all API responses (F4). | HTTPS, encryption at rest and backup encryption depend on the host (undecided). Retention and privacy notices not written. |
| §5 Audit | Append-only audit and event tables: database triggers reject UPDATE and DELETE, and `db_roles grant` revokes UPDATE, DELETE and TRUNCATE from the runtime role; `db_roles check` refuses a privileged runtime role at startup. Price-approval PINs per SECURITY.md §5.1. | PIN-change notices need email (next PR). |
| §6 Payments | Recorded payments only; no card data stored; card-number-like keys and amounts checked (review of #97). | Processor integration on hold by owner's choice. |
| §7 Location and photos | GPS only while the driver's page is open; attachments private to the company. | Background GPS app on hold by owner's choice. |
| §8 Integrations and app security | Strict request schemas (`extra` forbidden, so no mass assignment); idempotency with request hashes; no outbound calls yet (no SSRF surface); now CI scanning (F5). | Each future integration (email, maps, payments) needs its own review. |
| §9 Operations | JSON logs with request IDs; probes; runbooks written. | **No log shipping, metrics or alerting** (needs a host). §6 below lists the alert rules to set up. |

## 5. Backup restore test

`scripts/restore_drill.py --admin-url postgresql://ADMIN@HOST/postgres --source-db NAME`
dumps the source with `pg_dump --format=custom`, restores it into a new scratch database
named and tagged with the run's ID, and checks, pass or fail: the restore finishes, the
migration head matches, every table's row count matches, per-company row counts match, and
the append-only triggers came back. It only ever drops the scratch database it created and
tagged, and never writes to the source.

**Drill run, 2026-12-15, local PostgreSQL 16:** a scratch database with Demo Towing and the
demo data (42 tables, 9 company groups, 33 triggers): all checks passed, dump plus restore
0.5 seconds. CI now repeats it on every push against the test database.

The checks are counts and structure, not a byte-for-byte or full schema and constraint
comparison: two databases with the same row counts and triggers could still differ in a
value or a constraint. The drill also needs `pg_dump` and `pg_restore` of the server's own
major version and refuses, before creating anything, when it can't find them.

What this does **not** prove yet: restoring a real provider backup or point-in-time copy into
a new instance, encrypted backup storage, or the timing targets in RELIABILITY.md §8 T3.
Those need the host. After a real restore, also run `python -m app.db_roles check` against the
restored database before pointing the app at it (RUNBOOKS.md §7.2).

## 6. Alert checks

There's no alerting service until hosting is chosen, so this checks that the signals exist
and are safe to ship. Every request writes one `stm.access` JSON line with `method`, `path`,
`status`, `duration_ms` and `request_id`, never the query string, body or cookies (tested).
A failed sign-in shows as a 401 on `/api/v1/auth/login` with no email in any log line (new
test in `test_auth.py`). Alert rules to create with the host, each routed to a phone:

| Alert | Rule on `stm.access` (and probes) | Why |
| --- | --- | --- |
| Sign-in attack | more than 20 `401` on `/api/v1/auth/login` in 5 minutes, or any burst of `429` there | password guessing; the app already throttles, this tells a person |
| Permission probing | more than 20 `403` or `404` under `/api/v1/companies/` from one session in 5 minutes | someone trying other companies' records |
| Server errors | any `500`, or more than 5% of requests in 5 minutes | bugs and leaks of failure state |
| Database down | `503` responses, or `/api/v1/ready` failing for 2 minutes | dispatch at risk (RELIABILITY.md F1–F3) |
| Site down | external uptime check of `/api/v1/health` fails twice | detection when everything else is down |

## 7. Still open (not fixed here)

- **PIN recovery and PIN-change notices by email**, then password reset: next PRs, using the
  owner's Resend account (the owner sets the key; none is in code).
- **Alerting, log shipping, HSTS and the web app's own CSP:** set at the front door and the
  monitoring service once hosting is chosen (DEPLOYMENT.md lists the headers).
- **Retention and privacy notices; independent security review:** before production.
- **Restore drill on the real provider:** with the host (§5).

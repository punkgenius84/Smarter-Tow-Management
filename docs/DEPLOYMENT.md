# Deployment Preparation (provider-neutral)

- **Status:** Phase 0 preparation (issue #57). **Nothing is deployed.** No staging or production environment exists, no host is chosen (ADR-0009), and no cloud resource has been created. This document describes the artifacts and the release procedure the repository supports today, and the infrastructure-as-code approach to use once the owner chooses a host.
- **Related:** `docs/RELIABILITY.md`, `docs/operations/RUNBOOKS.md`, `docs/OPERATIONS.md`, `docs/HOSTING_COMPARISON.md`, `docs/DECISIONS/ADR-0009-deployment-and-recovery-baseline.md`, ADR-0007 (database roles).

## 1. What is built and how it is verified

| Item | Where | Verified by |
| --- | --- | --- |
| Hash-locked backend dependencies | `backend/requirements.lock` (runtime), `backend/requirements-dev.lock` (tests/lint) | CI installs with `--require-hashes` and fails if either lock drifts from `pyproject.toml` |
| Frontend lockfile | `frontend/package-lock.json` | CI installs with `npm ci` |
| Backend container image | `backend/Dockerfile`, `backend/.dockerignore` | CI job **Container release rehearsal** builds it and runs the full release sequence below against a throwaway PostgreSQL |
| Configuration preflight | `python -m app.config_check [--for release\|web\|migrate]` (`backend/app/config_check.py`) | 66 unit/integration tests; CI runs it in the container, plus negative cases (incomplete config; missing migrator URL) |
| Post-deploy smoke test | `backend/scripts/smoke_test.py` (standard library only) | CI runs it against the started container |
| Release sequence (§3) | this document | CI container job; also rehearsed locally in a Python 3.12 environment matching the image (2026-12-02) |

**Not built:** infrastructure as code, staging, any cloud resource, secret manager integration, metrics, alerting, log shipping, a frontend hosting artifact other than `npm run build`'s `dist/`. See §5–§6.

## 2. Artifacts

### Backend image (`backend/Dockerfile`)

- Base `python:3.12-slim-bookworm` (build arg `PYTHON_IMAGE`). Pin it by digest when a registry is chosen.
- Multi-stage. Dependencies come only from `requirements.lock`, with `--require-hashes --no-deps --only-binary=:all:`, so the image never resolves or compiles packages at build time.
- Runs as UID/GID `10001` (not root). Application files are owned by root and read-only to the app user.
- Contains the app, `alembic.ini` and `migrations/`, so the **same image** runs migrations, grants, the preflight and the web server. One artifact per release.
- `APP_ENV=production` by default. Staging sets `APP_ENV=staging`; both are "strict" (§4).
- Default command: `uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --no-access-log --no-server-header`. The app writes its own JSON access log (`docs/OPERATIONS.md`), so uvicorn's is off.
- No `HEALTHCHECK`: the orchestrator probes `/api/v1/health` (liveness) and `/api/v1/ready` (readiness).
- `FORWARDED_ALLOW_IPS` must be set to the load balancer's address range so client IPs (used by login rate limits) are read from `X-Forwarded-For` only when it comes from the proxy. Never set it to `*`.

### Frontend

`npm ci && npm run build` produces static files in `frontend/dist/`. The front door that serves them sets the page headers the API can't: `Strict-Transport-Security: max-age=31536000; includeSubDomains`, a `Content-Security-Policy` of `default-src 'self'; img-src 'self' data: blob:; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'` (loosen only for a reviewed integration such as map tiles), `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. The API sets its own (`app/security_headers.py`). The app calls the API at the **same origin** (`/api/v1/...`) and relies on same-site session cookies, so the front door must serve the static files and route `/api/*` to the API on one hostname. A separate API domain would need CORS and cookie changes; don't do that without a design change.

## 3. Release contract

Every deploy to staging or production follows these steps in order. Each step is a separate run of the same image with different credentials. Any failure stops the release; the previous version keeps serving.

| Step | Command (in the image) | Runs as | Notes |
| --- | --- | --- | --- |
| 0. Bootstrap roles (once per environment) | `python -m app.db_roles bootstrap` | DB admin (`STM_DB_ADMIN_URL`) | Creates `stm_migrator` and `stm_app`. Admin credentials are used only here, then put away. |
| 1. Preflight | `python -m app.config_check` (checks the whole release environment) | no database | Rejects missing or unsafe settings, a missing migrator URL, and database users that aren't `STM_APP_ROLE` / `STM_MIGRATOR_ROLE` (which must differ). Prints problems, never values. `--for web` / `--for migrate` check one process's environment. |
| 2. Migrate | `alembic upgrade head` | migrator (`MIGRATION_DATABASE_URL`) | Expand-only migrations (RUNBOOKS §7.4). In strict mode this refuses to run without `MIGRATION_DATABASE_URL`. |
| 3. Grants and check | `python -m app.db_roles grant` then `python -m app.db_roles check` | migrator, then runtime | `check` fails if the runtime role can run DDL or owns objects. |
| 3b. New role permissions (only when a release adds them) | `python -m app.role_sync`, then `--apply` | runtime | Built-in roles are copied into each company once (ADR-0004). This lists the permissions the role templates gained since, per company and role, and with `--apply` adds them (additions only, built-in roles only, audited as `company.roles_synced`). |
| 4. Start web | image default command | runtime (`DATABASE_URL`) | Startup re-runs the preflight for the web process (`--for web`: no migrator URL needed) and the runtime-role check, and refuses to start if either fails. Give the web process only `DATABASE_URL`, never the migrator's or admin credentials. |
| 5. Gate traffic | orchestrator readiness probe | — | An instance gets traffic only once `/api/v1/ready` is `200` (database reachable, migration head matches). Rolling deploy: new instances in, old ones drained. |
| 6. Smoke test | `python scripts/smoke_test.py https://<host>` | anywhere with network access | 10 checks: probes, no-store, no Server header, request-ID handling, `401` on an unauthenticated call. Exit code 0 = pass. |

Rollback is redeploying the previous image tag and config (RUNBOOKS §7.4). Never run `alembic downgrade` in production.

## 4. Configuration reference

`APP_ENV` is one of `development`, `test`, `staging`, `production`; an unknown value stops the app. **Strict** environments (staging, production) never fall back to development defaults.

| Variable | Used by | Strict-mode rule |
| --- | --- | --- |
| `APP_ENV` | all | must be `staging` or `production` |
| `DATABASE_URL` | web, `db_roles check` | required; `postgresql+psycopg://` driver; not the development password; user must be `STM_APP_ROLE` |
| `MIGRATION_DATABASE_URL` | migrate, `db_roles grant` | required by the release and migrate preflights and by migrations; same rules; user must be `STM_MIGRATOR_ROLE`, a different user from `DATABASE_URL`'s. Not needed by the web process. |
| `STM_DB_ADMIN_URL`, `STM_MIGRATOR_PASSWORD`, `STM_APP_PASSWORD` | `db_roles bootstrap` only | never given to the web process |
| `STM_MIGRATOR_ROLE`, `STM_APP_ROLE` | `db_roles`, preflight | defaults `stm_migrator`, `stm_app`; must differ |
| `TRUSTED_ORIGINS` | web (CSRF origin check) | required; `https://` only; bare origins; no wildcards |
| `WEB_INTAKE_ALLOWED_ORIGINS` | web (website tow-request form) | optional; comma-separated `https://` origins of the company websites allowed to post from a browser; empty means server-side callers only (see `docs/WEB_REQUESTS.md`) |
| `MAIL_PROVIDER` | web (password and PIN recovery email) | `disabled` (default) or `resend`; `console`/`memory` refused |
| `RESEND_API_KEY`, `RESEND_FROM_EMAIL` | web, when `MAIL_PROVIDER=resend` | secret key from the host's secret store; sender on the verified domain |
| `APP_BASE_URL` | web, when `MAIL_PROVIDER=resend` | the web app's `https://` origin; must be one of `TRUSTED_ORIGINS` |
| `COOKIE_SECURE` | web | must be `true` |
| `AUTH_RATE_LIMIT_KEY`, `AUTH_CSRF_KEY`, `AUTH_MFA_KEY` | web | required; ≥32 characters; all three different. Rotating `AUTH_MFA_KEY` needs a re-encryption plan first (it encrypts stored TOTP secrets). |
| `SESSION_IDLE_MINUTES`, `SESSION_ABSOLUTE_HOURS` | web | 5–240 minutes; 1–24 hours |
| `DB_CONNECT_TIMEOUT` | all DB users | 1–60 seconds (default 5) |
| `LOG_LEVEL` | all | not `DEBUG` |
| `FORWARDED_ALLOW_IPS` | uvicorn | load balancer range; never `*` |

All secrets come from the host's secret manager at runtime. None go in the repository, the image, or CI logs. The values in the CI container job are throwaway test values for a database that exists only for that job.

## 5. Infrastructure as code (approach; nothing written yet)

**Decision deferred to host selection, deliberately.** Writing Terraform or Bicep before a host is chosen would mean guessing resource names, SKUs and network layout, and the result would look more real than it is. This repository contains no IaC files, and none should be added until the owner selects a host.

**Exception: the Azure proof of concept.** `infra/azure-poc/` holds Bicep for the owner-approved free-trial PoC only (`AZURE_POC.md`). It's a single-zone, synthetic-data test bed, not production infrastructure, and it doesn't select Azure as the host. Production IaC (RELIABILITY Phase 1) still follows the steps below once a host is chosen.

When a host is chosen:

1. **Tool:** OpenTofu/Terraform (works on every candidate host; state can live outside the hosting account) unless the owner prefers the host's native tool (Bicep on Azure). Pick one; don't mix.
2. **Layout:** `infra/modules/` (network, database, app, frontend/CDN, secrets, monitoring) and `infra/envs/{staging,production}/` with separate state, separate credentials, and separate subscriptions/accounts/projects where the host supports it.
3. **State:** remote, encrypted, locked, versioned; never committed. Access limited to the deploy identity and the owner.
4. **No secrets in IaC.** IaC creates the secret *containers*; values are set out of band with dual control.
5. **CI for IaC:** `fmt`/`validate`/lint and a security scanner (e.g. `tflint`, `checkov`) on every PR with no cloud credentials; `plan` against staging with read-only credentials; `apply` only by a human-approved workflow. Production `apply` requires owner approval.
6. **Deletion protection** on the database, backups and state from the first apply.
7. **Rebuild drill:** recreate staging from scratch from IaC plus a backup. This proves the Phase 1 region-loss path (RELIABILITY §5, F7).

## 6. Staging (planned; owner-gated)

Staging mirrors production's shape at the smallest size that still exercises the failure modes: two app instances in two zones, managed PostgreSQL 16 **with** the synchronous standby (otherwise failover drill T2 can't run), PITR, the same front door routing, its own secrets and its own account/subscription where possible. It holds synthetic data only, never production data.

**Checklist before the first staging deploy** (each item needs the owner's go-ahead where marked):

- [ ] Owner selects a host after reviewing `HOSTING_COMPARISON.md` **(owner)**
- [ ] Owner approves spend for staging **(owner)**
- [ ] IaC written for staging and reviewed (§5)
- [ ] Base image pinned by digest; registry chosen
- [ ] Secrets created in the secret manager with dual control **(owner)**
- [ ] Release contract (§3) wired into a deploy workflow with manual approval
- [ ] Liveness/readiness probes configured as in `OPERATIONS.md`
- [ ] `FORWARDED_ALLOW_IPS` set to the load balancer range
- [ ] External uptime check and alert to a phone
- [ ] Drills T1, T2, T3, T6, T8 run in staging and logged (RELIABILITY §8)

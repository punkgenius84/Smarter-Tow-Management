# Operations: Health Probes, Request IDs and Logs

- **Status:** Implemented in code and tested (issue #55). **Not deployed.** There is no production or staging environment yet, and hosting is undecided (ADR-0009).
- **Related:** `docs/RELIABILITY.md`, `docs/API.md`, `docs/operations/PAPER_DISPATCH_RUNBOOK.md`, `docs/operations/RUNBOOKS.md` (recovery runbooks), `docs/DEPLOYMENT.md` (image, release contract, configuration reference).

## Health probes

| Endpoint | Meaning | `200` | `503` | Touches the database |
| --- | --- | --- | --- | --- |
| `GET /api/v1/health` | **Liveness**: the process is serving | `{"status":"ok","service":...}` | never | No |
| `GET /api/v1/ready` | **Readiness**: the process can serve real traffic | `{"status":"ready","checks":{"database":"ok","migrations":"ok"}}` | `{"status":"not_ready","checks":{...}}` | Yes: one `SELECT version_num FROM alembic_version` with a 2 s statement timeout |

- Readiness fails closed when the database can't be reached (`"database": "unavailable"`), or when its Alembic head isn't the one the code expects (`"migrations": "mismatch"`). The expected head is `app.readiness.EXPECTED_MIGRATION_HEAD`, and a test keeps it equal to the migrations' head.
- Responses name the failing check only. They never include hosts, connection strings, error text, stack traces or tenant data. Both endpoints send `Cache-Control: no-store` and need no session or CSRF token.
- Database connections use a connect timeout (`DB_CONNECT_TIMEOUT`, default 5 s), so a probe can't hang on an unreachable host.

**How a future orchestrator should use them** (provider-neutral):

- Use **liveness** to restart a hung process: every 10–30 s, restart after about 3 failures. Never point liveness at `/ready`, or a database outage would restart every app instance in a loop.
- Use **readiness** to decide whether a load balancer sends traffic to an instance: every 5–15 s, remove after 2–3 failures, re-add after 1–2 successes. During a deploy, a new version that needs a migration stays out of rotation until the migration has run.
- Run migrations as a separate step before shifting traffic (expand → migrate → contract, RELIABILITY §7.4).

## Request IDs

- Every response carries `X-Request-ID`. An inbound `X-Request-ID` is kept only if it matches `^[A-Za-z0-9._-]{8,64}$` (a load balancer's trace ID, for example). Anything else is replaced with a random 32-hex ID, so an untrusted header can't inject content into logs.
- Unhandled errors return `500 {"detail":"Internal server error.","request_id":"..."}` with the same header. No exception text or stack trace reaches the client.
- When the database is unreachable (connection lost, connect refused or timed out, server shutting down or starting up, connection pool exhausted), the response is `503` with `Retry-After: 5` and the same generic shape, telling the client to retry with the same idempotency key (`app/db_errors.py`). The outcome of a write is unknown in that case, so a retry without the same key is never safe. Integrity, programming, serialization and statement-timeout errors stay `500`. The log line names only the error type.
- The web app shows `Reference: <id>` on server errors so a user can quote it. Support then searches the logs for that ID.

## Structured logs

- The `stm` logger writes **one JSON object per line** to stderr: `ts` (UTC), `level`, `logger`, `msg`, `request_id`, plus structured fields. The level comes from `LOG_LEVEL` (default `INFO`). JSON encoding escapes control characters, so a value can't start a fake log line.
- **Access log** (`stm.access`), one line per request: `method`, `path` (no query string), `status`, `duration_ms`, `request_id`.
- **Never logged:** request or response bodies, query strings, headers, cookies, CSRF tokens, or local variables in tracebacks. Unhandled errors log the exception type, a redacted message, and stack frames as `file:line in function`.
- **Redaction** runs on every message and field before writing:
  - Fields whose names look sensitive (`password`, `pin`, `token`, `secret`, `cookie`, `authorization`, `csrf`, `totp`, `code`, `key`, `card`, …) become `[REDACTED]`.
  - In free text, `password=…`-style values, bearer tokens, credentials in connection URLs, card-like numbers, e-mail addresses and phone numbers are masked.
- Uvicorn's own access log is separate. The container image disables it (`--no-access-log`, `DEPLOYMENT.md` §2); don't add a second access log that includes query strings.

## Post-deploy smoke test

`python backend/scripts/smoke_test.py <base-url>` (standard library only) checks the probes, `Cache-Control: no-store`, that no `Server` header is sent, request-ID echo and replacement, and that an unauthenticated API call gets `401` with a request ID. Exit code `0` means all 10 checks passed. CI runs it against the built container (issue #57); see `DEPLOYMENT.md` §3.

## Remaining gaps (planned)

- No metrics endpoint, alerting, or log shipping/retention. These are chosen with the host (RELIABILITY Phase 1).
- Background workers and outbox (none exist yet) must carry the originating request ID when they're built.

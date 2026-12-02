# Dispatch Continuity, Redundancy and Disaster Recovery

> **Keep Trucking. Systems may fail. Operations must keep moving.**

- **Status:** Owner-approved plan (2026-11-30; issue #50). Nothing in this document is deployed or tested. Hosting provider remains undecided.
- **Date:** 2026-11-30
- **Author:** Claude. Owner approves the targets and every hosting decision.
- **Related:** `ARCHITECTURE.md` §7, `DECISIONS/ADR-0009-deployment-and-recovery-baseline.md`, `SECURITY.md`, `ROADMAP.md` (launch gates), `DEPLOYMENT.md` (release contract), `operations/RUNBOOKS.md` (§7 runbooks), `HOSTING_COMPARISON.md` (provider research, no selection).

This is an internal engineering requirement. It is **not** a reliability claim and must not be used as one. Any future public statement needs deployed architecture and measured evidence behind it (§10).

## Status labels used here

| Label | Meaning |
| --- | --- |
| **Implemented** | In code on `main`, with automated tests. |
| **Planned** | Agreed direction; not built. |
| **Not yet deployed** | Built or chosen, but no production environment runs it. *Everything operational is in this state today: there is no production environment.* |
| **Tested** | Exercised by a recovery drill with recorded results (§8). **Nothing is tested yet.** |

## 1. What already helps (implemented)

These properties are in code today. They matter because they make retries and failover safe later; they are not redundancy by themselves.

| Property | Where | Why it matters for continuity |
| --- | --- | --- |
| Idempotency keys (unique per company, request hash; same key + different payload → `409`) | job create, status change, assignment, invoice issue (ADR-0008, `job_invoicing.issue_invoice`); customer create, job note and sent estimate (issue #52, with sequential, concurrent and tenant-isolation tests) | A client can retry after a timeout or failover without creating a second job, assignment, invoice, customer, note or estimate. |
| Identical-retry dedupe for measurements | `job_invoicing._store_measurement` | A driver resubmitting the same odometer/report gets the original row. |
| Optimistic versions (`jobs.version` → `409`) | status, quote acceptance, invoice | A retry after a lost response can't apply a stale change twice. |
| Append-only, trigger-enforced `job_events` and `audit_events` | ADR-0008, migrations | History can't be silently rewritten during recovery or by an operator mistake. |
| Immutable pricing snapshots; one invoice per job | ADR-0005, `issue_invoice` | Financial history survives restores and retries unchanged. |
| Back-dated reporting (`reported_at`); call received time and run-sheet reference | API: job create, status change, odometer, driver reports. **Web:** paper back-entry of calls with `received_at` + unique `paper_ref` (issue #55, ADR-0010) | Calls captured on paper during an outage are entered later with their real received time, exactly once (a reused run-sheet reference is refused). Per-step paper times for later status changes are API-only; the screens record them at entry time. |
| Stateless API process; sessions, CSRF and rate limits in PostgreSQL | ADR-0006, `rate_limits.py` | More than one app instance can serve the same users without sticky sessions. |
| Migrations: single head; CI runs upgrade → parity check → downgrade → re-upgrade; separate migrator/runtime roles | CI, ADR-0007 phase 1 | Lowers the chance a deploy breaks the schema; runtime can't run DDL. |
| Liveness `GET /api/v1/health` and readiness `GET /api/v1/ready` (database reachable + migration head matches, fails closed with `503`) | `app/readiness.py`, `docs/OPERATIONS.md` (issue #55) | An orchestrator can restart hung processes and keep instances without a usable database out of rotation. |
| Request IDs (`X-Request-ID`, validated or generated, on every response incl. 500s) and redacted JSON logs | `app/observability.py`, `docs/OPERATIONS.md` (issue #55) | Any failure a user reports can be traced to its log lines without logging bodies, query strings or secrets. |

**Known gaps (planned):** no metrics or alerting, and no log shipping or retention (both chosen with the host); no backups of any environment. (Resolved by issue #52: `send_estimate`, `create_customer` and `add_job_note` now take idempotency keys. Without them, a blind retry could split a customer's history across duplicate records, leave two sent estimates to choose between at acceptance, or add a permanent duplicate note. Requests sent *without* a key still behave as before, so the protection depends on clients sending keys; the web app does.) No queue, workers, object storage, email, maps or payment integration exists yet, so their rows in §2 describe requirements for when they are built.

## 2. Failure-mode matrix

Severity: **S1** dispatch stops or data at risk; **S2** a workflow is degraded but dispatch continues; **S3** inconvenience.

| # | Failure | Impact without mitigation | Mitigation (status) | Degraded behaviour | Recovery | Test (§8) |
| --- | --- | --- | --- | --- | --- | --- |
| F1 | One app process/instance crashes or hangs | S1 if it is the only one | ≥2 instances behind a health-checked load balancer, on separate hosts (planned) | Requests on the dead instance fail; clients retry with the same idempotency key and land on a healthy instance | Orchestrator replaces the instance automatically | T1 |
| F2 | Whole app host / availability zone lost | S1 | Instances spread over ≥2 zones (planned, Phase 1) | As F1 | As F1; capacity restored by autoscaling or manual scale-up | T1 |
| F3 | Frontend hosting / CDN outage | S1 for browser users | Static build served by a CDN with origin fallback; an already-open app keeps working because it only calls the API (planned) | Open sessions continue; new page loads fail | Re-point to a second static host (Phase 2) | T4 |
| F4 | DNS provider outage or misconfiguration | S1 | Managed DNS with low-but-sane TTL, change control, and a secondary DNS provider in Phase 2 (planned) | Users with cached records keep working for the TTL | Revert the record; switch NS to secondary | T4, T7 |
| F5 | Database primary fails | S1: no writes | Managed PostgreSQL with a **synchronous** standby in another zone (a commit is acknowledged only after the standby has it) and automatic failover (planned, Phase 1) | Writes fail for the failover window; API returns `503`; clients retry with the same keys | Provider promotes the standby; app reconnects via the same endpoint | T2 |
| F6 | Database corruption, bad migration, or destructive operator command | S1, possible data loss | Point-in-time recovery (PITR) with logs shipped off the primary; nightly logical backup to a separate account/region; migrations reviewed and reversible; runtime role can't run DDL (partly implemented) | Read-only/manual mode (§3) while restoring | Restore to a new instance at a point before the event; verify; switch over (§7.2) | T3 |
| F7 | Cloud region or provider outage | S1 | Phase 1: backups copied to a second region/provider. Phase 3: warm standby in a second region (planned) | Manual mode (§3) | Phase 1: rebuild in another region from backups (hours). Phase 3: promote the warm standby | T3 (restore in another region) |
| F8 | Queue or worker failure (when built) | S2: notifications, documents and integrations delayed | Durable queue with at-least-once delivery, idempotent handlers, a dead-letter queue, and "queue age" alerts (planned) | Dispatch writes never wait on the queue: jobs save, side effects run later | Restart workers; replay the dead-letter queue after the cause is fixed | T5 |
| F9 | Object storage outage (photos/documents, when built) | S2 | Private bucket with versioning; cross-region replication in Phase 2 (planned) | Uploads are queued on the device or retried; jobs still save without the file | Provider recovers; client retries uploads | T6 |
| F10 | Maps/geocoding provider down | S2 | Provider adapter with timeouts and a cached last-known result (planned) | Dispatcher types addresses and enters miles manually; the routing estimate is optional (implemented: `loaded_miles` can come from odometer) | Provider recovers; nothing to replay | T6 |
| F11 | Email provider down | S3 (S2 for password reset) | Outbox table + queue; retry with backoff; second provider later (planned) | Messages wait in the outbox; dispatch is unaffected | Drain the outbox | T5 |
| F12 | Payment provider down (when built) | S2 | Record payment intent before calling the provider; reconcile webhooks with idempotency (planned) | Invoices still issue; payment is collected later or by other means and recorded manually | Reconcile against provider records | T6 |
| F13 | Bad deploy (code bug) | S1 or S2 | Staged rollout, readiness check, one-step rollback to the previous image (planned) | Roll back first, investigate second | Redeploy the previous version; data written meanwhile stays valid because migrations are additive (§7.4) | T8 |
| F14 | Configuration or secret mistake (wrong DB URL, expired key) | S1 | Config validated at startup (readiness fails, old version keeps serving); secrets in a secret manager with rotation runbook (planned) | Old version keeps serving | Revert the config change | T8 |
| F15 | Operator error (deleted resource, wrong tenant action) | S1 or S2 | Least-privilege production access, two-person rule for destructive changes, deletion protection on the database, audited support CLIs (support MFA reset is implemented and audited) | Depends; often manual mode | Restore from PITR (F6) or reverse via audited correction | T3, T7 |
| F16 | Dispatcher/driver loses internet | S2 for that person | Clear offline message; drivers can retry safely (implemented: measurements and status use keys/versions); phone/radio fallback (manual) | Driver radios or phones dispatch; dispatch records on the driver's behalf or later with `reported_at` | Re-enter with real times | T6 |
| F17 | Monitoring itself fails | S2: failures go unnoticed | Uptime checks run from an independent provider, outside the hosting account (planned) | — | — | T7 |

**True redundancy vs. look-alikes:** two processes on one host survive a process crash but not a host failure (F2). A backup is not a standby: it protects against data loss (F6) but restoring takes time (RTO), so it does not keep dispatch running. A database read replica isn't failover unless it can be promoted and the app can reconnect to it. A CDN protects page loads, not the API.

## 3. Dispatch continuity and degraded mode

**Must keep working, in this order:** (1) take a call and save a job; (2) assign a driver and truck and record status changes; (3) see the job board; (4) record driver measurements; (5) issue invoices. Everything else (maps, email, documents, payments, reports, integrations) is allowed to lag.

**Rules for every feature:**

1. **Never block a dispatch write on a nonessential dependency.** Side effects go through an outbox/queue (planned); a failed side effect never fails the job write.
2. **Never silently lose a record.** A write either succeeds and returns the stored record, or fails with a visible error. The client keeps the user's input and offers a retry with the *same* idempotency key (implemented in the invoice, measurement, call-intake, customer, note and estimate flows).
3. **Retries are safe by construction.** New write endpoints must take an idempotency key or be naturally idempotent before they ship (rule; all current dispatch, customer, note, estimate and invoice writes comply).
4. **Financial history is never edited during recovery.** Corrections are new records (implemented for pricing snapshots, job events and odometer corrections).

**Manual mode (when the platform is unavailable):**

- The company keeps a printed run sheet ([`/run-sheet.html`](../frontend/public/run-sheet.html), runbook in [`operations/PAPER_DISPATCH_RUNBOOK.md`](operations/PAPER_DISPATCH_RUNBOOK.md)): time received, caller, phone, pickup, destination, vehicle, service, quoted price, driver, truck, status times, odometer readings, winch/skates, notes.
- Dispatch runs on phones and radios. Drivers record readings on paper.
- When the platform returns, each paper call is entered in the call form as a **paper call** with its time received and run-sheet reference (issue #55, ADR-0010). The reference is unique per company, so the app refuses a second entry of the same call and names the existing job; the sheet is marked "entered as job #N". Times for later steps stay on the sheet (API-only for now).
- Prices quoted on paper must come from the printed current rate sheet. The system re-prices on entry; any difference is resolved before invoicing, never by editing a snapshot.

**What users see (planned):** a status banner when the API is unreachable or degraded; an independent status page (outside our hosting) for outages longer than a few minutes; a short message template for company owners to forward to dispatchers.

## 4. Redundancy options (vendor-neutral)

| Layer | Option | What it protects against | Notes and rough cost class |
| --- | --- | --- | --- |
| App | Active/active: ≥2 stateless instances in ≥2 zones behind a load balancer | F1, F2, F13 (with rolling deploys) | Low. Works today because sessions and rate limits live in PostgreSQL. |
| App | Active/standby second region | F7 | Medium/high. Only worth it with a cross-region database (Phase 3). |
| Database | Managed PostgreSQL 16 with a synchronous standby in another zone and automatic failover | F5 | Roughly 2× database cost, plus a small write-latency cost for synchronous commits. The single biggest continuity improvement. |
| Database | PITR (continuous WAL archiving) with ≥14 days' retention | F6, F15 | Low. Usually included with managed PostgreSQL; confirm the retention. |
| Database | Independent nightly logical backup (`pg_dump`) to a different account and region, encrypted, retained 35 days plus monthly copies | F6, F7, provider/account loss | Low. Protects against losing the hosting account itself. |
| Database | Cross-region read replica, promotable | F7 | Medium. Phase 3. Asynchronous: a regional failover can lose the last seconds of writes. |
| Queue/workers | Managed durable queue *or* a PostgreSQL-backed job table (outbox) with ≥2 workers | F8, F11 | Low. A PostgreSQL outbox avoids another stateful system early on; revisit with volume. |
| Object storage | Private bucket, versioning, encryption, lifecycle rules; cross-region replication later | F9 | Low; replication doubles storage cost. |
| Edge | CDN for the static frontend; managed DNS; WAF/rate limiting at the edge | F3, F4, abuse | Low. Secondary DNS provider in Phase 2. |
| Monitoring | External uptime checks + error tracking + metrics/alerts routed to a phone, owned outside the hosting account | F17, detection for everything else | Low. |

**Not recommended yet:** microservices; multi-region active/active writes; Kubernetes for its own sake. These add failure modes and operational load without evidence that we need them (`ARCHITECTURE.md` §3, ADR-0003).

## 5. Recovery objectives (targets, not guarantees)

RPO = how much recent data could be lost. RTO = how long until dispatch works again. These targets were **approved by the owner on 2026-11-30**. They remain targets, not guarantees, until a drill (§8) shows we meet them, and they assume the Phase 1 baseline in §9.

| Failure class | RPO target | RTO target | Assumptions |
| --- | --- | --- | --- |
| App instance or zone (F1, F2) | 0 | ≤ 5 min (automatic) | ≥2 instances in ≥2 zones; health checks every ≤30 s. |
| Database primary (F5) | 0 for acknowledged writes | ≤ 15 min | **Synchronous** zone standby with automatic failover, so a commit the API has acknowledged is already on the standby; app reconnects without a deploy. Writes in flight but not yet acknowledged may fail and are retried by the client with the same idempotency key. |
| Bad deploy / config (F13, F14) | 0 | ≤ 15 min | Previous image kept; rollback is one command; migrations additive. |
| Data corruption / operator error (F6, F15) | ≤ 15 min | ≤ 4 h | PITR available; restore runbook rehearsed; affected window re-entered from paper. |
| Region or provider loss (F7), Phase 1 | ≤ 24 h (last nightly copy; less if WAL is shipped cross-region) | ≤ 24 h | Rebuild from infrastructure-as-code and backups in another region. Manual mode covers the gap. |
| Region or provider loss (F7), Phase 3 | ≤ 5 min | ≤ 1 h | Warm standby region with a promotable replica. Higher cost; only with evidence of need. |
| Nonessential integrations (F8–F12) | 0 (outbox) | Provider-dependent | Dispatch continues in degraded mode. |

**Owner decision (2026-11-30): approved.** The owner accepted the synchronous-standby requirement and the targets in this table, including the Phase 1 regional RPO/RTO of up to 24 hours. Do not silently substitute an asynchronous standby: it could lose acknowledged writes and does not meet the approved database-primary target. The 24-hour regional recovery target is a deliberate cost choice supported by manual mode; revisit it before onboarding many companies (§9).

## 6. Data safety during retries and failover

- **Tenant isolation:** restores and failovers restore whole databases, never merged partial data. Background jobs carry and re-verify tenant context (`ARCHITECTURE.md` §5). Restore drills include a cross-tenant access check.
- **Idempotency survives failover** because the keys are stored in the same database as the writes they protect. After a restore to an earlier point, keys newer than the restore point are gone, so a client retry recreates the record exactly once.
- **Auditability:** recovery actions (restore, failover, manual re-entry, support actions) are themselves recorded: in `audit_events` where the app performs them, otherwise in the incident record (§7.6).
- **Immutable financial history:** never "fix" a snapshot, invoice or job event in place after a restore. Use the existing correction paths.

## 7. Recovery procedures

The step-by-step runbooks for §7.1–7.6 are in [`operations/RUNBOOKS.md`](operations/RUNBOOKS.md) (issue #57: written, **not rehearsed**). The summaries below are the requirements those runbooks implement.

### 7.1 Backup verification

Daily automated check that the latest backup exists, is the expected size, and is encrypted. Weekly automated restore of the latest logical backup into a scratch database, followed by migration-head check, row counts per tenant, and a smoke query set. Alert on any failure.

### 7.2 Restore (PITR)

1. Declare an incident; switch affected companies to manual mode (§3).
2. Choose the restore point (just before the bad event) from audit logs.
3. Restore to a **new** instance; never overwrite the damaged one until the restore is verified.
4. Verify: migration head, per-tenant row counts, latest job events, invoice totals versus the last known good report, and the cross-tenant check.
5. Point the app at the restored database (config change, F14 rules apply); keep the old instance read-only for forensics.
6. Re-enter work done after the restore point from paper and from the damaged instance if readable, using `reported_at`.

### 7.3 Failover and failback

Database: provider-managed promotion, then confirm the app reconnects and readiness passes. Failback is a planned maintenance action, not automatic. App: the load balancer drains failed instances automatically.

### 7.4 Deployment rollback and migration safety

Expand → migrate → contract: a migration may add columns/tables but must not remove or rename anything the previous app version uses. Destructive changes ship in a later release after the old code is gone. Every deploy can be rolled back to the previous image without a down-migration. (CI already proves each migration can downgrade and re-upgrade; production rollback should not rely on running downgrades.)

### 7.5 Queue replay

**Not applicable yet:** no queue or outbox exists. When built: handlers are idempotent; replaying the dead-letter queue or an outbox range is safe. Replays are logged with who started them and why.

### 7.6 Incident ownership and communication

One named incident lead per incident (the owner until a team exists). Severity from §2. Within 15 minutes of an S1: status page updated and company owners told to use manual mode. Afterwards: a short blameless write-up with timeline, cause, data impact (with the restore point if any) and follow-ups.

## 8. Test plan (pass/fail)

Run in staging first, then in production during a quiet window once Phase 1 is live. Record results in `docs/DEVELOPMENT_LOG.md` with date, duration and the measured RPO/RTO. A target only becomes "tested" after a passing drill.

| Test | Scenario | Pass when |
| --- | --- | --- |
| T1 | Kill one app instance, then a whole zone, under synthetic dispatch load | No accepted write lost; failed requests succeed on retry with the same key; service restored ≤ 5 min; no duplicate jobs/invoices. |
| T2 | Force database failover during writes | Writes resume ≤ 15 min; every write acknowledged before failover is present (RPO 0 for acknowledged writes); unacknowledged writes either failed visibly or succeed exactly once on retry; no duplicates. |
| T3 | Restore PITR to a point 1 h ago into a new instance; repeat with the logical backup in another region | Restore completes ≤ 4 h (≤ 24 h cross-region); migration head and per-tenant counts match expectations; cross-tenant check passes; invoice totals match. |
| T4 | Block the CDN/frontend origin and change DNS | Open sessions keep working; documented re-point procedure completes in the stated time. |
| T5 | Stop workers for 30 min, then restart; inject poison messages | Dispatch unaffected; backlog drains; poison messages land in dead-letter; replay creates no duplicates. |
| T6 | Make maps/email/payments/storage endpoints fail or time out | Jobs, assignments, statuses, measurements and invoices still save; users see a clear degraded message; nothing silently dropped. |
| T7 | Disable the primary monitoring path; change a DNS record by mistake | Independent uptime check alerts a person within 5 min; change log identifies the change. |
| T8 | Deploy a deliberately failing build and a bad config value | Readiness fails, the old version keeps serving or rollback completes ≤ 15 min; no data change. |
| T9 | Tabletop: run a full shift on paper for 1 h, then re-enter | Every paper call entered exactly once with correct `reported_at`; prices reconciled; no snapshot edited. |

## 9. Phased plan and cost

Costs are relative classes for planning, not quotes. Exact prices depend on the host the owner chooses.

| Phase | When | Includes | Rough cost class |
| --- | --- | --- | --- |
| **0. Before any real customer data** | Now → hosting decision | Owner chooses host (ADR-0009 criteria); ~~readiness endpoint, request IDs, structured logs, and a "time received" field for back-entering paper calls~~ (implemented in issue #55, not deployed); infrastructure as code (approach in `DEPLOYMENT.md` §5; no IaC written until a host is chosen); staging environment; runbooks §7 (written in issue #57, not rehearsed); container image, hash-locked dependencies, config preflight and release contract (issue #57, verified in CI, not deployed); ~~printed run sheet and paper-dispatch runbook~~ (issue #55); ~~idempotency for the three gap endpoints~~ (implemented in issue #52) | Engineering time; minimal hosting |
| **1. Minimum safe launch baseline** | First paying company | ≥2 app instances in ≥2 zones; managed PostgreSQL with synchronous standby + PITR (≥14 days); independent encrypted nightly backup in another region/account; CDN + managed DNS; external uptime monitoring and alerting to a phone; weekly automated restore test; drills T1–T3, T6, T8, T9 passed | Low-to-moderate monthly (database standby is the largest line) |
| **2. Before onboarding multiple companies** | Several companies | Outbox + durable workers with dead-letter; status page; secondary DNS; object storage with versioning; cross-region WAL/backup shipping (lower regional RPO); on-call rotation; quarterly drills; RLS (ADR-0007 phases 2+) | Moderate |
| **3. Scale / regional resilience** | Evidence-driven (customer count, contracts, measured incidents) | Warm standby region with promotable replica; cross-region object replication; regular region-failover drills | Higher; justify with a written cost/benefit |

**Launch-readiness checklist (all must be true before the first real company goes live):**

- [ ] Owner has approved ADR-0009's vendor-neutral hosting criteria and the §5 targets (approved 2026-11-30).
- [ ] Owner has selected a specific host that meets those criteria (still pending; no provider is approved).
- [ ] Production, staging and development are separate, with separate credentials. *(Staging/production refuse development defaults and require separate migrator and runtime credentials (`app.config_check`, issue #57); the environments themselves don't exist.)*
- [ ] ≥2 app instances in ≥2 zones; readiness endpoint checks the database and migration head. *(Readiness endpoint implemented and tested in issue #55; the multi-zone deployment is not.)*
- [ ] Managed PostgreSQL with a synchronous standby and automatic failover to another zone, deletion protection, PITR ≥14 days.
- [ ] Independent encrypted backup in another region/account; weekly automated restore passing.
- [ ] Secrets in a secret manager; none in the repo; rotation runbook written.
- [ ] External uptime monitoring and alerting reach a named person by phone.
- [ ] Runbooks §7.1–7.6 written and rehearsed; printed run sheet delivered to the company. *(Run sheet and paper-dispatch runbook with a tabletop drill exist (issue #55). §7.1–7.6 runbooks are written in `operations/RUNBOOKS.md` (issue #57); host-specific steps, rehearsal and delivery remain.)*
- [ ] Drills T1, T2, T3, T6, T8 and T9 passed with recorded results.
- [x] Idempotency added and tested for `send_estimate`, `create_customer` and `add_job_note` (required by owner; PR #53 merged as `492be1c`).

## 10. Rules for public statements

No uptime percentage, "zero downtime", "no data loss" or "redundant" claim in marketing, contracts or the site until: the architecture is deployed, the relevant drills have passed, and at least 90 days of measured availability exist. Any statement then quotes the measured figure and the measurement method, not the target.

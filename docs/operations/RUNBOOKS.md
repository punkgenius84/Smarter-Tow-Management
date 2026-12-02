# Recovery Runbooks (RELIABILITY §7.1–7.6)

- **Status:** Written (issue #57). **Not rehearsed, not deployed.** No staging or production environment exists and no host is chosen (ADR-0009). A runbook only counts as rehearsed after a drill in `RELIABILITY.md` §8 passes and is logged in `docs/DEVELOPMENT_LOG.md`.
- **Provider-neutral.** Steps say *what* to do and *how to tell it worked*. Steps marked **[host]** need the console or CLI command for the chosen host. Fill those in when the host is chosen, then rehearse in staging.
- **Related:** `docs/RELIABILITY.md` (failure modes F1–F17, targets §5, drills §8), `docs/DEPLOYMENT.md` (release contract), `docs/OPERATIONS.md` (probes, request IDs, logs), `docs/operations/PAPER_DISPATCH_RUNBOOK.md` (manual mode).

## Rules for every runbook

1. **Dispatch first.** If dispatch is or may be affected, tell company owners to switch to manual mode (paper run sheet) *before* starting recovery work. Recovery can take hours; trucks can't wait.
2. **Never destroy evidence.** Don't delete, overwrite or "clean up" a damaged database, instance, backup or log until the incident is closed and the owner agrees. Restore *next to* the damaged copy, never over it.
3. **Two people for destructive or irreversible actions** ("dual control"). One person runs the command; a second reads it back before it runs and confirms the target (environment, instance name, restore point). Until there is a team, the second person is the owner. Examples: promoting or deleting a database, switching the app to a restored database, rotating a production secret, removing a backup, running any SQL that writes in production. Read-only checks need one person. The **only** pre-authorized exception is the weekly restore test's scratch cleanup (§7.1), and only within the guardrails listed there. Anything outside them needs dual control.
4. **Production access is temporary and logged.** Use named accounts, not shared ones. Note who had access and when in the incident record.
5. **Never edit financial history.** No `UPDATE` or `DELETE` on `pricing_snapshots`, invoices, `job_events` or `audit_events`, during recovery or ever. Corrections go through the app's correction paths (RELIABILITY §6).
6. **Write it down as you go.** Every runbook ends by filing evidence in the incident record (§7.6): timestamps, who did what, command output, and the verification results.
7. **Stop and escalate** when a stop condition is hit. Guessing during recovery is how a small outage becomes data loss.

## Evidence record (used by every runbook)

Keep one record per incident or drill (a dated file under `docs/incidents/` once one exists, or the issue tracker). Minimum fields:

| Field | Example |
| --- | --- |
| ID, severity (S1–S3), failure mode (F#) | INC-2027-001, S1, F6 |
| Incident lead and second person | Owner; on-call engineer |
| Detected (UTC), by what | 14:02, uptime alert |
| Manual mode: start/end, companies told | 14:06–17:40, all |
| Actions with UTC times and who ran them | 14:20 restore started (A, read back by B) |
| Restore point / image version / config change | 2027-03-04T13:55:00Z |
| Verification results (paste output) | smoke test PASS 10/10; row counts below |
| Measured RPO and RTO | RPO 7 min; RTO 3 h 38 min |
| Data re-entered from paper | 12 calls, refs RS-0412…RS-0423 |
| Follow-ups | owners, due dates |

---

## 7.1 Backup verification

**Purpose:** prove backups exist and can be restored *before* we need them (F6, F7, F15).

**Prerequisites (Phase 1, none exist yet):**
- PITR enabled on managed PostgreSQL with ≥14 days' retention. **[host]**
- An independent nightly logical backup (`pg_dump --format=custom`), encrypted, stored in a different account and region from production, with deletion protection or object lock.
- A scratch environment that can't reach production, with a disposable database and its own credentials.
- An alert route to a named person's phone.

**Daily automated checks (alert on any failure):**
1. The newest PITR restore point is less than 15 minutes old. **[host]**
2. The newest logical backup is less than 26 hours old.
3. Its size is within ±30% of the 7-day median. A sudden drop usually means an empty or partial dump.
4. It is encrypted at rest, and its storage location is still the separate account/region.

**Weekly automated restore test:**
1. Restore the newest logical backup into a fresh scratch database:
   ```bash
   pg_restore --no-owner --no-privileges --exit-on-error -d "$SCRATCH_ADMIN_URL" latest.dump
   ```
2. Bootstrap scratch roles and grants there (`python -m app.db_roles bootstrap`, then `grant` with scratch-only passwords), so the app runs as the unprivileged role exactly as in production.
3. Start the app image against it and run the smoke test (`DEPLOYMENT.md` §4). Readiness must report `migrations: ok`: the backup's migration head matches the code.
4. Run the integrity queries below and compare with the numbers recorded at backup time. Counts can only stay the same or grow between backups. They should never shrink.
5. Destroy the scratch database (it holds a copy of real customer data). Keep only the counts and the PASS/FAIL result. This is the one destructive step the automation may take without a second person, and **only** within these guardrails:
   - **Pre-authorized once, in writing, by the owner** before the weekly test is switched on (record the approval in the drill log). Until then, a person runs the test, and the deletion needs the owner's or a second person's confirmation.
   - **Isolated target:** the scratch database lives in a dedicated scratch account/subscription/project with no network path to production and no production credentials. The automation's identity can create and delete databases only there, and can't read or write anything in production.
   - **Unique, tagged target:** each run creates a database named and tagged with its own run ID. The automation may delete only a resource that carries its own run ID tag in the scratch environment. If it can't confirm the tag and environment, it stops, leaves the resource, and alerts a person.
   - **Encrypted at rest**, with access limited to the automation identity and the owner.
   - **Time limit:** the scratch database is deleted within 24 hours of creation (the provider's TTL or a scheduled cleanup). A scratch resource older than that raises an alert.
   - **Audit:** every create and delete is logged with run ID, time and identity, and the log is kept with the drill results.
   - Anything else (a different target, a production resource, a backup, a shared scratch database) falls back to the dual-control rule.

**Integrity queries (read-only):**
```sql
-- Per-tenant counts (compare with the previous run)
SELECT c.id, c.slug,
       (SELECT count(*) FROM jobs j           WHERE j.company_id = c.id) AS jobs,
       (SELECT count(*) FROM job_events e     WHERE e.company_id = c.id) AS job_events,
       (SELECT count(*) FROM pricing_snapshots p WHERE p.company_id = c.id) AS snapshots,
       (SELECT count(*) FROM customers u      WHERE u.company_id = c.id) AS customers
FROM companies c ORDER BY c.id;

-- Latest activity: should be close to the backup time
SELECT max(occurred_at) FROM job_events;
SELECT max(created_at) FROM audit_events;

-- Migration head: must equal app.readiness.EXPECTED_MIGRATION_HEAD
SELECT version_num FROM alembic_version;
```
These queries were run against the current schema (migration head `0015_job_received_at`); re-check them when the schema changes.

**Acceptance criteria for a future deployed drill (not yet performed):** daily backup checks are green; a weekly restore completes successfully; the smoke test passes all 10 checks; and restored per-tenant counts are consistent with the backup-time record. These are pass conditions, not a statement of current operational status. No staging or production environment exists yet, so no scheduled backup verification or restore drill has been run.
**Evidence to retain when the drill is performed:** a weekly line in the drill log: date, backup timestamp, restore duration, smoke result, counts hash.
**Escalate:** two consecutive failed checks of any kind → incident (S2). A missing backup older than 48 hours → S1: we are running without a safety net.
**Stop conditions:** don't "fix" a failing backup job by widening its permissions or moving backups back into the production account. Escalate instead.

---

## 7.2 Restore (point-in-time recovery)

**Use for:** data corruption, a bad migration, or a destructive operator command (F6, F15). **Not** for a failed primary: use failover (§7.3).

**Target:** RPO ≤ 15 min, RTO ≤ 4 h (RELIABILITY §5). Cross-region from the logical backup: ≤ 24 h.

**Dual control:** required for steps 3, 6 and 8.

1. **Declare an incident** (§7.6) and tell company owners to switch to manual mode. Note the time manual mode started.
2. **Freeze further damage.** If the cause is still running (a bad deploy, a script, a compromised account), stop it first: roll back the app (§7.4), revoke the credential, or block writes by scaling the app to zero. **[host]** Readiness already keeps instances out of rotation if the migration head is wrong.
3. **Choose the restore point.** Use `audit_events`, `job_events` and the app logs (search by request ID) to find the first bad change. Pick a point **just before** it, in UTC. Write it down and have the second person confirm it.
4. **Restore to a new instance.** Use the host's PITR "restore to new server" feature with the chosen timestamp, in the same region. **[host]** Never restore over the damaged instance. Give the new instance deletion protection immediately.
5. **Verify the restored copy before any traffic reaches it:**
   - Run `db_roles bootstrap` / `grant` / `check` against it (roles and grants come back with a physical restore; verify anyway).
   - Start one app instance pointed at it, **not** behind the public load balancer, and run the smoke test. Readiness must say `migrations: ok`.
   - Run the integrity queries (§7.1). Per-tenant counts should be at or slightly below the damaged copy for the good tables.
   - The latest `job_events.occurred_at` is just before the restore point.
   - Invoice totals match the last known good report for the affected companies.
   - Cross-tenant check: sign in as a user of a designated drill tenant and confirm another tenant's job ID returns `404`.
6. **Switch the app to the restored database** by changing `DATABASE_URL` (and `MIGRATION_DATABASE_URL`) in the secret manager and doing a normal rolling deploy of the **same** image (`DEPLOYMENT.md` §3). Readiness gates the traffic. This is a config change, so F14 rules apply: preflight must pass first.
7. **Keep the damaged instance read-only for forensics.** Revoke the app's access to it; don't delete it.
8. **Re-enter work done after the restore point.** Two sources:
   - Paper run sheets: enter each call as a paper call with its time received and run-sheet reference (`PAPER_DISPATCH_RUNBOOK.md`). The unique reference stops double entry.
   - Records created after the restore point on the damaged instance, if readable: compare per-tenant by `created_at > restore point`, then re-enter through the app, not by copying rows. Idempotency keys newer than the restore point are gone, so client retries recreate each record exactly once (RELIABILITY §6).
9. **End manual mode** when every affected company has confirmed its board matches reality.

**Evidence:** restore point and who confirmed it, restore start/finish, verification output, switch-over time, the list of re-entered calls, measured RPO (time between restore point and first bad change, plus lost-and-not-recovered records) and RTO (manual-mode start → dispatch working).
**Escalate:** if the restore fails twice, or verification fails, restore from the independent logical backup into another region (F7 path below) and tell the owner the RTO is now hours, not minutes.
**Stop conditions:** the restore point can't be agreed; verification shows missing tenants or invoice mismatches; anyone proposes editing restored financial rows "to make the numbers match". Stop, keep manual mode, escalate to the owner.

**Region or provider loss (F7, Phase 1):** rebuild the stack in another region from infrastructure as code (`DEPLOYMENT.md` §5), restore the latest logical backup there (`pg_restore` as in §7.1), then continue from step 5. Target RPO/RTO ≤ 24 h. Manual mode covers the gap.

---

## 7.3 Failover and failback

**Use for:** database primary failure (F5); app instance or zone loss (F1, F2).

**Database failover (automatic once Phase 1 is deployed):**
1. The provider detects the failed primary and promotes the **synchronous** standby in the other zone. **[host]** No human action should be needed. If the host's failover needs a manual trigger, that's a dual-control step.
2. The app reconnects through the same endpoint. During the switch, requests that can't reach the database get `503` with `Retry-After: 5` and a request ID (`app/db_errors.py`: connection loss, refused or timed-out connects, server shutdown/startup, pool exhaustion). Other database errors stay a generic `500`.
   - **A `503` doesn't say whether a write committed.** The connection can drop after the commit and before the response. Clients and operators must treat the outcome as unknown and retry **only with the same idempotency key**, which returns the original record if it was saved and creates it once if not (ADR-0008). A retry without the key can create a duplicate.
   - The same rule applies to a timeout or a dropped connection where no response arrives at all.
3. **Verify:** readiness is green on every instance; the smoke test passes; recent writes acknowledged before the failure are present (spot-check the newest `job_events` against the request IDs in the logs).
4. Confirm a **new** standby has been created and is synchronous again. **[host]** Until it is, we are running without database redundancy: treat that as S2 and track it.

**App instance or zone loss:** the load balancer stops sending traffic to instances whose readiness fails, and the orchestrator replaces them. **[host]** Verify capacity is back to ≥2 instances in ≥2 zones.

**Failback** is never automatic. Moving the primary back to its original zone is a planned maintenance action in a quiet window, with dual control and a change record. Usually it isn't needed at all.

**Evidence:** failure and recovery timestamps from the host's event log, measured write outage, confirmation that the new standby is synchronous.
**Escalate:** failover hasn't completed in 15 minutes → manual mode and §7.6 S1.
**Stop conditions:** the host offers only an *asynchronous* replica as the new standby. That doesn't meet the approved RPO 0 target. Don't accept it silently; tell the owner.

---

## 7.4 Deployment rollback and migration safety

**Use for:** a bad deploy or bad config (F13, F14). Target RTO ≤ 15 min, RPO 0.

**Rules that make rollback safe (every release):**
- **Expand → migrate → contract.** A migration may add tables, columns, indexes or constraints that existing rows already satisfy. It must not drop or rename anything the *previous* image uses. Removals ship in a later release, after no running image uses the old shape.
- **Every image can run against the database one migration ahead of it.** So rolling back means redeploying the previous image, **not** running `alembic downgrade` in production. CI proves each migration can downgrade and re-upgrade; that is a development safety net, not a production rollback tool.
- The previous image tag is recorded with every release and kept available.
- Config changes go through the same preflight (`python -m app.config_check`) as code changes.

**Rollback steps:**
1. Decide quickly: if errors or latency rose after the release, roll back first and investigate second.
2. Redeploy the **previous image tag** with the **previous config**, using a normal rolling deploy. **[host]** Readiness gates each instance.
3. If the bad release included a migration, the old image keeps running against the newer schema (expand-only rule). Leave the migration in place; fix forward in the next release.
4. **Verify:** smoke test passes; error rate back to baseline; readiness green on every instance.
5. If a release wrote bad data, it's now a §7.2 restore decision, not a rollback. Don't hand-edit rows.

**Never in production without owner approval:** `alembic downgrade`, `DROP`, `TRUNCATE`, disabling triggers on `job_events`/`audit_events`, or running the app as the migrator role.

**Evidence:** release ID, previous image tag, time of rollback decision and completion, smoke output.
**Stop conditions:** the previous image can't start against the current schema (the expand-only rule was broken). Keep the failing release out of rotation, use manual mode if needed, and escalate.

---

## 7.5 Queue replay

**Status: not applicable yet.** There is no queue, worker, outbox or dead-letter queue in the code today (RELIABILITY §1, F8). Nothing can be replayed, and no step here should be run.

**Requirements for when the outbox/queue is built** (issue to be opened then; they become this runbook):
- Every handler is idempotent and checks tenant context on each message (ARCHITECTURE §5).
- Messages carry the originating request ID and an idempotency key derived from the outbox row, so replay can't send an email or charge a card twice.
- A dead-letter queue with an age/size alert to a phone.
- A replay command that takes a range (time window or ID range), defaults to a dry run that lists what would be replayed, and records who ran it and why in `audit_events`.
- Dual control for any replay that triggers external side effects (customer messages, payments).
- Drill T5 (RELIABILITY §8) passed before this runbook is marked rehearsed.

---

## 7.6 Incident ownership and communication

**Incident lead:** the owner, until a team exists. The lead decides severity, manual mode, and when the incident is over. They can hand off, but only explicitly ("you're lead now") and with a note in the record.

**Severity** (RELIABILITY §2): **S1** dispatch stopped or data at risk; **S2** a workflow degraded, dispatch continues; **S3** inconvenience.

**First 15 minutes of an S1:**
1. Open the incident record (fields above). Start the clock.
2. Tell company owners to switch to manual mode, using the message template below.
3. Update the status page (planned; outside our hosting account).
4. Pick the runbook: failover §7.3, rollback §7.4, restore §7.2.

**Updates:** every 30 minutes during an S1, even if nothing changed. Every 2 hours for S2.

**Message templates** (plain text; no technical details, no guesses about cause, no promises):

> **Outage:** Smarter Tow is having a problem. Please switch to your paper run sheet now and keep dispatching by phone and radio. Write the time received and a run-sheet number on every call. We'll tell you when it's back. Next update by [time].

> **Recovered:** Smarter Tow is working again. Please enter your paper calls as "paper calls" with their time received and run-sheet number. The app will refuse a call that was already entered. Tell us if anything looks wrong.

**Closing:** the lead closes the incident once dispatch is normal and paper calls are entered. Within 5 working days, write a short blameless review: timeline, cause, data impact (including the restore point, if any), measured RPO/RTO, and follow-ups with owners. No public reliability statement may be based on an incident or drill without meeting RELIABILITY §10.

**Escalation contacts:** the owner (phone); the host's support channel and support plan level **[host]**; the payment and email providers (once integrated). Keep the list in the incident record template, not in this repository, if it contains private numbers.

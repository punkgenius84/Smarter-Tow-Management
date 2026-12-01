# ADR-0010: Call Received Time and Paper Back-Entry

- **Status:** Accepted for implementation (issue #55); subject to PR review.
- **Date:** 2026-12-01
- **Author:** Claude
- **Related:** ADR-0008 (job lifecycle, idempotency, `reported_at`), `docs/RELIABILITY.md` §3 (manual mode), `docs/operations/PAPER_DISPATCH_RUNBOOK.md`

## Context

During an outage, dispatch runs on the printed run sheet. When the platform returns, each paper call has to be entered with the time it was actually received, exactly once, without corrupting the audit trail. Before this change:

- `jobs.created_at` was the only job time, and it's the server's insert time.
- `job_events.occurred_at` is server time and `job_events.reported_at` is an optional device-supplied time (ADR-0008). `create_job` accepted `reported_at`, but it only reached the `job_created` event.
- The job board was ordered by job number, which is allocated at entry, so a call entered three hours late looked like the newest call.
- Nothing stopped the same paper call from being entered twice under different idempotency keys, for example by two dispatchers.

## Decision

1. **`jobs.received_at`** (timestamptz, not null) means *when the company received the call*. Live intake: equal to `created_at` (same transaction, server default `now()`). Back-entry: the time written on the sheet. Migration `0015_job_received_at` backfills existing rows from `created_at`.
2. **`created_at`, `job_events.occurred_at` and the event sequence stay server-controlled.** Back-entry never changes them. The `job_created` event's `reported_at` carries the received time, and its payload records `back_entry: {received_at, paper_ref}`.
3. **`jobs.paper_ref`** (≤ 40 chars, `^[A-Za-z0-9][A-Za-z0-9 #._/:-]*$`, whitespace collapsed) is the run-sheet reference. It is **unique per company** (`uq_job_paper_ref`), so a paper call is entered at most once. A second attempt gets `409` naming the existing job number. A retry of the *same* request (same idempotency key and payload) replays instead, including when racing a concurrent retry.
4. **Both or neither:** `received_at` requires `paper_ref` and vice versa. `received_at` must be timezone-aware. It is stored and hashed in UTC, so the same instant written with another offset is the same request.
5. **Bounds:** at most 2 minutes ahead of the database clock (device skew) and at most 7 days old (covers a multi-day outage; older records need an owner decision). The database also enforces `received_at <= created_at + 5 minutes`.
6. **Not editable:** neither field is in `JOB_DETAIL_FIELDS`, so `PATCH /jobs/{id}` rejects them. A wrong paper time is corrected with a job note (history is append-only); a proper correction event is future work if needed.
7. **Permission:** `jobs.create`, the same as intake. Back-entry is visible, not privileged: the job shows a "Paper [ref]" badge, and `created_at` vs `received_at` exposes the delay in any report.
8. **Ordering:** `GET /jobs` sorts by `received_at DESC, number DESC`, so back-entered calls sit where they happened. Job numbers keep entry order.

## Not changed

- Status-change times, measurements and assignments already accept `reported_at` per event (ADR-0008). The web screens still record those steps at entry time; entering per-step paper times in the UI is a follow-up.
- Pricing: a back-entered call is priced by the normal estimate flow (at its `requested_for` or entry time). It doesn't re-price at the paper time. The run sheet's quoted price is reconciled by the dispatcher before invoicing (RELIABILITY §3). No snapshot is created or changed by back-entry.

## Consequences

- Reports of response time should use `received_at`. `created_at - received_at` measures back-entry delay.
- The unique `paper_ref` makes "exactly once" a database guarantee rather than a procedure.

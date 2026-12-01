# ADR-0009: Deployment and Recovery Baseline (vendor-neutral)

- **Status:** Approved directionally by the owner on 2026-11-30 as vendor-neutral selection criteria. **Hosting provider is not chosen; nothing here is deployed.**
- **Date:** 2026-11-30
- **Author:** Claude (issue #50)
- **Related:** `docs/RELIABILITY.md`, ADR-0003 (modular monolith), ADR-0006 (sessions), ADR-0007 (RLS), ADR-0008 (dispatch idempotency)

## Context

Towing dispatch can't stop because one server, database or provider fails. The owner wants continuity treated as an engineering requirement ("Keep Trucking"). There is no production environment yet and the host is undecided. The app is a modular monolith (FastAPI + PostgreSQL 16 + React static build); sessions and rate limits already live in PostgreSQL, so the API is stateless.

## Options considered

1. **Single VM running everything** (app + PostgreSQL + backups on one machine). Cheapest. One host failure stops dispatch and risks data; backups on the same machine are not recovery. **Rejected** for production.
2. **Managed platform baseline in one region, multiple zones** (container/app platform with ≥2 instances, managed PostgreSQL with a synchronous zone standby and PITR, CDN, managed DNS, independent off-account backups). Survives instance, zone and database-primary failures without losing acknowledged writes; region loss is covered by rebuild-from-backup plus manual mode. **Recommended** as the launch baseline, pending owner approval.
3. **Multi-region from day one** (warm standby region, cross-region replica). Better regional RTO/RPO, roughly double the infrastructure and operational load, and no evidence yet that it's needed. **Deferred** to Phase 3 of `RELIABILITY.md`.
4. **Self-managed Kubernetes / microservices.** More moving parts than the team can operate safely now. **Rejected** for now (ADR-0003).

## Decision (approved directionally 2026-11-30)

The owner approved option 2 as the minimum production baseline and approved the following **provider-selection criteria only**. This is not approval to select, contract with, or deploy any provider. The hosting provider remains undecided until the owner reviews the provider comparison and explicitly chooses one:

- Managed PostgreSQL 16 with a **synchronous** standby and automatic failover to another zone (no acknowledged-write loss on failover), PITR with ≥14 days' retention, deletion protection, and encrypted storage.
- Running ≥2 stateless app instances across ≥2 zones behind a health-checked load balancer, with rolling deploys and one-step rollback to the previous image.
- Static frontend on a CDN; managed DNS; TLS everywhere.
- A secret manager; separate production, staging and development environments and credentials.
- Ability to copy encrypted backups to a **different account and region** (or a different provider).
- Infrastructure defined as code, so the stack can be rebuilt in another region from backups.
- Monitoring and alerting that can live **outside** the hosting account.
- US data residency (Florida-first customers); support for a signed data-processing agreement.

Selection also weighs monthly cost at Phase 1 scale, operational simplicity for a very small team, and exit cost (standard PostgreSQL and containers, no proprietary database).

## Consequences

- Instance, zone and database-primary failures are intended to be handled automatically once deployed (approved targets in `RELIABILITY.md` §5); no such infrastructure is deployed today.
- A full region/provider outage still means hours of rebuild; dispatch continues on the manual run sheet. Accepted for launch as a cost trade-off; revisit before onboarding multiple companies.
- Ongoing cost is dominated by the database standby; the rest is low.
- Engineering work before launch: readiness endpoint, request IDs, structured logs, infrastructure as code, runbooks, drills (`RELIABILITY.md` §9 Phase 0–1).

## Security impact

Separate environments and credentials; secrets never in the repo; least-privilege production access with a two-person rule for destructive operations; backups encrypted and stored where a compromise of the main hosting account can't delete them; restore drills include a cross-tenant access check. No change to tenant isolation, audit or financial immutability.

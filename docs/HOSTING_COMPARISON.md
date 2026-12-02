# Hosting Comparison (Azure-first evaluation; no selection)

- **Status:** Research for the owner (issue #57). **No provider is selected, contracted, provisioned or paid for.** Choosing a host is the owner's decision (ADR-0009). Nothing here authorizes spend, sign-up, portal changes or deployment.
- **Date researched:** 2026-12-02. Prices change. **Re-check every figure in the vendor's own pricing calculator before any decision.**
- **Scope:** Azure is the leading candidate because the owner already has an Azure account with a trial credit. AWS and Google Cloud are compared against the same criteria. DigitalOcean is included as a price reference.
- **Related:** ADR-0009 (criteria), `RELIABILITY.md` §5 (approved targets) and §9 (phases), `DEPLOYMENT.md`, `operations/RUNBOOKS.md`.

## 1. Bottom line

1. **The deciding requirement is the database:** managed PostgreSQL 16 with a **synchronous** standby in another zone and automatic failover (approved database-primary RPO 0). Azure, AWS and Google Cloud all document this. DigitalOcean's standard standby replication is documented as eventually consistent, so it fails the approved target as documented (§3).
2. **Azure meets every ADR-0009 criterion on paper**, with two cost facts to plan around: its cheap Burstable database tier **can't** use zone-redundant HA, and HA is billed for both replicas. The cheapest compliant Azure database is General Purpose (2 vCore) with zone-redundant HA, roughly **$260/month for compute alone** at third-party-reported list prices (§4).
3. **AWS and Google Cloud look cheaper for the database** at the smallest compliant sizes (roughly $95–100/month compute, §4). Those figures come partly from third-party price aggregators and use small or burstable instances, so they must be confirmed.
4. **The $200 Azure credit fits a proof of concept, not Phase 1.** It lasts 30 days from sign-up, and the subscription is disabled at expiry unless upgraded to pay-as-you-go. It can cover a short PoC that proves the release contract, a PITR restore drill and (for a few days) a real HA failover drill (§5). It does not pay for production.
5. **Recommendation for the owner's decision, not a selection:** run the Azure PoC (§5) only after the owner approves it separately. Then decide between Azure and AWS for Phase 1 on confirmed prices and the PoC results. Google Cloud is a credible third option. DigitalOcean is ruled out for the database tier unless its Advanced Edition is confirmed synchronous in writing.

## 2. Criteria (from ADR-0009, owner-approved 2026-11-30)

| # | Criterion |
| --- | --- |
| C1 | Managed PostgreSQL 16, **synchronous** zone standby, automatic failover, no acknowledged-write loss |
| C2 | PITR ≥ 14 days, deletion protection, encrypted storage |
| C3 | ≥2 stateless app instances across ≥2 zones, health-checked load balancing, rolling deploys, one-step rollback |
| C4 | Static frontend on a CDN with `/api/*` routed to the API on the **same hostname** (the app uses same-origin cookies; `DEPLOYMENT.md` §2) |
| C5 | Managed DNS, TLS everywhere |
| C6 | Secret manager; separate prod/staging/dev environments and credentials |
| C7 | Encrypted backup copies in a different account **and** region (or provider) |
| C8 | Infrastructure as code; rebuild in another region from backups |
| C9 | Monitoring/alerting that can live outside the hosting account |
| C10 | US data residency; signed data-processing agreement available |
| W | Weighed: Phase 1 monthly cost; simplicity for a very small team; exit cost (standard PostgreSQL and containers) |

## 3. Criteria scorecard

✅ documented by the vendor · ⚠️ possible with caveats · ❌ not met as documented · ❓ ask the vendor

| | Azure | AWS | Google Cloud | DigitalOcean (reference) |
| --- | --- | --- | --- | --- |
| **Database service** | Azure Database for PostgreSQL Flexible Server | RDS for PostgreSQL, Multi-AZ DB instance | Cloud SQL for PostgreSQL, HA (regional) | Managed PostgreSQL |
| **C1 synchronous zone standby** | ✅ Zone-redundant HA streams to the standby synchronously; automatic failover with zero data loss. **Not available on the Burstable tier.** | ✅ Multi-AZ keeps a synchronous standby in another AZ | ✅ HA writes go to disks in both zones before a commit is reported | ❌ Standard Edition standby replication is documented as eventually consistent. ❓ Advanced Edition (consensus-based HA) replication mode is not stated |
| **C2 PITR ≥14 d, protection, encryption** | ✅ (PITR retention configurable; backup storage free up to 100% of provisioned storage) | ✅ | ✅ | ⚠️ PITR window to confirm |
| **C3 app tier** | ✅ Container Apps with a zone-redundant environment; no extra charge for zone redundancy | ✅ ECS on Fargate behind an ALB | ✅ Cloud Run (regional, multi-zone) | ⚠️ App Platform; zone spread to confirm |
| **C4 same-host CDN + `/api` routing** | ✅ Front Door Standard | ✅ CloudFront with an `/api/*` behavior to the ALB | ✅ External HTTPS load balancer + Cloud CDN | ⚠️ |
| **C5 DNS/TLS** | ✅ | ✅ | ✅ | ✅ |
| **C6 secrets, separate envs** | ✅ Key Vault; separate subscriptions | ✅ Secrets Manager; separate accounts | ✅ Secret Manager; separate projects | ⚠️ |
| **C7 off-account, other-region backups** | ✅ (export `pg_dump` to storage in another subscription/region, or another provider) | ✅ | ✅ | ✅ (to another provider) |
| **C8 IaC** | ✅ Terraform/OpenTofu or Bicep | ✅ | ✅ | ✅ Terraform provider |
| **C9 external monitoring** | ✅ (any third-party uptime service) | ✅ | ✅ | ✅ |
| **C10 US residency, DPA** | ✅ US regions; ❓ confirm DPA terms for this account type | ✅ ❓ | ✅ ❓ | ✅ ❓ |
| **Exit cost** | Low: community PostgreSQL + containers | Low | Low | Low |

Notes:
- **Azure's PostgreSQL Burstable tier** can't use zone-redundant HA or read replicas. It's fine for a PoC; it can't be Phase 1.
- **Same-zone HA** (Azure "zonal", or any standby in the same zone) doesn't survive a zone outage, so it doesn't meet C1.
- **DigitalOcean:** its docs say that from 15 Oct 2026 (new accounts) and 30 Nov 2026 (all accounts), new Standard Edition clusters can't add standby nodes. HA then needs Advanced Edition, which starts at $130/month per node, with standbys billed at the primary's rate.

## 4. Cost model (list prices, USD, on-demand; verify before deciding)

**How to read this:** "vendor" = taken from the vendor's own pricing page or docs on 2026-12-02. "3rd-party" = a price aggregator that reads vendor price feeds (Bytebase, Spare Cores); treat as indicative. "est." = my arithmetic from those inputs at 730 hours/month. Data transfer, request charges and taxes are excluded; at Phase 1 traffic they should be small, but check.

### Database (the largest line)

| Provider | Smallest size that meets C1 | Compute/month | Storage | Source |
| --- | --- | --- | --- | --- |
| Azure | General Purpose D2ds_v5 (2 vCore, 8 GiB), zone-redundant HA | ~$130 per server; **HA bills primary + standby → ~$260** | Billed for both replicas (e.g. 32 GiB → 64 GiB billed) | Price: 3rd-party (Bytebase, East US, updated Jul 2026). HA billing rule: vendor |
| AWS | db.t4g.medium (2 vCPU, 4 GiB), Multi-AZ | ~$0.129/h → **~$94** (est.) | gp3, billed for both (vendor page hides rates; confirm) | 3rd-party (Spare Cores, us-east-1) |
| Google Cloud | Enterprise edition, dedicated 1 vCPU / 3.75 GiB, HA | HA vCPU $0.0826/h + HA memory $0.014/GiB-h → **~$99** (est.) | HA SSD ≈ $0.34/GiB-month | Vendor page; region label not shown in what I could read (likely us-central1). Shared-core tiers carry no SLA |
| DigitalOcean | Advanced Edition 8 GiB/2 vCPU primary + 1 standby | $130 + $130 → **$260** | $0.115/GiB-month | Vendor docs. Replication mode ❓ |

Caveat on the cheap AWS/GCP rows: a burstable (`t4g`) or 1-vCPU database is enough for one or two small companies but can run out of CPU under load. A 2-vCPU general-purpose class on AWS or GCP will cost more than shown; price it before comparing directly with Azure's D2ds_v5.

### Whole Phase 1 stack (monthly, rough)

| Line | Azure | AWS | Google Cloud |
| --- | --- | --- | --- |
| Database with sync standby (above) | ~$260 + storage | ~$94 + storage | ~$99 + storage |
| App: 2 always-on instances, 0.5 vCPU / 1 GiB each | Container Apps consumption; first 180,000 vCPU-s and 360,000 GiB-s per month free; **rate not shown on page → calculator** | Fargate + ALB → calculator | Cloud Run instance-based ≈ $0.000018/vCPU-s and $0.000002/GiB-s after free tier → **~$53** (est.) |
| Edge/CDN | Front Door Standard **$35** base + usage (vendor) | CloudFront usage-based → calculator | LB + CDN → calculator |
| Secrets, DNS, logs | small | small | small |
| Independent backup copy (other account/region) | small (storage only) | small | small |
| External uptime monitoring | $0–$20 (third-party; outside the host) | same | same |
| **Planning range** | **~$350–$450** | **~$200–$300** | **~$200–$300** |

These ranges are for comparing options, not budgeting. Before the owner commits, build each stack in the vendor's calculator with the same sizes and paste the totals and the calculator link here.

## 5. Azure proof of concept (separate from Phase 1; owner-gated)

**Purpose:** prove our release contract, runbooks and drills on a real cloud before deciding. **It is not production, holds no real customer data, and doesn't count as Phase 1.**

**Azure credit facts (Microsoft docs, verified earlier in issue #57):** the credit is valid for 30 days from sign-up; at expiry the subscription is disabled unless upgraded to pay-as-you-go; the credit can't be used for Marketplace purchases or support plans. **The sign-up date is unknown to us. The owner should check the remaining credit and expiry date in the portal before approving anything.** Upgrading to pay-as-you-go is a billing decision for the owner alone.

**Proposed PoC shape (for approval; nothing created):**

| Stage | What | Proves | Rough cost |
| --- | --- | --- | --- |
| A | Burstable B1ms PostgreSQL (no HA), 1 Container App replica, Key Vault, image in a registry | Release contract (`DEPLOYMENT.md` §3) end to end in the cloud; smoke test; logs | ~$12/month database (3rd-party "from" price) + small extras |
| B | PITR restore of A to a new server; run the §7.1/§7.2 verification | Drill T3 (restore), measured restore time | Storage + a second small server for hours |
| C | **Temporarily** a D2ds_v5 server with zone-redundant HA, ≥2 replicas, forced failover under synthetic writes | Drills T1/T2 on real infrastructure: acknowledged writes survive, clients retry safely with the same keys | ~$0.36/h for the HA pair (est. from §4) → under $10/day; run 1–3 days, then delete |
| D | Tear down everything; record results in `DEVELOPMENT_LOG.md` | Teardown is clean; no lingering spend | — |

Stop rules: synthetic data only; a budget alert set below the credit; teardown before the credit expires; no pay-as-you-go upgrade without the owner's explicit decision.

## 6. Questions to ask vendors before deciding

1. Confirm in writing that the HA standby is synchronous for every committed transaction, and what happens to writes if the standby is unavailable: block, or fall back to asynchronous? (Our RPO 0 target depends on the answer.)
2. Measured failover time for our size, and whether the endpoint stays the same after failover.
3. PITR maximum retention; whether deletion protection also protects backups after a server is deleted.
4. Does the HA standby add write latency at our size? Any published numbers?
5. Data-processing agreement for a small business account; US-only data residency including backups.
6. Support plan needed to reach a human during an outage, and its monthly cost.
7. (DigitalOcean) Is Advanced Edition replication synchronous? Are nodes in separate failure domains within the region?

## 7. Sources

Vendor documentation and pricing pages read on 2026-12-02 unless noted:

- Azure HA concepts (synchronous standby, zero data loss, Burstable excluded): https://learn.microsoft.com/en-us/azure/postgresql/high-availability/concepts-high-availability and https://learn.microsoft.com/azure/reliability/reliability-postgresql-flexible-server
- Azure PostgreSQL pricing page (HA billed for both replicas; backup storage free up to 100% of provisioned storage): https://azure.microsoft.com/pricing/details/postgresql/flexible-server/
- Azure Container Apps reliability (no extra charge for zone redundancy) and pricing free grant: https://learn.microsoft.com/azure/reliability/reliability-container-apps, https://azure.microsoft.com/en-au/pricing/details/container-apps/
- Azure Front Door base fees: https://learn.microsoft.com/azure/frontdoor/understanding-pricing
- AWS RDS Multi-AZ (synchronous standby): https://aws.amazon.com/rds/details/multi-az/, https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/Concepts.MultiAZSingleStandby.html
- Google Cloud SQL HA (writes on both zones before commit; HA costs twice standalone) and pricing: https://docs.cloud.google.com/sql/docs/postgres/high-availability, https://cloud.google.com/sql/pricing
- Cloud Run pricing: https://cloud.google.com/run/pricing
- DigitalOcean standby nodes (eventually consistent) and pricing (last verified 30 Sep 2026; Standard Edition plan changes): https://docs.digitalocean.com/products/databases/postgresql/how-to/add-standby-nodes/, https://docs.digitalocean.com/products/databases/postgresql/details/pricing/
- Third-party price aggregators (indicative only): https://www.bytebase.com/dbcost/azure-flexible/instance/D2ds_v5/ (updated Jul 2026), https://sparecores.com/database/aws/db.t4g.medium

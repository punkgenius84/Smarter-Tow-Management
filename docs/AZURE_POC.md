# Azure Proof of Concept (free trial, synthetic data only)

- **Status (2026-12-27):** **Phase 1 and Phase 2 both ran in Central US** (group `stm-poc-a83b6f-rg`), from the owner's pasted output on issue #83; the details are in `DEVELOPMENT_LOG.md` under 2026-12-07 to 2026-12-08. P1 to P5 are recorded as met. P8 can't be confirmed from logs by design. The optional P6 restore drill wasn't done. **P7 teardown (step 10) isn't recorded.** On 2026-12-08 the owner chose to keep the PoC until 2026-12-29 and then decide. Its live state and cost can only be checked in the Azure portal.
- **If Cloud Shell drops during step 10:** don't rerun `--execute`. Once the group is gone it answers "Nothing to delete" and doesn't purge the Key Vault. Run `--verify-gone`; if it says a soft-deleted vault remains, run `az keyvault purge --subscription <id> --name stmpoc<suffix>kv` with the same subscription ID as the teardown command, then `--verify-gone` again.
- **Earlier status (2026-12-07, before Phase 2 ran; kept for the record):** **Phase 1 (core infrastructure) is deployed in Central US; Phase 2 (app and jobs) is not.** Subscription deployment `stm-poc-phase1-centralus-a83b6f` succeeded, creating resource group `stm-poc-a83b6f-rg`, with `deployApps=false`. The owner verified that PostgreSQL Flexible Server is Ready on PostgreSQL 16 / `Standard_B1ms` and that the Container Apps environment's provisioning state is Succeeded. **That verifies infrastructure only.** None of P1–P8 (role bootstrap, migrations, smoke test, IP restriction, logs, PITR, teardown) has been proven yet. Synthetic data only; **teardown by 2026-12-29 at the latest**. History: the first attempt in East US 2 (deployment `stm-poc-phase1`) failed because PostgreSQL is region-restricted for this subscription. Its partial group `stm-poc-wmxs6y-rg` was deleted and verified gone on 2026-12-07. That deployment *name* still exists in the subscription's history, which is why names are now unique per phase, region and suffix. This document, `infra/azure-poc/` and its tests are the plan; they are reviewed in a PR before anyone runs them.
- **Approval:** The owner approved using the Azure free trial for a bounded PoC (relayed on issue #57, 2026-12-02). Requirements read from the portal on the day of each run (not recorded here): the offer is the free trial, the spending limit is On, and the credit expiry is at least 2 days after the teardown date (credit expires 31 December 2026; teardown by 29 December). The operator enters the remaining credit into the preflight each time. Running any create/deploy step still needs the owner's go-ahead on the exact plan below. The plan, cost and stop rules here are what they approve.
- **Not production.** Single zone, no HA, 7-day PITR, no custom domain, ingress limited to the operator's IP. It proves our release contract and runbooks on real Azure; it isn't the production deployment and doesn't meet ADR-0009's production requirements. Don't claim redundancy, backups, RPO/RTO or uptime from it.
- **Related:** `HOSTING_COMPARISON.md` §5, `DEPLOYMENT.md`, `operations/RUNBOOKS.md`, ADR-0009.

## 1. What the PoC proves

| # | Check | How |
| --- | --- | --- |
| P1 | Database role bootstrap works on Azure's non-superuser admin | `stm-db-bootstrap` job. **Code fix merged (PR #81):** a temporary SET grant for the ownership hand-off (revoked afterwards); `public` left with Azure's restricted `azure_pg_admin`; the migrator gets USAGE+CREATE, and bootstrap grants the app USAGE explicitly. CI covers it with an Azure-shaped simulation (non-superuser CREATEROLE admin; restricted owner of `public`). **Recorded as met on 2026-12-08:** the job succeeded on real Azure (issue #83). If a later run fails, stop and report (step 7); don't hand-edit roles. |
| P2 | Release contract end to end | `stm-db-migrate` job (preflight `--for migrate` → `alembic upgrade head` → grants). The API starts with only the runtime credential, and its startup checks pass. |
| P3 | Readiness gates traffic; probes work | Container Apps readiness probe on `/api/v1/ready` |
| P4 | Smoke test passes from outside | `python backend/scripts/smoke_test.py https://<api-fqdn>` from the operator's IP. From any other IP, the request is refused (403). |
| P5 | Logs reach Log Analytics, redacted, with request IDs | Query the workspace for a smoke-test request ID |
| P6 | PITR restore drill (RUNBOOKS §7.2 steps 4–5) | Restore to a new server, point a copy of the migrate job at it, run the §7.1 integrity queries, delete the restored server |
| P7 | Teardown leaves nothing behind | `teardown.py --execute`, then `--verify-gone`, then Cost Management shows no new charges |
| P8 | Client IPs come through the ingress proxy correctly | Login rate limiting should see the operator's IP, not the proxy's. `FORWARDED_ALLOW_IPS` is set to the apps subnet. Confirm from logs, or report that it doesn't hold. |

Not in scope: HA failover (Burstable can't do zone-redundant HA), frontend hosting (same-origin routing needs a front door or a proxy container, which is follow-up work), email, payments, custom domain, real data.

## 2. Resource plan (region `centralus`)

> **Region moved 2026-12-06.** The first Phase 1 deploy in `eastus2` failed only on PostgreSQL: `az postgres flexible-server list-skus` showed this free-trial subscription is restricted from provisioning Flexible Server in East US 2 (also East US and West US 2). Central US and West US 3 were open; the owner chose Central US. The worst-case figures below were researched for East US 2; the preflight re-prices every line from live Central US records before any create.

| Resource | SKU / size | Worst case over 27 days* | Free-account benefit |
| --- | --- | --- | --- |
| Resource group `stm-poc-<suffix>-rg` | — | $0 | — |
| PostgreSQL Flexible Server, PG 16, private access, no HA, 7-day backups | Burstable **Standard_B1ms**, 32 GiB | $11.02 + $3.31 storage | 750 h/month B1MS + 32 GB storage + 32 GB backup, 12 months |
| Virtual network (apps /27, database /28), private DNS zone | — | $0.45 | — |
| Container Apps environment (workload profiles, Consumption only) + API app (0.25 vCPU / 0.5 GiB, **min 0, max 1** replica) + two manual jobs | Consumption | $17.50 if one replica ran 24/7 | 180,000 vCPU-s + 360,000 GiB-s + 2M requests per month |
| Container Registry | **Basic** | $4.50 | 1 Standard registry, 12 months (Basic used for a predictable cost) |
| Key Vault (RBAC, soft delete 7 days, purge protection off) | standard | $0.81 | — |
| Log Analytics workspace, **daily cap 0.1 GB**, 30-day retention | PerGB2018 | $7.45 | Monthly free ingestion allowance (not relied on) |
| User-assigned managed identity, role assignments, budget | — | $0 | — |
| Image builds (`az acr build`) | ACR Tasks | $3.24 | — |
| PITR drill: a second B1ms for up to 6 h/day | Standard_B1ms | $2.75 | Not covered |
| **Total worst case** | | **≈ $51.03** | Expected actual with free benefits: a few dollars |

\*From `infra/azure-poc/cost-plan.json` for 3–29 Dec, ignoring **every** free benefit. **These are planning estimates only** (researched 2026-12-02, mostly from third parties because Microsoft's pricing pages render prices client-side; Log Analytics and ACR planning prices were corrected on 2026-12-04 from the owner's handoff, PR #71. Exact meter identities were reconciled against the public API on 2026-12-05). **The preflight never uses them.** It prices every line from Microsoft's public [Retail Prices API](https://prices.azure.com/api/retail/prices), fetched read-only on the operator's machine. It only ever talks to `https://prices.azure.com/api/retail/prices` (checked on the parsed URL: https, exact host, port 443, exact path, no userinfo), follows no redirects, and refuses any page link or response from anywhere else. Each line names its exact price record: service, product, SKU, meter and unit of measure. Records must be USD, pay-as-you-go (`Consumption`), effective today, and in the line's declared meter region (Central US by default; Private DNS uses the global record whose region field is blank). Ordinary lines require a primary record. ACR Basic, ACR Tasks and Key Vault Operations explicitly name their regional secondary identity and canonical Global primary identity; preflight requires the exact records, primary/secondary flags, a shared meter ID and the same complete tier-price curve, then uses the canonical primary price. Any missing or changed evidence is a refusal; there is no manual price override. Tiered meters use their highest tier, so a free first tier can't understate the worst case. It then refuses if the worst case at those prices exceeds **50% of the remaining credit** the operator entered.

**Why this can't charge the card:** a free account's spending limit is on by default and equals the credit. When the credit is used up, Azure disables the subscription instead of billing. The preflight refuses unless the spending limit reads `On`. **Never remove the spending limit or upgrade to pay-as-you-go for this PoC.** That's the owner's decision alone, and it's out of scope.

## 3. Guardrails

**Enforced in code:**
- `preflight.py` refuses unless all of these hold:
  - the subscription is Enabled, on a free-trial offer (`quotaId` starts with `FreeTrial`) and its spending limit is `On`;
  - all eight resource providers the template uses are registered (App, Consumption, ContainerRegistry, DBforPostgreSQL, KeyVault, ManagedIdentity, Network, OperationalInsights; a test ties this list to the template's resource types);
  - the region is `centralus`;
  - `az postgres flexible-server list-skus` shows the subscription is **not restricted** in that region and offers PostgreSQL 16 and Burstable `Standard_B1ms` (what-if does not check regional offer restrictions);
  - the teardown date is at least 2 days before the credit expires;
  - **every line is priced from exactly matching Retail Prices API records** (identity, USD, Consumption type, unit, current effective date, and primary status in its declared meter region; explicit aliases also require the declared shared meter ID and identical full tier curve), and the worst case at those prices is at most 50% of the remaining credit;
  - a person confirms they checked the portal today (`--confirm-portal-checked`);
  - `--deployment-name` is exactly `stm-poc-phase<N>-<region>-<suffix>` and doesn't already exist in the subscription's deployment history;
  - Phase 1 creates no app or jobs. Phase 2 (`--phase 2 --image-tag <sha>`) previews with `deployApps=true` and creates exactly `stm-api`, `stm-db-bootstrap` and `stm-db-migrate`. It also requires the image tag to be this clean checkout's commit (no untracked files under `backend/`) and to exist in the PoC registry, and all eight Key Vault secrets to exist, be enabled and not be expired (metadata only; values are never read);
  - every `Create` has an exact location: the allowed region, `global` for Private DNS, and none for role assignments, budgets and databases; a missing or malformed location refuses;
  - the what-if preview explicitly reports `Succeeded`, contains only `Create`, `NoChange` or `Ignore` entries (any `Modify`, `Unsupported` or `Delete` is a refusal), only reviewed resource types and SKUs, and nothing outside the exact expected subscription and PoC resource group;
  - the parameters file has no password, uses a valid lowercase suffix and non-zero operator UUID, names a real budget-contact address, and restricts ingress to globally routable IPv4 host addresses (/32).
- The template allows only `centralus`. SKUs are fixed literals. Ingress is HTTPS-only with an IP allow-list and at most 1 replica. PostgreSQL has no public network access. ACR has no admin user and no anonymous pull. Logs have a hard daily cap. Every taggable resource is tagged `stm-poc=true`, `data=synthetic-only`.
- The web app gets only the runtime database credential. The migrator and admin credentials exist only in the jobs that need them (ADR-0007).
- `teardown.py` deletes nothing unless run with `--execute --confirm <exact group name>`. It refuses any group that isn't named `stm-poc-<suffix>-rg` with the PoC tags. It then purges the soft-deleted Key Vault. That vault is found by its exact resource-group path or its expected name, not by tags, which a deleted-vault record may not carry. If Azure's answer can't be read, it reports "not confirmed" rather than success.
- `infra/azure-poc/tests/` covers these refusal paths; CI runs the preflight and teardown suites and checks the compiled template.

**Procedural (the operator follows these; code can't enforce them):**
- Synthetic data only. No real customer, company, phone, address, plate or VIN.
- No DNS or custom-domain changes; use the generated `*.azurecontainerapps.io` address.
- No Marketplace items, support plans or paid add-ons.
- Don't share the API address; it isn't customer-facing.
- Tear down by **29 Dec 2026** at the latest, or as soon as P1–P8 are recorded.

## 4. Validated where

| Item | Local (done) | CI (on the PR) | Needs the Azure subscription |
| --- | --- | --- | --- |
| Preflight and teardown logic, refusal paths | Not run in this review | ✅ [47584106420](https://github.com/punkgenius84/Smarter-Tow-Management/actions/runs/47584106420) (138 tests) | Real `az` output shapes and Retail Prices meter identities (next live run) |
| Template source guardrails | ✅ | ✅ | — |
| Bicep compiles; lint; compiled-template guardrails | ❌ (no Bicep CLI here) | ✅ `az bicep build` | `what-if` against the subscription |
| Image, release contract, smoke test | ✅ (#59 rehearsal) | ✅ container job | P1–P5 |
| Cost | Model only | — | Cost Management actuals |

## 5. Run book

The operator is the owner, or someone the owner names, signed in with an account that owns the subscription. Cloud Shell (Bash) has `az` and Python already. Steps 3, 5 and 10 change Azure; each needs the previous step's output read back to the owner first.

**Step 0. Portal check (the owner, the same day).** In the subscription overview, confirm the offer is the free account/trial, the spending limit is on, the credit remaining and the expiry date. Note them in the PoC log. If anything differs from "free trial, spending limit on, ≥ $100 credit, expiry after the teardown date + 2 days", stop.

**Step 1. Parameters.**
```bash
cd Smarter-Tow-Management   # a clean checkout of the reviewed commit
cp infra/azure-poc/poc.parameters.example.json infra/azure-poc/poc.parameters.json
# Edit: unique lowercase 3-8 character suffix; your globally routable public IPv4 as /32
#   (not the sample documentation IP); your Entra object ID (az ad signed-in-user show --query id -o tsv);
#   a real budget contact email (not an example/test address); budgetStartDate 2026-12-01.
# poc.parameters.json is gitignored. It must not contain the password.
```

**Step 2. Preflight (read-only).** It also fetches today's prices from the Retail Prices API and saves the exact records it used (`--save-prices`); keep that file with the PoC log. If a price record doesn't match a line exactly, the preflight refuses and lists the candidate records for that service. Report them so the line's meter identity can be fixed in a reviewed commit; never loosen the match locally.
```bash
read -rs -p "PostgreSQL admin password: " PGPW; echo   # 16+ chars; unexported shell variable
STM_POC_PG_ADMIN_PASSWORD="$PGPW" python infra/azure-poc/preflight.py --subscription <id> \
  --parameters infra/azure-poc/poc.parameters.json \
  --deployment-name stm-poc-phase1-centralus-<suffix> \
  --credit-remaining <from portal> --credit-expires 2026-12-31 \
  --teardown-by 2026-12-29 --save-prices poc-prices-$(date +%F).json \
  --confirm-portal-checked
```
**Never `export` the password.** `PGPW` stays an unexported shell variable. The `STM_POC_PG_ADMIN_PASSWORD="$PGPW" python …` prefix puts it only in the preflight's own environment, and the preflight strips it from every child process it starts, `az` and `git` alike (a test enforces that every `subprocess.run` passes the scrubbed environment; the what-if gets the password through a 0600 temp file). The create step (`deploy.sh`) prompts for the password itself. Run `unset PGPW` after the preflight.

**Deployment names are unique and never reused:** `stm-poc-phase<N>-centralus-<suffix>`. The preflight refuses any other name, and any name that already exists in the subscription's deployment history (read-only `az deployment sub list`).
Send the printed plan and worst-case draw to the owner. **Stop unless it says `PREFLIGHT PASSED`** and the owner says go.

**Step 3. Phase 1 deploy (core infrastructure, no apps).** Done on 2026-12-07 as `stm-poc-phase1-centralus-a83b6f`. For a new suffix, after a passing Phase 1 preflight and the owner's go:
```bash
bash infra/azure-poc/deploy.sh 1 <suffix> <subscription-id>
```

**Step 4. Secrets** (Key Vault only). Never put a credential in a file in the repo, a command argument, shell history, logs, an issue, a PR or chat. The PostgreSQL admin password is the **existing** one the owner set at Phase 1; the owner types it at the prompt. Never invent or reuse a password for it. If it's lost, stop: resetting it is an Azure change that needs separate approval.
```bash
bash infra/azure-poc/put-secrets.sh <suffix> <subscription-id>
```
`put-secrets.sh`:
- runs with `set -euo pipefail`, so any failed `az keyvault secret set` stops it with a non-zero exit, and it never reports success after a partial write;
- takes the subscription ID as a required argument, passes it explicitly to every `az` call, and refuses before prompting if the active subscription differs;
- refuses an empty password before touching Azure, and reads `postgresHost` from the Phase 1 deployment outputs;
- generates every other value (`secrets.token_urlsafe`);
- prompts for the admin password into an **unexported** shell variable (any inherited `STM_POC_PG_ADMIN_PASSWORD` is unset first), and URL-encodes it through **stdin**, so it never appears in any child process's arguments or environment;
- passes each value to `az` through a 0600 temp file, which a `trap` removes on every exit, along with the sensitive variables.

`tests/test_put_secrets.py` runs it against a fake `az` to check failure propagation, cleanup, and that the password reaches no child process's arguments or environment. If it stops partway, rerun it after fixing the cause: each run sets all eight secrets again with fresh generated values. The Phase 2 preflight checks that all eight secrets exist, are enabled and haven't expired; it reads metadata only, never values.

**Step 5. Build and push the image** from the merged, reviewed commit.

`az acr build` (ACR Tasks) is **refused on free-trial subscriptions**: the owner's run on 2026-12-07 failed with `TasksOperationsNotAllowed`, and a read-only check confirmed no `stm-api` repository was created. Cloud Shell has no Docker daemon, and the owner prefers not to install Docker. **Don't upgrade the subscription**: it's outside the PoC approval. The default route builds in **GitHub Actions** and pushes with a short-lived, dedicated identity.

**Default: GitHub Actions with workload identity federation.** After the owner's explicit go, run in Cloud Shell (it has `az` and `gh`; `gh auth login` first if needed), from a clean checkout of main:
```bash
cd ~/Smarter-Tow-Management && git pull --ff-only
SHA=$(git rev-parse HEAD)                     # full 40-character main HEAD
bash infra/azure-poc/image-build.sh <suffix> "$(az account show --query id -o tsv)" "$SHA"
```
`image-build.sh` refuses **before creating anything** unless:
- `gh` is signed in, main's HEAD is exactly `$SHA`, and the workflow is on main;
- the active subscription matches the one given;
- the registry is `stmpoc<suffix>acr` in `stm-poc-<suffix>-rg`, with its admin user disabled, the expected login server, and role assignment mode `LegacyRegistryPermissions`. ABAC mode is a stop for a separate owner decision; the script never changes the mode;
- the repo uses GitHub's default OIDC subject (no custom claim template);
- the build identity and the GitHub secrets `AZURE_POC_BUILD_CLIENT_ID` / `AZURE_POC_TENANT_ID` **don't already exist**. These names are reserved for this run, so it never adopts, overwrites or deletes anything it didn't create. If an earlier run left them, run the cleanup script first.

It then creates, temporarily:

| Created | Scope | Why |
|---|---|---|
| User-assigned identity `stm-poc-<suffix>-build-id` (tagged `stm-poc=true`) | PoC resource group | A dedicated build identity, separate from the app's runtime identity `stm-poc-<suffix>-id` |
| Federated credential `github-main`: issuer `https://token.actions.githubusercontent.com`, subject `repo:punkgenius84@244138932/Smarter-Tow-Management@1469509261:ref:refs/heads/main` (GitHub's **immutable** format; the repo was created after GitHub's 2026-07-15 rollout, and the IDs are read live from the GitHub API) | That identity | Only this repo's main branch can sign in; no client secret or password exists |
| `AcrPush` role assignment | The PoC registry only | Push and pull images; nothing else in Azure |
| GitHub secrets `AZURE_POC_BUILD_CLIENT_ID`, `AZURE_POC_TENANT_ID` | This repo | Set from stdin; never printed. No subscription ID is stored anywhere |

Next it dispatches `.github/workflows/azure-poc-image.yml` on main with the exact SHA and prints the run URL, then waits for the run. The workflow:
- is `workflow_dispatch` only, runs only on `refs/heads/main`, and refuses unless `GITHUB_SHA` equals the supplied commit;
- has permissions `contents: read` and `id-token: write`, with actions pinned to commit SHAs;
- builds `linux/amd64` from `git archive HEAD backend`;
- exchanges its Entra token for a registry token at ACR's `/oauth2/exchange` (the build identity needs no ARM access or subscription);
- pushes `stm-api:<first 7 hex>`, with retries while the role assignment propagates, and verifies the manifest.

Finally the script verifies the tag with the owner's own `az`, and then **always** runs `image-build-cleanup.sh`, which deletes the role assignment, the identity (taking its federated credential with it) and both GitHub secrets, and **keeps the image**. Cleanup also runs if the script errors or is interrupted after setup started.
- `STEP 5 DONE` prints only if the image is verified **and** cleanup printed `CLEAN`.
- If cleanup can't confirm everything is gone, it prints `INCOMPLETE` with the reasons and exits non-zero. That happens if `gh` isn't signed in, or if an Azure lookup fails for any reason other than a confirmed `ResourceNotFound`. Setup then prints `CLEANUP INCOMPLETE` and `STEP 5 NOT DONE`, and exits non-zero even if the push worked.

**Retrying after an interruption or dropped Cloud Shell:** setup refuses if the build identity or either secret already exists, and never adopts them. Re-authenticate (`az login`, `gh auth login`), then run the idempotent cleanup until it prints `CLEAN`, then retry setup:
```bash
bash infra/azure-poc/image-build-cleanup.sh <suffix> "$(az account show --query id -o tsv)"
```
No subscription, offer, spending limit or provider setting changes. The identity and assignment are free; the build uses a few minutes of GitHub Actions. None of this is part of the Bicep template, so the Phase 2 what-if still shows only the three approved creates. It's cleaned up before Phase 2 anyway, and teardown would remove it with the resource group. Tests: `tests/test_image_build.py` (stateful fake `az`/`gh`, plus static workflow checks).

**Fallback: operator workstation.** If GitHub Actions can't be used, `build-push.sh` does the same build and push from the owner's own computer (needs Docker, Azure CLI and Git; no Azure changes):
```bash
bash infra/azure-poc/build-push.sh <suffix> <subscription-id> <full-commit-sha>
```
It applies the same commit, clean-tree, subscription, registry and role-mode checks, signs in with `az acr login` (Entra), verifies the tag, and logs out and deletes its build context on every exit. Tests: `tests/test_build_push.py`.

The Phase 2 preflight (step 6) runs from a Cloud Shell checkout of the **same commit** and verifies the tag exists in the registry. Use the full 40-character SHA in exact-commit checks; a truncated value was the cause of an earlier false "incorrect Git commit" stop.

**Step 6. Phase 2 deploy (apps and jobs).** Phase 2 uses an **apps-only template path**: with `deployApps=true`, `main.bicep` deploys only `modules/apps.bicep`, which creates `stm-api`, `stm-db-bootstrap` and `stm-db-migrate` and references the environment, runtime identity, registry and Key Vault as `existing`. It does not re-send the resource group, network, PostgreSQL server, registry, vault, identity, environment, logs, budget or role assignments. (On 2026-12-07 the earlier combined template previewed 7 `Modify` rows on Phase 1 resources. Most were what-if noise, but one would have removed a live `Microsoft.Storage` service endpoint from the PostgreSQL subnet, so the preflight correctly refused.) The Phase 2 preview should now list **only the three `Create` rows**. Run from a clean Cloud Shell checkout of the same commit step 5 built (`TAG=$(git rev-parse --short=7 HEAD)`, matching the 7-character tag `build-push.sh` pushed). First run the Phase 2 preflight (read-only):
```bash
read -rs -p "PostgreSQL admin password: " PGPW; echo   # if not already set in this shell
STM_POC_PG_ADMIN_PASSWORD="$PGPW" python infra/azure-poc/preflight.py --subscription <id> --phase 2 --image-tag "$TAG" \
  --deployment-name stm-poc-phase2-centralus-<suffix> \
  --parameters infra/azure-poc/poc.parameters.json \
  --credit-remaining <from portal> --credit-expires 2026-12-31 \
  --teardown-by 2026-12-29 --save-prices poc-prices-$(date +%F).json --confirm-portal-checked
```
On top of the Phase 1 checks, it refuses unless all of these hold:
- the image tag is this checkout's commit, no tracked file is modified, and there are no untracked files under `backend/`;
- `stm-api:<tag>` exists in the PoC registry;
- all eight Key Vault secrets exist, are enabled and haven't expired (metadata only);
- the what-if, run with `deployApps=true imageTag=<tag>`, shows **exactly** `Create` for `stm-api`, `stm-db-bootstrap` and `stm-db-migrate`, and `NoChange`/`Ignore` for everything else.

Any `Modify`, `Delete` or `Unsupported`, any extra or missing create, a create outside Central US or outside `stm-poc-<suffix>-rg`, or a reused deployment name is a refusal. Azure sometimes reports `Modify` noise on existing resources; if so, stop and get it reviewed. Don't edit the guard to get past it. Send the output to the owner, and only after their explicit go:
```bash
bash infra/azure-poc/deploy.sh 2 <suffix> <subscription-id> "$TAG"
```
`deploy.sh`:
- runs with `set -euo pipefail` and exits non-zero if `az deployment sub create` fails;
- refuses bad arguments and an empty password before any Azure call;
- unsets any inherited `STM_POC_PG_ADMIN_PASSWORD` and prompts into an unexported variable;
- JSON-encodes the password through stdin into a 0600 temp parameters file, so quotes or backslashes can't break it, and a `trap` removes that file on every exit;
- takes the subscription ID the preflight checked as a required argument, passes it explicitly to `az`, and refuses before prompting if the active Azure CLI subscription differs;
- uses the same deployment name, region and `deployApps`/`imageTag` values the preflight checked.

`tests/test_deploy_script.py` runs it against a fake `az`. If it fails, don't rerun it under the same name: stop and report the error.

**Step 7. Database roles and schema.**
```bash
az containerapp job start -g stm-poc-<suffix>-rg -n stm-db-bootstrap   # P1, once
az containerapp job start -g stm-poc-<suffix>-rg -n stm-db-migrate     # P2
az containerapp job execution list -g stm-poc-<suffix>-rg -n stm-db-migrate -o table
```
`stm-db-bootstrap` runs `python -m app.db_roles bootstrap` as the Azure administrator (`db-admin-url`). It includes the PostgreSQL 16 fix from PR #81: it temporarily grants itself SET on `stm_migrator` to hand over database ownership, then revokes it. It leaves schema `public` with Azure's restricted `azure_pg_admin`, grants the migrator USAGE and CREATE, and grants the app USAGE explicitly. In the migrate job's log, `WARNING: no privileges were granted for "public"` from `db_roles grant` is expected on Azure and harmless, because bootstrap already granted it.

**Stop, and change nothing else**, if:
- bootstrap fails, especially with `must be able to SET ROLE`, `must be owner of` or `permission denied` (P1);
- migrate fails;
- `python -m app.db_roles check` (run by the app's readiness gate) reports the runtime role as privileged.

Capture `az containerapp job execution list` and the job's log from Log Analytics. Never share secret values; the logs shouldn't contain them. After both jobs succeed, delete `db-admin-url` (`az keyvault secret delete --vault-name "$KV" --name db-admin-url`); it's only needed once. The soft-deleted copy is removed when the vault is purged at teardown.

**Step 8. Verify.** Run `python backend/scripts/smoke_test.py <apiUrl>` (P4), then repeat from a different network and expect it to be refused. Check P5 and P8 in Log Analytics. Create a test company and owner with synthetic data only.

**Later releases (draft, not yet reviewed or run):** moving the PoC to a newer build (for example, Milestone 5's impound permissions) and running `python -m app.role_sync` are drafted in [AZURE_POC_ROLE_SYNC.md](AZURE_POC_ROLE_SYNC.md). Phase 2 here is create-only, so that update step needs review against the live state first.

**Step 9. Optional PITR drill (P6).** Restore to a new server, `stm-poc-<suffix>-pg-restore`, at a time before a recorded synthetic change. Verify as in RUNBOOKS §7.2 step 5, then delete the restored server the same day. Record times and results.

**Step 10. Teardown (P7)** once P1–P8 are recorded, and by 29 Dec at the latest:
```bash
python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-<suffix>-rg            # dry run
python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-<suffix>-rg \
  --execute --confirm stm-poc-<suffix>-rg
python infra/azure-poc/teardown.py --subscription <id> --resource-group stm-poc-<suffix>-rg --verify-gone
```
This deletes all synthetic data, its backups and the secrets. A day later, check Cost Management for no new charges. Record the results in `DEVELOPMENT_LOG.md`.

## 6. Stop conditions

Stop, leave things as they are, and report to the owner if any of these happens:
- the preflight refuses;
- the portal shows anything other than a free trial with the spending limit on;
- a budget alert fires;
- the credit drops faster than the plan predicts;
- Azure asks to upgrade, add a support plan or accept Marketplace terms;
- any step needs a SKU, region or resource type not in this plan;
- bootstrap or migration fails;
- a create step fails (never rerun it under the same deployment name);
- the Phase 2 what-if shows anything but the three expected creates;
- anything would need real data.

## 7. Open questions this PoC answers (or reports as blockers)

*Written before Phase 2 ran. Update (2026-12-27, from issue #83): question 1 is answered (the bootstrap and migrate jobs succeeded on Azure), and question 4 can't be answered from the logs by design. Results for the rest are only what #83 and `DEVELOPMENT_LOG.md` record.*

1. P1: role ownership changes as a non-superuser admin on Azure PostgreSQL 16. The code is handled and simulated in CI (PR #81 and the explicit app USAGE grant): a non-superuser CREATEROLE admin, with `public` owned by a restricted role. The Azure job run is the final proof.
2. Whether Container Apps can resolve Key Vault references with the vault's public endpoint left open (RBAC-only). Restricting the vault's network is a follow-up once P2 works.
3. Whether Cost Management budgets can be created on a free-trial subscription. Microsoft lists Free Trial (`FreeTrial_2014-09-01`) as a supported Cost Management offer and doesn't exclude budgets for it, so a failure is unlikely. If step 3 still fails only on the budget, ARM keeps the other resources; the owner decides whether to continue, and the spending limit still protects the card.
4. P8: whether the ingress proxy addresses fall inside the apps subnet.
5. Free-trial quotas (for example, a regional vCPU limit) for a Consumption environment.
6. Whether the ten price-meter identities in `cost-plan.json` are exact. **Answered 2026-12-06:** the owner's live preflight from `625be3f` priced every line from exact live records with the planned meter IDs. Every future run still re-checks them and refuses on any change.

# Azure PoC: moving to a new build and syncing role permissions (draft)

Plain steps for Wayne. Draft written 2026-12-14. Nothing here has been run on Azure yet.

## Read this first

You can't run the permission command on Azure today. The Azure copy is still running the
older build from 2026-12-08, which has no impound code. Three things have to happen first,
in this order:

1. PRs #93, #94 and #95 get reviewed and merged into main (you or ChatGPT merge, not Claude).
2. A new image gets built from the new main (same GitHub Actions route as step 5 in docs/AZURE_POC.md).
3. The Azure migrate job and the stm-api app get moved to that new image.

Step 3 is the gap: the repo's Phase 2 deploy only creates the app and jobs the first time.
It has no tested "move to a new build" step yet. Part B below is a draft of that step.
Have ChatGPT check Part B against the live Azure state before you run it.

If you only want to try impound, the quickest way is your own computer, not Azure: a fresh
`bash scripts/dev-setup.sh` already gives every demo role the impound permissions, so no
permission command is needed there.

## Part A. Get into Cloud Shell (every time)

1. Open https://portal.azure.com and sign in with the account that owns the subscription.
2. Click the Cloud Shell icon (the `>_` button in the top bar). If it asks, pick **Bash**, not PowerShell.
3. It opens in your home folder. Run these, one at a time:

```bash
az account show --query "{name:name, id:id, state:state}" -o table
RG=stm-poc-a83b6f-rg
az containerapp list -g "$RG" --query "[].{name:name, image:properties.template.containers[0].image}" -o table
```

You should see `stm-api` and the image it runs (`.../stm-api:<7 letters>`). Write down that tag.
That's the build Azure runs now. If the group name or `stm-api` isn't there, stop and tell Claude.

## Part B. Move Azure to the new build (DRAFT, have ChatGPT review first)

Only after PRs #93 to #95 are merged.

1. Build the new image (this is step 5 in docs/AZURE_POC.md, unchanged):

```bash
cd ~/Smarter-Tow-Management && git checkout main && git pull --ff-only
SHA=$(git rev-parse HEAD)
TAG=$(git rev-parse --short=7 HEAD)
echo "$TAG"
bash infra/azure-poc/image-build.sh a83b6f "$(az account show --query id -o tsv)" "$SHA"
```

If it says the build identity or GitHub secrets already exist, run this until it prints
`CLEAN`, then run the `image-build.sh` line again:

```bash
bash infra/azure-poc/image-build-cleanup.sh a83b6f "$(az account show --query id -o tsv)"
```
 If the folder `~/Smarter-Tow-Management` isn't
there, run `cd ~ && gh repo clone punkgenius84/Smarter-Tow-Management` first.

2. Point the migrate job at the new image and run it. The database gets the new tables first:

```bash
ACR=$(az acr list -g "$RG" --query "[0].loginServer" -o tsv)
az containerapp job update -g "$RG" -n stm-db-migrate --image "$ACR/stm-api:$TAG"
az containerapp job start  -g "$RG" -n stm-db-migrate
az containerapp job execution list -g "$RG" -n stm-db-migrate -o table
```

Run the last line again every minute or so until the newest row says `Succeeded`.
If it says `Failed`, stop and send Claude the output. Don't run anything else.

3. Point the app at the new image:

```bash
az containerapp update -g "$RG" -n stm-api --image "$ACR/stm-api:$TAG"
az containerapp revision list -g "$RG" -n stm-api -o table
```

The newest revision should show as running and healthy. If it doesn't, go back by running
the same `az containerapp update` line with the old tag you wrote down in Part A.

Do not run `stm-db-bootstrap` again. It's a one-time job.

## Part C. Add the impound permissions (the actual command)

1. Open a shell inside the running app:

```bash
az containerapp exec -g "$RG" -n stm-api --command sh
```

2. Inside that shell, run a dry run first. It changes nothing:

```bash
cd /srv
python -m app.role_sync
```

Expected output, one line per role that's missing something, like:

```
<your test company> / dispatcher: add impound.manage, impound.view
<your test company> / billing: add impound.view
<your test company> / owner: add impound.manage, impound.release, impound.view
Dry run: nothing was changed. Re-run with --apply to add these.
```

Builds after 2026-12-14 add more lines like these: `payments.*` and `receivables.view`
(Milestone 7, merged) and `notices.view` / `notices.manage` (Milestone 6 groundwork, once
merged). If you see anything other than `impound.*`, `payments.*`, `receivables.view` or
`notices.*` permissions in that list, stop and send it to Claude.

3. If it looks right, apply it:

```bash
python -m app.role_sync --apply
```

It should end with `Added permissions to N role(s).` It only adds; it never removes anything,
and it only touches the built-in roles (owner, dispatcher, billing and so on), not custom ones.
It writes one audit entry per company.

4. Check it worked, by running the dry run again:

```bash
python -m app.role_sync
```

It should now say `Every built-in role already has its template's permissions. Nothing to do.`
Type `exit` to leave the app's shell.

5. In the app (from your allowed IP), sign in as the test owner. You should now see
**Impound lot** in the menu.

## What the repo can't tell me

- Whether the Azure copy is still up. If Azure is having problems, wait; none of this is urgent.
- Which image tag Azure runs now (Part A shows it).
- Whether `az containerapp exec` works for your account today. It worked on 2026-12-08 when the
  test company was made inside `stm-api`. If it fails, send Claude the error.
- Whether the temporary build identity from the first image build was fully cleaned up.
  The script refuses safely if it wasn't, and tells you to run cleanup.
- Part B's update commands have not been through a reviewed PR yet. They're standard Azure CLI
  commands, but have ChatGPT check them against the live state before you run them.

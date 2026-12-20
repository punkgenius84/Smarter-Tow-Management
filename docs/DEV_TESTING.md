# Hands-on testing in a development environment

This is how the owner (or anyone testing) runs the **whole app** — the dispatch web app, the
driver phone view and the API — against a throwaway database, from a browser, with nothing
installed on their own computer. **Synthetic data only**: never enter real customer, vehicle or
payment details here.

It changes nothing in Azure. The Azure PoC (`docs/AZURE_POC.md`) is separate.

## Option A: GitHub Codespaces (recommended)

A codespace is a temporary Linux machine that GitHub runs for you. This repository's
`.devcontainer/` starts the app container plus a private PostgreSQL 16 inside it.

Beginner steps with every click: [CODESPACES_START.md](CODESPACES_START.md).

**Free allowance:** GitHub Free personal accounts include 120 core hours (about 60 hours on
the 2-core machine) and 15 GB of storage a month. Without a payment method, GitHub blocks
further use instead of charging when that runs out. Stop the codespace when you're done
testing (*Code → Codespaces → … → Stop codespace*), and delete it when you no longer need its
data.

1. On the repository page, choose **Code → Codespaces → Create codespace on main**. The first
   start takes a few minutes: it installs the locked Python and npm dependencies
   (`postCreateCommand`), and the editor opens once they're in (`waitFor`).
2. Everything else starts by itself in a terminal each time you open the codespace
   (`postAttachCommand` runs `scripts/dev-start.sh`): it prepares the database (roles,
   migrations, grants), and **on an empty database only** creates *Demo Towing* with owner
   `owner@example.com`, the demo data (two trucks, a driver profile for the owner, two sample
   customers and a **draft** sample rate schedule) and the demo team: `dispatcher@example.com`,
   `billing@example.com` and `driver@example.com` (driver profile included; put them on duty
   under *Drivers & fleet* before assigning). All four share one random password, printed in
   the terminal and kept in `backend/.dev-logins.txt` (git-ignored, owner-readable only;
   `cat backend/.dev-logins.txt` shows it again). Then it starts the API and the web app.
   Keep that terminal open; **Ctrl+C** stops everything. If the app is already running (a
   second window), the script only shows the logins. The database survives stopping the
   codespace; deleting the codespace deletes it.
3. The web app opens in a browser tab (port 5173, "Smarter Tow web app"; also in the **Ports**
   tab). Sign in as `owner@example.com` and set up two-factor.

To create the company yourself with passwords you choose instead, run `bash scripts/dev-up.sh`
on an empty database, then `bash scripts/dev-new-company.sh` and optionally
`bash scripts/dev-demo-team.sh` in a second terminal (both refuse to run outside development
or test).

### Why this is safe to test login security with

The forwarded address is **HTTPS** and private to your GitHub login. `dev-up.sh` runs the API
with `COOKIE_SECURE=true` (`__Host-` cookies) and `TRUSTED_ORIGINS` set to exactly that address,
and the web app reaches the API through its same-origin `/api` proxy. Origin and CSRF checks
work as in production; nothing is relaxed for testing. The only development addition is that
Vite's dev server accepts that one forwarded host name (`VITE_ALLOWED_HOSTS`, set by the
script; a wildcard is refused).

## Option B: your own computer

Needs Docker (for PostgreSQL), Python 3.12 and Node 22. Start the database with
`docker compose up -d db` at the repo root, then run `bash scripts/dev-setup.sh` once and the same
two scripts. On plain `http://localhost` the API uses non-Secure cookies
(`COOKIE_SECURE=false`, see `backend/README.md`); that's for local testing only.

## Walkthrough checklist (synthetic data)

For a first, shorter run, use [FIRST_TEST_SESSION.md](FIRST_TEST_SESSION.md). Report problems on
GitHub with **Issues → New issue → Test feedback**.

Note what works, what's confusing and what breaks, with the time and the screen.

1. **Sign in and two-factor:** sign in, set up the authenticator app (scan the QR code with
   Google Authenticator, Microsoft Authenticator or similar), save the recovery codes, sign out
   and back in with a code.
2. **Rates:** under *Rate schedules*, set your 6-digit approval PIN, then publish the draft
   *sample-starter* schedule. Quoting stays blocked until a schedule is published (fail closed).
3. **New call:** create a tow call for *Sample Customer (Jordan Demo)* with a vehicle and
   pickup/drop-off addresses.
4. **Quote:** calculate an estimate, record the customer's acceptance.
5. **Assign and dispatch:** pick driver *Demo Owner* and truck D-101 or D-201; dispatch.
6. **Driver view:** on a phone (or a narrow browser window), open the same address, sign in,
   switch to the driver view, and step the job through its statuses; record odometer and
   on-scene items.
7. **Invoice and history:** issue the invoice; review the job history and pricing.
8. **Customers:** add a customer, search the directory.

9. **Fleet:** under *Drivers & fleet*, add a truck, take it out of service with a reason and return it,
   and put yourself on or off duty.

10. **Team:** under *Team*, invite a made-up driver (`driver1@example.com`). Copy the link, open it in a
    private/incognito window (or your phone), set a password, sign in as that driver, and work a
    job you assign to them. Try the link a second time: it should refuse.

11. **Driver evidence:** on the driver view, tap *Navigate to pickup*, take a photo (the camera opens on
    a phone), add a note, and capture a customer signature with a finger. Check that the dispatcher sees
    them on the job.

12. **Live GPS:** on the driver's phone, accept a job and turn on *Share my location* (allow the
    browser's permission prompt). Within a minute the dispatcher's *Live drivers* map shows the driver.
    Keep the page open: browsers pause location when the page is closed or in the background.
    **This is foreground-only.** Tapping *Navigate* (which opens the maps app) or locking the phone
    pauses sharing until the page is back in front. Continuous background tracking would need a
    native or hybrid app, which is a separate decision.

13. **Office measurements:** on a dispatched tow job, open *Measurements* in the dispatcher's job panel.
    Enter an odometer reading for the driver (a reason is required), enter a winch or skates report the
    driver phoned in, record deadhead miles and a routing estimate, then correct an odometer reading.
    The corrected one should show as replaced, with who did it and why.

14. **Discount with a PIN:** on a completed job, tick *Give a discount*, enter a percent and a reason,
    choose the approver and have them type their PIN. Try a wrong PIN first: it should refuse without
    saying which part was wrong, and the PIN box should clear. The issued invoice shows the discount.

15. **Member roles and suspension:** under *Team*, press *Manage* on another member. Add or remove a
    role, then suspend them with a reason and check that their next click is refused; reactivate them.
    Try suspending a driver who still has an assigned job: it should ask you to reassign first.

16. **Truck inspection:** on the driver view, tap *Inspect a truck*, pick a unit and answer every item. Mark
    one item *Problem* and tick *Unsafe to drive*: the truck should drop out of service. Back on *Drivers & fleet*,
    try *Return to service*: it should refuse until you open the unit's records and *Mark fixed*.

17. **Truck records:** on *Drivers & fleet*, open a unit's records and add an insurance policy that expires
    within a month and a service with a next due date in the past. Both should show under *Coming due*, the
    service as overdue.

18. **Truck VIN:** add a truck with a VIN whose last digit is changed. It should refuse, then let you save
    it as typed once you tick the confirmation box.

19. **Impound intake:** finish a tow job with a VIN or plate on it (mark it at destination). In the job's
    panel, under *Impound*, enter a lot spot and press *Take into impound*. It should appear on the
    *Impound lot* page with a day count. A job still on the road should say it isn't ready yet.

20. **Holds and release:** on the impound record, place a *Police hold* with a reason. *Release* should be
    replaced by a warning that a hold is active. Sign in as the dispatcher: they can place holds but have no
    *Lift hold* or *Release*. As the owner, lift the hold, type the collector's name, tick the photo ID box
    and release. The record moves to *Released* with the whole history.

21. **Parties:** on the impound record, add an owner with a street, city, state and ZIP and where you got
    them. Try a three-letter state: it should refuse. *Correct* the address with a reason, then *Remove* a
    party with a reason; the list shows only the current ones.

22. **Payments:** on a job with an issued invoice, the *Payments* panel shows the total and balance. Record
    part of it by check with a check number: the status says *Partly paid*. Try an amount over the balance
    and a card number in the reference: both should refuse. As the owner, void the check with a reason
    (it stays in the list, crossed out) and record a refund with a reason. Sign in as a dispatcher
    (`dispatcher@example.com` from `dev-demo-team.sh`): they see the history but can't record
    anything. As `billing@example.com`, recording works but *Void* isn't offered.

23. **Receivables:** the *Receivables* page lists every invoice with money still owed, grouped by how many
    days since it was issued. Pay one in full and it drops off the list.

The map uses OpenStreetMap's public tiles, which are fine for testing. A busy production site should
set `VITE_MAP_TILE_URL` (and `VITE_MAP_ATTRIBUTION`) to a commercial tile provider.

Known gaps at the time of writing (being built next, see issue #83):
pickup and drop-off pins on the map (address lookup isn't connected) and
the Florida compliance workflows (notices, letters, timelines). The impound lot has no storage charges or
stolen-vehicle checks yet, and payments are recorded by hand (no card processor).

**Existing companies and new permissions:** a company created before this release doesn't get new role
permissions (like the impound and payments ones) by itself. Run `python -m app.role_sync` to see what's missing, then
`python -m app.role_sync --apply` to add it (audited). The demo database created by `dev-setup` after
this change already has them.

## Forgot password and email verification

Development never sends real email (`MAIL_PROVIDER=console`, set by `scripts/dev-env.sh`). The
API writes each email to `backend/.dev-api.log` instead. To try it:

1. On the sign-in screen, choose **Forgot your password?** and enter a demo account's email.
2. In a second terminal, run `bash scripts/dev-mail.sh` to print the newest email, and open its
   link in the same browser. Choose a new password; it signs that account out everywhere.
3. Signed in, **Settings → Security & 2FA → Send verification email**, then
   `bash scripts/dev-mail.sh` again and open the verification link.

The links are built from `APP_BASE_URL` (the web app's address) and keep the token after `#`.

## A full day of made-up calls

After you've set your approval PIN and published the demo rate schedule, run
`bash scripts/dev-demo-day.sh` once. It adds about 15 calls in every state, so each screen has
something on it: new, quoted and on-hold calls, one call per driver on the road, finished calls
that are unpaid, partly paid and paid, a motor club account with open invoices (try its
statement), a cancelled call, an unable-to-service call, a paper run-sheet call and an
impounded vehicle with an unpaid hold. It refuses if the company already has calls.

To try the imports, use the made-up files in `docs/samples/` (its README says what each should
show).

## Resetting

To start over with an empty database, delete the codespace and create a new one. On your own
computer: `docker compose down -v` at the repo root (this deletes the local database volume).

## Starting over with a fresh dev database

If the app won't start because the database came from an older branch whose migrations were renumbered (alembic says it can't locate a revision), run `bash scripts/dev-reset-db.sh`, type `RESET`, then `bash scripts/dev-start.sh`. It deletes only the local, made-up demo data and makes new demo logins.

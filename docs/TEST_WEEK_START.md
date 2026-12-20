# Test week, Dec 26 to 29: getting started (one page)

Use this the first time you open the app for test week. It updates your codespace to the
newest code, starts with a clean test database and loads a made-up day of calls. Nothing here
touches Azure, charges a card or sends real email.

## 1. Open your codespace

1. Go to `github.com/punkgenius84/Smarter-Tow-Management`.
2. Press the green **<> Code** button, then the **Codespaces** tab.
3. Press the name of your codespace in the list. If the list is empty, press **Create
   codespace on preview/wayne-test** (pick that branch from the branch menu first) and skip
   to step 3 below once the logins box shows.
4. Wait until the editor opens and the terminal at the bottom shows the logins box.

## 2. Update to the newest code

Click in the terminal at the bottom and type each line, pressing Enter after each one.

1. Press **Ctrl+C** to stop the app that started by itself.
2. `git checkout preview/wayne-test`
3. `git pull`
4. `bash scripts/dev-reset-db.sh` and type `RESET` when it asks. This deletes only the old
   made-up test data, so the new screens start clean.
5. `bash scripts/dev-start.sh`

Wait for the new logins box. The password is new, so copy it again. You can always see it
with `cat backend/.dev-logins.txt`.

## 3. Sign in and turn on pricing

1. Open the app: the **Ports** tab next to *Terminal*, then the globe icon on the row for
   port **5173**. If the page stays blank in Firefox, use a private window, Chrome or Edge.
2. Sign in as `owner@example.com` with the new password. Set up two-factor with your
   authenticator app when it asks, and keep the recovery codes.
3. Go to **Pricing**. Set a 6 digit approval PIN, then publish the sample starter draft
   that's already there (made-up prices). Until a schedule is published, the app won't
   quote, and step 4 won't run.

## 4. Load a made-up day of calls

1. In the codespace, open a second terminal: the **+** at the right of the terminal panel.
   Leave the first one running the app.
2. Type `bash scripts/dev-demo-day.sh` and press Enter.
3. Reload the app. You'll see about 15 calls in every state: new, quoted, on hold, on the
   road, invoiced, partly paid, paid, a motor club account, cancelled, a paper run sheet call
   and an impounded vehicle.

If it says the company already has calls, run step 2.4 and 2.5 again, then this step.

The same password works for `dispatcher@example.com`, `billing@example.com` and
`driver@example.com`. Use a private window for a second login at the same time.

## 5. When you're done for the day

Go to **<> Code → Codespaces → … → Stop codespace**. Your test data stays. Next time, open
the same codespace and it starts by itself; you don't need steps 2 to 4 again.

## If something goes wrong

- **Red error text, no logins box:** type `bash scripts/dev-start.sh` and press Enter.
- **It says it "can't locate revision":** run step 2.4 and 2.5.
- **Wrong password:** `cat backend/.dev-logins.txt` and copy it again.
- **Anything else:** take a screenshot of the screen and the terminal and send it to
  Claude.

Use made-up data only. The day by day checklist is in
[TEST_WEEK_CHECKLIST.md](TEST_WEEK_CHECKLIST.md).

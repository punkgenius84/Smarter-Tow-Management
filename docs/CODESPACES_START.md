# Opening the app in Codespaces (beginner steps)

A codespace is a private computer that GitHub runs for you in your web browser. This
repository is set up so the codespace starts everything by itself: the database, the app,
made-up test data and four test logins. You don't install anything, and nothing you do in it
touches Azure, charges a card or sends anything to anyone.

You need: a computer with Chrome, Edge or Firefox, signed in to GitHub. For signing in to
the app you may also need an authenticator app on your phone (Google Authenticator,
Microsoft Authenticator or similar), because owners have to set up two-factor sign-in.

## The first time (about 10 minutes, mostly waiting)

1. Go to the repository on github.com: `github.com/punkgenius84/Smarter-Tow-Management`.
2. Near the top right of the file list, press the green **<> Code** button.
3. In the box that opens, press the **Codespaces** tab (next to *Local*).
4. Press the green **Create codespace on main**.
   - Until the setup change is merged into `main`, open it from the pull request instead:
     press **Pull requests** at the top of the repository, open the pull request named
     *Dev: demo team...*, press its **<> Code** button, then **Codespaces**, then **Create
     codespace on dev/demo-team**.
5. A new tab opens with *Setting up your codespace*. The first time this takes about 5 to 10
   minutes. Leave the tab open.
6. When it's ready you'll see a code editor (it looks like Visual Studio Code). This file
   opens on the left. At the bottom is a **terminal** panel where the app starts by itself.
   Wait until it shows a box like this:

   ```
   Test logins for this codespace only (made-up accounts, made-up data).
   Password for all four: demo-...

     owner@example.com       (owner: everything)
     dispatcher@example.com  (dispatcher)
     billing@example.com     (billing)
     driver@example.com      (driver)
   ```

   That password is random and only works in your codespace. Select it with the mouse and
   copy it (Ctrl+C). If you lose it, the terminal command `cat backend/.dev-logins.txt`
   shows it again.
7. The app opens in a new browser tab by itself. If it doesn't (pop-up blockers can stop
   it), look for a small message at the bottom right saying the app on port 5173 is
   available and press **Open in Browser**. Or press the **Ports** tab next to *Terminal*
   and press the globe icon on the row for port **5173**.
8. Sign in as `owner@example.com` with that password. Set up two-factor when it asks, and
   save the recovery codes it shows somewhere safe.

Then follow [FIRST_TEST_SESSION.md](FIRST_TEST_SESSION.md) from section 2 (what to try).

**Keep the terminal open while you test.** Closing it stops the app. If you closed it by
mistake, open a new one with **Terminal → New Terminal** in the menu (the ☰ icon at the top
left) and type `bash scripts/dev-start.sh`, then press Enter.

## Next time

Your test data and logins are kept. Go to the repository, press **<> Code → Codespaces**,
and press the name of your codespace in the list. It starts the app again by itself.

## Stop it when you're done (saves your free hours)

GitHub gives personal accounts a monthly free allowance: 120 core hours (about 60 hours on
the standard 2-core machine this uses) and 15 GB of storage. A codespace stops by itself
after about 30 minutes without activity, but stopping it yourself saves hours:

1. Go to the repository, press **<> Code → Codespaces**.
2. Press the **…** next to your codespace and choose **Stop codespace**.

Stopping keeps your data. **Delete** removes the codespace and its test data for good; do
that only when you want a fresh start (a new codespace makes new logins).

## If something goes wrong

- **The terminal shows red error text and no logins box:** click in the terminal, then type
  `bash scripts/dev-start.sh` and press Enter. If it fails again, take a screenshot of the
  terminal and send it to Claude.
- **"The app is already running in another terminal":** that's fine. It means another
  terminal already runs it, and it shows the logins again.
- **The web page says it can't connect:** wait a minute (the app may still be starting),
  then reload. Check the terminal is still open.
- **The web page is completely blank (white):** in the codespace, click in the terminal
  that runs the app and press Ctrl+C to stop it. Then type `git pull` and press Enter, and
  then `bash scripts/dev-start.sh` and press Enter. When the logins box shows, open the
  **Ports** tab and press the globe icon on the row for port **5173**. If it's still blank
  in Firefox, try the same link in a private window, or in Chrome or Edge: strict tracking
  protection can block the cookie Codespaces uses to sign you in to the page.
- **Sign-in says "Untrusted request origin":** stop the app (Ctrl+C in its terminal), type
  `git pull` and press Enter, then `bash scripts/dev-start.sh` and press Enter, and reload
  the page.
- **Sign-in says wrong password:** copy the password again from
  `cat backend/.dev-logins.txt`. It's different in every codespace.
- **It's slow or stuck while setting up:** reload the browser tab once. If it's still stuck
  after 15 minutes, delete the codespace and create a new one.
- **You ran out of free hours:** GitHub stops the codespace instead of charging you,
  unless you added a payment method and a budget for Codespaces.

Use made-up data only: fake names, `555-01xx` phone numbers, made-up plates. Never real
customers, VINs, card numbers or passwords you use elsewhere.

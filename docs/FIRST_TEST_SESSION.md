# First test session (about an hour)

A short, plain run through the app for the owner. It uses made-up data in a throwaway copy of
the app that GitHub runs for you. Nothing here touches Azure, and nothing you do here can
charge a card or send anything to anyone. The full checklist, with every feature, is in
[DEV_TESTING.md](DEV_TESTING.md).

**Use made-up data only:** fake names, `555-01xx` phone numbers, made-up plates. Never real
customers, VINs, card numbers or passwords you use elsewhere.

## 1. Start it (10 minutes, once)

1. On the repository page on GitHub, press **Code**, open the **Codespaces** tab and press
   **Create codespace on main**. A code editor opens in your browser. The first start takes a
   few minutes.
2. At the bottom is a terminal. Paste this and press Enter:
   ```bash
   bash scripts/dev-up.sh
   ```
   Leave that terminal running. It prints the web address when it's ready.
3. Open a second terminal with the **+** button in the terminal panel, and paste:
   ```bash
   bash scripts/dev-new-company.sh
   ```
   Type `demo-towing` when asked, then make up a password of 12 or more characters (twice).
   That's the owner's password.
4. In the same terminal, paste:
   ```bash
   bash scripts/dev-demo-team.sh
   ```
   Make up one more password (12 or more characters, twice). It's shared by three made-up
   staff: `dispatcher@example.com`, `billing@example.com` and `driver@example.com`.
5. Open the **Ports** tab and open port **5173** in your browser (the globe icon). Sign in as
   `owner@example.com`.

**Next time:** open the same codespace from **Code → Codespaces**, then only step 2. Your
test data is still there. When you're done, stop it (**Code → Codespaces → … → Stop
codespace**) so it doesn't use up GitHub's free hours.

## 2. What to try

Write down anything that breaks, confuses you or feels slow. For each check, the line after
it says what should happen.

1. **Two-factor sign-in:** set up the authenticator app when asked, save the recovery codes,
   sign out and back in with a code.
   It should ask for the 6-digit code every time you sign in.
2. **Rates:** under *Rate schedules*, set a 6-digit approval PIN, then publish the
   *sample-starter* schedule.
   Until it's published, the app should refuse to quote.
3. **A tow from start to finish:** under *Drivers & fleet*, press *Put on duty* next to
   **Demo Driver** (the app only assigns drivers who are on duty). Then on the dispatch board, take a call for *Sample Customer
   (Jordan Demo)* with a made-up vehicle and two addresses. Get a quote, record that the
   customer accepted, assign **Demo Driver** on truck D-101 and dispatch.
4. **The driver's side:** on your phone (or a private browser window), open the same address
   and sign in as `driver@example.com` (it asks them to set up two-factor too). Step the job through to *completed*, adding a photo and
   the customer's signature.
   The dispatcher should see each step, the photo and the signature on the job.
5. **Invoice:** back as the owner, open the job and issue the invoice.
6. **Payments:** in the job's *Payments* panel, record part of the bill as a check with a
   check number.
   It should say *Partly paid* and show what's left. Try paying more than is owed, and typing
   a card number in the reference: both should be refused.
7. **Fix a mistake:** void that check with a reason.
   It should stay in the list crossed out, and the balance should go back up.
8. **Receivables:** open *Receivables*.
   The job should be listed with what's owed. Pay the rest and it should drop off the list.
9. **Roles:** in a private window, sign in as `billing@example.com`. They should be able to
   record a payment but not void one. Then as `dispatcher@example.com`: they should see
   payments but not record them, and see no *Receivables* data.
10. **Impound:** take a call to the lot, finish it, and under *Impound* in the job panel take
    the vehicle in with a lot spot. Place a police hold.
    *Release* should be blocked until the hold is lifted. Lift it, tick the photo ID box and
    release.
11. **Your fleet:** under *Drivers & fleet*, add a truck. As the driver, do a truck inspection
    and mark one item unsafe.
    That truck should drop out of service until someone marks the problem fixed.
12. **On a phone:** try steps 4 and 11 on your actual phone, outside if you can.
    Buttons should be easy to hit and text easy to read.

## 3. Reporting problems

On GitHub, open **Issues → New issue → Test feedback** and fill in the form: what you did,
what happened, what you expected, and a screenshot if you have one. One problem per issue
makes each one easy to fix and check off.

If something is badly broken and you can't go on, just tell Claude what you were doing; the
screenshot and the job number are the most useful parts.

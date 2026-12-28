# Test week checklist, Dec 26 to 29

Start with [TEST_WEEK_START.md](TEST_WEEK_START.md) on the first day. Each line says what to
do, then what should happen. Tick what works, and report anything that breaks, confuses you
or feels slow (how to report is at the bottom). Use made-up data only.

## Day 1 (Dec 26): a call from start to finish

- [ ] **Sign in:** sign out and back in as the owner. It asks for your 6 digit code each time.
- [ ] **Look and feel:** black, gold and chrome colors; "Big Jay's Towing and Auto" at the top
      left. Note anything that looks off or hard to read.
- [ ] **New call:** on **Dispatching**, take a tow for a made-up customer and vehicle with
      two addresses.
- [ ] **Route miles:** pick a route. Miles fill in, and you can pick another route.
- [ ] **Quote:** get a quote and record that the customer accepted it. Then change the miles:
      the change is flagged for approval instead of quietly changing the price.
- [ ] **Edit a call:** open the call and press **Edit call**. Fix a typo in the address or
      phone. The change saves, and the call's history shows it.
- [ ] **Assign and dispatch:** put a driver on duty, assign them and a truck, dispatch.
- [ ] **Call the driver:** the open call shows the driver and truck, with a **Call** button
      that dials the driver's phone (add a phone on **Drivers & trucks** first).
- [ ] **Driver side:** in a private window or on your phone, sign in as
      `driver@example.com`. Move the job through each step to completed, with a photo and the
      customer's signature. The dispatcher sees each step.
- [ ] **On your phone:** do the driver steps on your real phone. Buttons are easy to hit.

## Day 2 (Dec 27): money

- [ ] **Invoice:** as the owner, issue the invoice for yesterday's call. Print it: your
      company name and details are at the top.
- [ ] **Payments:** record part of it as a check. It says partly paid and shows what's left.
      Paying more than is owed is refused.
- [ ] **Void:** void that check with a reason. It stays listed, crossed out, and the balance
      goes back up.
- [ ] **Accounts:** open **Accounts**. Unpaid invoices are listed by age (0 to 30 days and so
      on).
- [ ] **Statement:** press **Statement** next to the motor club account. It lists that
      account's open invoices, oldest first, with the total due. Print it.
- [ ] **Reports:** open **Reports**. Try Today, This week, This month and Last month. Calls,
      invoiced, collected and still owed look right against the made-up day. Print it.
- [ ] **Roles:** sign in as `billing@example.com`: opens calls from the board and from
      **Accounts**, sees no dispatch buttons, can issue invoices and record a payment, can't
      void one. As `dispatcher@example.com`: sees payments, can't record them, and sees no
      Accounts or Reports data.

## Day 3 (Dec 28): impound lot and fleet

- [ ] **Storage rate:** on **Company**, set a daily storage rate, say $35.00.
- [ ] **Impound:** open **Impounds** and the made-up impounded vehicle. It shows days held,
      the storage line (rate × days = total, not on the invoice) and what's owed on the tow.
- [ ] **Holds:** the unpaid hold blocks release. Lift it with a reason. Releasing with money
      still owed asks you to tick "Release it anyway". Tick the photo ID box and release.
- [ ] **After release:** the history shows who it went to and what was owed. As the
      dispatcher with no payment access, the amounts don't show.
- [ ] **Who can release:** the dispatcher can't release. On **Users**, give the dispatcher
      the extra **Impound release** role: now they can. A **Manager** can release too.
- [ ] **Take one in:** finish a tow to the lot and take it into impound with a lot spot.
- [ ] **Drivers and trucks:** on **Drivers & trucks**, edit a driver's phone, add a truck.
      As the driver, do a truck inspection and mark one item unsafe: that truck goes out of
      service until someone marks it fixed.

## Day 4 (Dec 29): customers, users and accounts

- [ ] **Customer search:** on **Customers**, search for a made-up customer. Their past and
      current calls and invoices show, with who authorized each tow (like police).
- [ ] **Import:** import the sample files from `docs/samples` (right-click the file in the
      codespace's file list, then **Download**). The preview shows what's new, repeated or
      skipped before anything is saved.
- [ ] **Users:** on **Users**, invite a made-up person and change someone's role. Make
      someone a **Manager**: they can give others **Impound release**, **Dispatcher** or
      **Driver**, but not Manager, Billing or Owner. A person can have more than one role.
- [ ] **Forgot password:** sign out, press **Forgot your password?**, enter
      `dispatcher@example.com`. In the second terminal run `bash scripts/dev-mail.sh`, open
      the link it prints and set a new password.
- [ ] **Company:** add a logo, phone and address on **Company**. They show on a printed
      invoice.
- [ ] **Your call list:** what's missing, in the way, or not how your yard works? Write it
      all down; this is the most useful part.

## Any day: the website tow-request form

Big Jay's website can't reach the codespace, so these steps send made-up requests from the
codespace itself, the same way the website will.

- [ ] **Make a key:** as the owner, on **Company**, find **Website tow-request form** and press
      **Make website key**. Copy the key (it starts with `stmwi_`); it's shown once. Put an
      email under "Email each new request to" and save.
- [ ] **Send two requests:** in the second terminal run
      `bash scripts/dev-web-request.sh` and paste your key when it asks. The key stays hidden
      as you paste, so keep it out of the command itself. Both lines say `201`.
- [ ] **Tow request:** on **Dispatching**, **Web tow requests** shows Test Driver with the
      phone, pickup ("GPS pin from their phone"), drop-off and what happened, and the page
      beeps when a new one lands. To hear it again, run
      `bash scripts/dev-web-request.sh new`, which uses a different made-up phone.
- [ ] **Double-click:** run `bash scripts/dev-web-request.sh` again within 15 minutes. It
      still says `201`, but no second Test Driver shows up: the same phone and pickup inside
      15 minutes counts as one request, and a new website key doesn't change that.
- [ ] **Take as call:** press **Take as call**. The New call form opens filled in. Pick who
      authorized the tow, create it: a normal call appears and the request leaves the list.
- [ ] **Quote callback:** Test Shopper (auto repair) is under **Quote callbacks**, not in the
      tow list. Press **Done**, pick "Called back with a quote".
- [ ] **Dismiss:** run `bash scripts/dev-web-request.sh new`, then press **Dismiss** on that
      request with a reason.
- [ ] **Spam:** `bash scripts/dev-web-request.sh spam` answers `422` with a message about
      links, and nothing new shows on the board.
- [ ] **Alert email:** `bash scripts/dev-mail.sh` shows the newest email the app would have
      sent (in the codespace nothing is really sent).
- [ ] **Replace the key:** press **Replace key** to get a new one, then run the script and
      paste the old key: it answers `401`. Paste the new key and it answers `201`.
- [ ] **Other roles:** the dispatcher sees both lists and can take or dismiss; the driver
      sees neither, and only the owner sees the key box.

## How to report a problem

On GitHub: **Issues → New issue → Test feedback**, one problem per issue. Or just send it to
Claude in this form:

```
Where: (screen name, for example Impounds)
Logged in as: (owner, dispatcher, billing or driver)
What I did:
What happened:
What I expected:
Job number: (if there is one)
```

A screenshot helps most. If something is badly broken and you can't go on, send what you
were doing and a screenshot; you don't need the form.

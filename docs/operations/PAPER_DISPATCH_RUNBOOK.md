# Paper Dispatch Runbook

For dispatchers and the owner. Use it when Smarter Tow Management can't be reached. **Keep a printed copy with the run sheets.**

- **Run sheet:** `/run-sheet.html` in the web app (source: `frontend/public/run-sheet.html`). One US Letter page with two calls per page; black and white. [Preview](run-sheet-preview.png).
- **Related:** `docs/RELIABILITY.md` §3 (manual mode), ADR-0010 (received time and paper references).

## Before an outage (do this now)

1. Print **at least 20 run sheets** and the **current rate sheet**. Reprint the rate sheet whenever prices change.
2. Keep both in an "Outage" folder at the dispatch desk, with: driver and truck phone list, motor-club and police contact numbers, two pens.
3. Make sure every dispatcher has read this page and done the drill below once.

## Switching to paper

Switch when the app or the internet has been unavailable for **5 minutes**, or straight away if a call is waiting.

1. Write the **outage start time** at the top of a sheet. Pick a **sheet letter** for the day (A, then B …). If two dispatchers work at once, each uses a different letter.
2. **Number every call** as *date + letter + line*, e.g. `2026-12-01 A-07`. Never reuse a number, and never skip one silently: if a line is spoiled, write VOID across it.
3. Take the call exactly as usual. Fill the box: time received, caller and callback number, pickup and destination, vehicle, service, **price quoted from the printed rate sheet**, authorization (PO / motor-club / police case #), truck and driver.
4. Dispatch drivers by phone or radio. Drivers read back the call ref. Record the step times and odometer readings they phone in.
5. Cross out mistakes with one line and initial them. **Don't erase.**

## Keeping the sheets safe

- The sheets hold customer names, phone numbers and vehicle details. Keep them in the folder at the desk. Don't photograph them to personal phones or leave them in trucks.
- At the end of the outage, count the sheets and write "Page _ of _" on each.

## Back in the app: enter each call exactly once

1. Write the **app back** time on the sheet.
2. For each call, in ref order:
   1. Check the job board for a job marked **Paper [ref]**. If it's there, the call is already entered: copy its job # into *Entered in app as job #* and move on.
   2. Otherwise choose **New tow call** and tick **"This call was taken on the paper run sheet during an outage"**. Enter the **time received** and the **run-sheet reference** exactly as written, then the rest of the call.
   3. The app refuses a reference that's already used, and says which job has it. That's a duplicate: copy that job #, don't enter it again.
   4. Write the job # the app gives you, your initials and the time in the reconciliation row.
3. Continue each job in the app (estimate, assign, status) as usual. The paper times for later steps stay on the sheet. Add them as a job note if they matter, for example for a dispute.
4. Before invoicing, compare the app's price with the **price quoted** on the sheet. Resolve any difference before issuing. **Never edit an issued invoice.**
5. A second person checks each box against the job and ticks **Done**.
6. File the sheets in the outage folder. Keep them as long as invoices are kept.

## Tabletop drill (no production system needed)

Run it once per dispatcher, then quarterly. About 45 minutes in a test or demo company.

1. **Setup (5 min):** the facilitator hands out a blank run sheet and reads out six scripted calls, including one cancelled call and one call where the caller rings back twice.
2. **Paper shift (15 min):** the dispatcher records all six calls on paper with refs, times and prices from the printed rate sheet. The facilitator also "phones in" two odometer readings.
3. **Recovery (15 min):** the dispatcher enters every call in the app as above. The facilitator deliberately tries to enter one call a second time.
4. **Check (10 min). Pass when:**
   - every paper call appears exactly once, marked *Paper [ref]* with the correct received time;
   - the duplicate attempt was refused and recorded as the existing job #;
   - every reconciliation row has job #, initials and time;
   - prices match the sheet or the differences are written down;
   - no invoice was edited.
5. Write down the time taken, any problems, and the dispatcher's name. Record the result in `docs/DEVELOPMENT_LOG.md` (drill T9 in RELIABILITY §8).

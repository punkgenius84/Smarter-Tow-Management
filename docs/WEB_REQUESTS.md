# Website tow requests

Owner request (2026-12-25): the tow-request form on the company's own website (Big Jay's site is built on Base44) sends each request into Smarter Tow, where a person reviews it. Nothing from the website is ever dispatched on its own.

## How it flows

1. A visitor fills in the website's "Free quote" form and presses Send.
2. The website posts the form to `POST /api/v1/public/web-requests` with the company's website key in the `X-Intake-Key` header.
3. Smarter Tow stores it as a **web request** (not a job) and, if the owner set an alert address, emails it there.
4. It shows on the dispatch board:
   - **Web tow requests** ("come get my car"): the board beeps and can show a browser pop-up. A dispatcher calls the customer, then presses **Take as call**. That opens the normal New call form already filled in (name, phone, email, pickup, drop-off, service, notes, the GPS pin). Creating the call makes an ordinary `source = web` job and marks the request taken.
   - **Quote callbacks**: anything where the visitor picked a shop service (auto repair and the like) or "Just pricing it" under When. These don't go in the tow queue (owner decision, 2026-12-25). Someone calls back with a quote and presses **Done** with a reason. If one turns out to need a truck, **Take as call** works there too.
5. Anything fake gets **Dismiss** with a reason. Every take, dismiss and key change is audited.

## The website key

- The owner makes it on the Company page under **Website tow-request form** (`company.settings.manage`). It's shown once; the server keeps only its sha256. **Replace key** makes a new one and the old one stops working at once. **Turn off website form** refuses every request until a new key is made.
- The key is what names the company. Nothing in the request body can pick a company.
- Keep it in the website's secret settings (a Base44 backend function secret), not in page code. If it does end up in page code, the worst anyone can do with it is add requests to the review queue, inside the budgets below, and the owner can replace it.

## The public endpoint

`POST /api/v1/public/web-requests`, JSON body, header `X-Intake-Key: stmwi_...`.

| Field | Required | Notes |
|---|---|---|
| `name` | yes | up to 120 characters |
| `phone` | yes | US numbers in any common format; stored as +1XXXXXXXXXX |
| `pickup_address` | yes | "Where you are", up to 300 |
| `pickup_lat`, `pickup_lng` | no | from "Use my location"; both or neither |
| `dropoff_address` | no | "Where it needs to go", up to 300 |
| `service` | no | the visitor's pick as shown (e.g. "Towing", "Winching", "Auto repair"); mapped to our service type when we have one, and kept as written |
| `when_needed` | no | e.g. "Right now", "Just pricing it" |
| `vehicle` | no | year/make/model as one line; or `vehicle_year`, `vehicle_make`, `vehicle_model`, `vehicle_color` |
| `email` | no | |
| `problem` | no | "What happened", up to 1000 |
| `website` | no | the hidden anti-spam field; must be empty |

Unknown fields are ignored and never stored.

**Answers:** `201 {"received": true, "reference": "1A2B3C4D", "message": ...}` · `401` bad, missing or turned-off key · `403` a browser page whose origin isn't allowed · `422 {"detail": "..."}` a field the visitor should fix (the message is written for them) · `429` too many requests (`Retry-After`) · `413` body over 16 KiB. On anything but 201 the website should show the phone number.

**Spam protection:** per sending address 20 tries per 10 minutes (bad keys count), per company 20 tries per 10 minutes and 150 per day (every try with a good key counts, even one the field checks or the honeypot refuse), the honeypot (a filled one gets a normal-looking 201 and nothing is stored), no links or HTML in any field, and the same phone and pickup within 15 minutes is the same request (a double-click doesn't make two).

**Browsers:** a request with an `Origin` header must come from an origin in `WEB_INTAKE_ALLOWED_ORIGINS` (comma-separated `https://host` values), which also gets CORS headers. A server-side caller such as a Base44 backend function sends no Origin and needs only the key. No other route allows cross-origin calls.

## Alert email

Set on the same Company page box. Sent after the response with the existing mail setup (`MAIL_PROVIDER=resend`); a mail failure is logged and the request stays queued. It holds the customer's name, phone and location, so use an address only staff reads. The website itself should also email the shop on every submit, so a request still reaches someone if Smarter Tow is down.

## Not built yet

- Phone push notifications (the board beeps and can show a browser pop-up while it's open; the alert email covers a closed laptop).
- A clean-up job for old dismissed requests (they hold names and phone numbers).
- Smarter Tow isn't hosted yet, so a live website can only reach it once it is (or through a temporary public Codespaces port for testing).

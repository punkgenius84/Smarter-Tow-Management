# Towbook reference screenshots (competitor parity)

Added 2026-11-30 at the owner's request. These are screenshots of the owner's own
**free-trial Towbook account**. The goal: Smarter Tow Management must match or beat
every feature shown here.

**Rules for using these:**

- Design and feature reference only. Do not copy Towbook's code, text, layout or
  branding. Build our own version of each feature.
- The browser tabs, bookmarks and taskbar were blacked out before commit. The
  owner's name still shows in Towbook's header; the repo is private.

## What each screenshot shows

| File | Towbook screen | Feature it shows |
| --- | --- | --- |
| `00-signup.jpg` | Signup confirmation | Free-trial signup, emailed login link, 24/7 phone support |
| `01.jpg`, `16.jpg` | Settings → Welcome | Guided setup checklist: company profile, drivers, trucks, accounts, and the full Settings menu |
| `02.jpg` | Pricing → Services & Pricing | Service and storage rate items |
| `03.jpg` | Pricing → Commissions | Per-driver commission % for each rate item (admin fee, dollies, fuel, GOA, jump start, labor, lockout, private property tow, tire service, …) |
| `04.jpg` | Trucks → Manage Trucks | Truck list: name, type, duty class, plate, last odometer; inactive/deleted filters |
| `05.jpg` | Trucks → Inspections | Pre/post-trip inspection forms per truck type |
| `06.jpg`, `07.jpg` | Property Mgmt → Tags | Private-property tow reasons (handicap zone, permit parking, blocking garage, leaking fluids, …) |
| `08.jpg` | Impounds → Impound Lots | Company-owned impound/storage lots with locations |
| `09.jpg` | Impounds → AutoDataDirect | Owner/lienholder lookup and impound letters (Towbook partner integration) |
| `10.jpg` | Impounds → Invoices | Invoice display options: which fields print (VIN, plate, odometer, keys, police hold, signatures, …) |
| `11.jpg` | Dispatching settings | Custom call fields, ticket reasons, required fields, disclaimers, surveys, deadhead mileage, location-based status updates |
| `12.jpg` | Users | Roles: manager, dispatcher, driver, accountant; last login per web/Android/iPhone; no per-user charge |
| `13.jpg` | Impounds → Scheduling & Reminders | Automated impound reminders (paperwork, law-enforcement notices) |
| `14.jpg`, `15.jpg` | Dashboard | Live status counts (scheduled → waiting → dispatched → en route → on scene → towing → destination), 7/30-day metrics (calls, impounds, releases, photo %, arrival time, call time); Accounts menu (statements, revenue report, open balances, email) |

Settings sidebar also lists: Company, Sales Tax, Fuel Surcharge, Storage
Calculations, Truck Expenses, Driver Assignments, Letter Templates, Release
Options, Address Book, QuickBooks Setup, Square Setup, Statements, Roadside.io.

## First-pass gap list (verify before planning)

This list comes from a quick search of `backend/app` on 2026-11-30. It is a
starting point, not a verified audit.

| Area | Our status (unverified) |
| --- | --- |
| Job lifecycle and status counts | Backend lifecycle exists (`job_lifecycle.py`); dashboard metrics screen not built |
| Rate items, pricing, sales tax | Pricing engine and rate sheets exist; fuel surcharge and storage calculation need checking |
| Trucks and driver assignments | `fleet_models.py` and `assignments.py` exist; odometer, inspections and truck expenses missing |
| Invoicing | `job_invoicing.py` exists (API only); print-field options missing |
| Users and roles | Roles and permissions exist; accountant role and per-platform last-login need checking |
| Driver commissions | Missing |
| Impound lots, storage, releases, reminders, letter templates | Missing. Florida lien and notice rules make this a top priority |
| Private-property accounts and tow-reason tags | Missing |
| Custom call fields, required fields, disclaimers | Missing |
| Account statements, open balances, revenue report | Missing |
| Owner/lienholder lookup integration | Missing. Needs a vendor decision by the owner |
| QuickBooks or Square integration | Missing. Deferred, like billing |

Nothing here is authorized to build yet. The owner sets priority.

# GUI Design Blueprint

**Status:** Proposed product/UI direction; documentation only  
**Owner direction:** Dark-first theme, intuitive workflows, ChatGPT to lead the initial GUI blueprint    
**Owner update (2026-12-15):** follow Towbook's *organization* (main menu across the top, a side menu inside Settings, a plain page title with one clear main button), in our own words and look. Colors are the owner's scheme from his shop: black base, safety-yellow accent and main action, brushed-silver secondary, charcoal surfaces, white text, a yellow stripe under the menu bar. All colors live in `frontend/src/theme.css`; a test keeps them out of every other stylesheet. Warnings use orange so they never look like the yellow main action, and red stays for destructive actions only.
**Implementation timing:** Design now; implement dispatch UI in Dispatch Milestone 2, step 6, after the API and core workflows are ready  
**Related:** [Project context](PROJECT_CONTEXT.md), [Dispatch workflow](DISPATCH.md), [Architecture](ARCHITECTURE.md)

This document defines the first coherent interface direction for Smarter Tow Management. It is a practical design specification, not a claim that these screens or components are already implemented. The goal is a calm, professional operations workspace that helps staff make correct decisions quickly without hiding important information.

## 1. Product experience principles

1. **Dispatch first.** The most frequent and time-sensitive work should be reachable immediately.
2. **One workspace, not a maze.** Keep job context visible while staff inspect details, assign resources, update status, or review history.
3. **Progressive disclosure.** Show the information needed for the current task first; put less common fields and advanced controls behind clearly labeled sections.
4. **Readable at a glance.** Use strong hierarchy, restrained color, clear status labels, consistent spacing, and useful empty/loading/error states.
5. **Fast, forgiving data entry.** Sensible defaults, keyboard support, inline validation, draft preservation, and clear confirmation for consequential actions.
6. **Role-aware, not role-confusing.** Navigation and actions reflect permissions, but hiding a control is never a substitute for server-side authorization.
7. **Desktop for coordination; phone for field work.** Do not shrink the desktop dispatch board onto a phone. Give drivers a purpose-built mobile workflow.
8. **No fake live data.** Maps, GPS, ETAs, alerts, and integrations must show their source and freshness. If unavailable, say so plainly.
9. **Accessible by design.** Keyboard navigation, visible focus, semantic labels, sufficient contrast, reduced-motion support, and touch targets sized for real use.
10. **Operational safety.** Destructive, financial, legal, release, and override actions require clear context, permissions, reason capture, and confirmation where appropriate.

## 2. Visual direction: dark-first

Use a dark charcoal/navy foundation rather than pure black. The interface should feel like a modern dispatch console: professional, focused, and easy on the eyes during long shifts. Avoid neon gradients, excessive glass effects, and decorative animations.

### Proposed design tokens

These are starting values for the design system and may be tuned during implementation after contrast checks.

| Token | Proposed value | Use |
|---|---|---|
| App background | `#0B1220` | Main application canvas |
| Sidebar / top chrome | `#101A2B` | Navigation and persistent chrome |
| Surface | `#162235` | Cards, panels, menus |
| Raised surface | `#1D2B40` | Dialogs, hover/selected surfaces |
| Border | `#2B3B52` | Quiet separators and outlines |
| Primary text | `#F3F6FB` | Main text |
| Secondary text | `#A9B7C9` | Supporting text |
| Muted text | `#7F91A8` | Metadata, timestamps |
| Primary action | `#3B82F6` | Main buttons and selected navigation |
| Success | `#22C55E` | Available, completed, healthy |
| Warning | `#F59E0B` | Waiting, needs attention |
| Danger | `#EF4444` | Urgent, blocked, failed, destructive |
| Info | `#38BDF8` | Informational status |

Use color with text and/or icons; never communicate job state by color alone. Status colors must remain consistent throughout the application. Reserve bright colors for meaningful signals, not decoration.

### Theme behavior

- Dark is the default theme.
- A light theme may be added later using the same semantic tokens; do not hard-code colors into individual components.
- Remember a user's theme preference only after a real account preference mechanism exists.
- Respect operating-system reduced-motion settings. Motion should clarify transitions, never delay work.

## 3. Application shell and navigation

### Desktop shell

- **Left sidebar:** persistent, collapsible navigation with icon + label. On wide screens it can expand; on smaller screens it collapses to an icon rail with accessible tooltips.
- **Top bar:** current company/workspace, global search, quick-create action, notifications, help, and user/profile menu. Keep the active company visible; users with multiple memberships must be able to switch companies deliberately.
- **Main content:** page title, short context/subtitle, primary action, then task-focused content.
- **Context panel/drawer:** use a right-side drawer for quick inspection or lightweight edits when it avoids losing the current board position. Use a full detail page for complex workflows.
- **Global feedback:** consistent toast/inline feedback for success, failure, offline state, and stale data. Important failures remain visible until resolved.

### Navigation groups

1. **Overview**
   - Dashboard
   - Dispatch
2. **Operations**
   - Jobs
   - Customers
   - Drivers
   - Fleet
3. **Yard & Compliance**
   - Impound Inventory
   - Liens & Notices
   - Auctions
4. **Money**
   - Estimates & Invoices
   - Payments
   - Pricing
5. **Insights**
   - Reports
6. **Administration**
   - Users & Roles
   - Company Settings
   - Integrations

Only show destinations the signed-in user is allowed to access. Keep the labels plain and predictable. Do not put every future module in the MVP navigation before it has a working destination; unreleased areas can remain out of the way.

## 4. Dashboard: operations at a glance

The dashboard should answer: **What needs attention right now?**

### Desktop layout

1. **Header row**
   - Greeting or neutral time-of-day heading
   - Current company
   - Date/time context
   - Primary action: **New Tow Call**
2. **Compact KPI strip**
   - Active jobs
   - Calls awaiting dispatch
   - Drivers on duty
   - Trucks available
   - Items needing attention
3. **Main two-column workspace**
   - Larger area: live dispatch map when a supported map provider and location data are available; otherwise show a useful dispatch overview rather than an empty map.
   - Secondary area: urgent/undispatched job queue with age, service type, pickup area, and current state.
4. **Lower activity section**
   - Recent job events
   - Exceptions and unresolved alerts
   - Optional shift summary

Keep KPI cards compact and actionable. Selecting a KPI should take the user to the corresponding filtered view. Never invent map markers or show stale driver locations as live.

### Dashboard empty states

- No jobs yet: explain how to create the first call and provide the New Tow Call action.
- No drivers on duty: show this as an operational condition, not a blank card.
- Map unavailable: explain why and retain the job queue.
- No alerts: show a quiet “All caught up” state without celebratory clutter.

## 5. Dispatch board: the primary work surface

The dispatch board is the heart of the product and should be optimized for a busy dispatcher using a desktop or large tablet.

### Default layout

- **Top controls:** date/shift, search, service-type filters, status filters, refresh/freshness indicator, and New Tow Call.
- **Job queue/list:** sortable rows or compact cards showing job number, customer, service, pickup area, age, status, assigned driver/truck, and priority/attention flags.
- **Map:** adjacent panel showing jobs and resources only when location data is available and current. Selecting a job in the list highlights it on the map and vice versa.
- **Details drawer:** selecting a job opens a contextual summary with customer/vehicle, pickup and destination, quote status, event timeline, and actions allowed to the current role.
- **Assignment surface:** show available drivers and trucks with suitability, duty/service state, and conflicts. Unknown suitability must be labeled unknown; do not make it look approved.

Provide list-first and map-first viewing options, but keep the same underlying filters and selection. On narrower screens, use tabs or a stacked layout rather than squeezing the map and queue into unreadable columns.

### Dispatch interaction rules

- New calls should be creatable without navigating through multiple unrelated pages.
- Keep a selected job selected when filters or details are adjusted where possible.
- Make stale data obvious and offer a safe refresh.
- Conflicts must be explicit: explain which driver/truck is busy or unsuitable and why.
- Queue order and active assignment state must be visually distinct.
- Do not allow a drag-and-drop gesture to silently dispatch, cancel, or reassign a job. If drag interactions are later introduced, they must end in a review/confirmation step and call the same authorized server operation as buttons.
- Every important state change should show the result and remain visible in the job timeline.

## 6. New Tow Call: fast intake

Use a guided single-page form with clear sections, not a long unstructured form or a multi-screen wizard for ordinary calls.

### Suggested sections

1. **Caller**
   - Search existing customer/contact
   - Create a new customer inline when permitted
   - Caller name and callback number
2. **Service**
   - Tow, jump start, lockout, tire change, fuel delivery, or winch-out
   - Urgency/priority where supported
3. **Vehicle**
   - Year/make/model when known
   - Color, plate/state, VIN optional at intake
   - Vehicle condition and special loading notes
4. **Locations**
   - Pickup address and destination (destination may be pending)
   - Access instructions and landmarks
   - Validate addresses when a geocoding provider is configured; allow manual correction
5. **Estimate**
   - Show applicable rate schedule and line-by-line estimate
   - Clearly distinguish estimate from final invoice
   - Explain included miles and additional mileage; with Big Jay's rate sheet a tow is $125 including the first 5 loaded miles and $5.00 per additional loaded mile, so 10 miles displays $150 (plus any deadhead, winching or skates/dollies, each shown as its own line)
6. **Review**
   - Concise summary and create/save action

Allow saving an incomplete call as a draft if the backend supports it. Mark unknown fields as unknown or not provided; do not fabricate values. The interface must not imply that a quote is accepted until the customer acceptance is recorded.

## 7. Job detail workspace

A job should have one dependable home. Use a full page for the full record, with a compact header and tabbed or sectioned content.

### Header

- Company-specific job number
- Current status with text label
- Customer and service type
- Assigned driver/truck
- Primary next action appropriate to current status and permissions
- Version/stale-data conflict feedback where relevant

### Sections

- **Overview:** customer, contact, service, pickup/destination, vehicle(s), operational notes.
- **Assignment:** driver, truck, suitability result, queue position, override reason if applicable.
- **Pricing:** estimate/accepted quote/final calculation, line items, rate schedule/version, immutable snapshot indicator.
- **Timeline:** append-only job events in chronological order, actor and timestamp, with reason/source where applicable.
- **Files & Evidence:** photos, signatures, documents, later milestone.
- **Internal Notes:** role-authorized notes clearly distinguished from customer-visible updates.

Use a sticky compact action area on long pages where useful. Do not put irreversible actions beside routine actions without visual separation and confirmation.

## 8. Driver mobile experience

The driver experience is a purpose-built mobile web/PWA surface, not the desktop sidebar compressed onto a phone.

### Driver home

- Clear on-duty/off-duty state if enabled.
- One prominent active job card.
- Separate queued jobs list.
- Next action and current job status in plain language.
- Large buttons with at least 44px touch targets.
- High contrast in daylight; avoid dense tables.

### Job screen

Show only what a driver needs for the current task:
- Job number and service type
- Customer name and call-back number, subject to permissions
- Vehicle description
- Pickup and destination with tap-to-open navigation links
- Access instructions and dispatcher notes
- Relevant safety/suitability warnings
- Large, explicit status action (Accept, Decline, En Route, Arrived, Loaded, At Destination, Complete, as allowed by service type)
- Add note/photo/evidence actions when implemented

Ask for confirmation on consequential or ambiguous actions. Require a reason for decline, unable-to-service, or other reason-bearing transitions. Handle poor connectivity honestly: show pending/offline changes and do not display a status as saved until the server confirms it. Idempotency keys should prevent duplicate submissions on retry.

### Mobile navigation

Keep it minimal: My Jobs, History, Profile/Availability. Avoid exposing office administration modules to drivers unless a specific permission and workflow requires them.

## 9. Other module patterns

Reuse the same shell, filters, list/detail pattern, status chips, event history, and form behavior across modules.

- **Customers:** searchable directory, customer detail, contacts, account/rate links, job history.
- **Drivers:** availability/on-duty state, assigned/queued jobs, contact details, profile and activity.
- **Fleet:** truck status, class/capacity/equipment, inspections and maintenance; distinguish available from suitable.
- **Impound inventory:** intake, vehicle identity, lot location, holds, storage, photos, custody history. Prominent hold indicators.
- **Liens & notices:** chronological checklist with source/legal-rule version and human review. Never present a deadline or notice as legally validated until verified and configured.
- **Auctions:** status, scheduled dates, evidence, proceeds, approvals; no automatic legal disposition.
- **Pricing:** effective-dated schedules, clear inheritance/override display, preview calculator, approval history.
- **Invoices/payments:** immutable invoice view, balance/payment history, refunds/credits behind explicit permission and confirmation.
- **Reports:** saved filters, date ranges, export permissions and clear timezone context.
- **Settings:** grouped by company, users/roles, notifications, integrations, and operational preferences.

## 10. Search, notifications, and global actions

- Global search should search only records the user is authorized to see and identify result type (job, customer, vehicle, invoice).
- Quick-create should expose only actions available to the user's role.
- Notifications should be actionable and grouped by urgency; avoid turning every job event into an alert.
- Show notification source and timestamp. Mark read/unread without losing the ability to inspect the underlying record.
- Provide a command/search palette later if it materially improves keyboard-heavy dispatch work; do not make it the only navigation method.

## 11. Responsive behavior

| Viewport | Expected behavior |
|---|---|
| Wide desktop | Expanded sidebar; dispatch queue and map side-by-side; details in drawer |
| Small desktop / laptop | Collapsible sidebar; compact KPIs; list remains primary if map space is limited |
| Tablet landscape | Queue/map split where practical; larger touch targets; detail drawer may become full panel |
| Tablet portrait / phone (dispatcher) | Job list first; map and details as separate tabs/panels |
| Phone (driver) | Dedicated driver home and job workflow; no dense grid/table |

Avoid horizontal scrolling for primary workflows. Tables may scroll within their own bounded region only when there is no better responsive representation.

## 12. Shared component library

Build a small, consistent component system rather than styling each screen independently:

- App shell, sidebar, top bar, page header, breadcrumbs
- Buttons (primary, secondary, quiet, danger), icon buttons with accessible labels
- Text fields, selects, autocomplete, date/time controls, address/phone inputs
- Cards, data tables, responsive list rows, tabs, drawers, dialogs
- Status badge/chip with text + icon
- KPI tile, empty state, loading skeleton, error panel, offline/stale indicator
- Timeline/event row, confirmation panel, inline validation
- Map container with explicit loading/unavailable/stale states

Use semantic tokens for color, spacing, radius, typography, elevation, and focus. Prefer a restrained radius scale and consistent spacing over one-off values.

## 13. Accessibility and operational resilience

- Meet WCAG 2.2 AA contrast targets where applicable; verify actual rendered colors rather than assuming token pairs pass.
- Full keyboard operation and visible focus for every interactive element.
- Do not rely on hover to reveal essential actions.
- Use labels and helpful error text; announce asynchronous status changes to assistive technology.
- Support zoom and text resizing.
- Make offline, retrying, stale, and failed states distinct.
- Preserve form input after recoverable errors.
- Prevent duplicate submissions and explain optimistic-lock conflicts without discarding user work.
- Confirm destructive or legally/financially consequential operations and record reasons in the server-side workflow.

## 14. Implementation sequence

Design can proceed in parallel with backend work, but UI implementation should follow the agreed API and domain sequence.

1. **Now — blueprint:** agree the shell, dark theme, navigation, dashboard, dispatch board, job detail, and driver mobile patterns.
2. **After dispatch data/API steps are ready:** implement customers/jobs screens against stable typed API contracts.
3. **After state machine and assignment services:** implement dispatch board actions, queue/assignment visibility, conflict handling, and job timeline.
4. **After pricing linkage:** wire estimate/quote/invoice snapshot views.
5. **Driver milestone:** implement phone-first assigned/queued jobs and server-confirmed status updates.
6. **Later modules:** fleet depth, impounds, liens/notices, auctions, billing, reports, and integrations as their backend workflows and legal/provider requirements are validated.

Do not build a fake interactive dashboard with hard-coded live jobs or pretend maps/GPS are connected. A static design prototype may use clearly labeled sample data, but production screens must use real API contracts and truthful loading/error states.

## 15. Open questions to resolve during implementation

- Which map/geocoding provider is approved and what location freshness can be guaranteed?
- Which notification channels are enabled (in-app, email, SMS) and for which events?
- Which fields are mandatory for each service type and customer/program?
- Should the office dashboard open on Dashboard or Dispatch by default per role?
- Which company branding elements (logo, accent color) can be customized without breaking status semantics?
- Which accessibility and browser/device support targets are required for the first deployment?

These questions should be resolved when the relevant workflow is implemented; they do not block adopting the dark-first layout and core interaction principles now.

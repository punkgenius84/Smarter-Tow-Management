# Frontend

React + TypeScript client for Smarter Tow Management.

## Local development

For a one-command stack (database, API and web app) in GitHub Codespaces or on your own machine, see [`docs/DEV_TESTING.md`](../docs/DEV_TESTING.md). The manual steps:


1. Start the FastAPI backend on `http://127.0.0.1:8000`.
2. Configure the backend's `TRUSTED_ORIGINS` to include the frontend origin (normally `http://localhost:5173`) and set the appropriate development cookie settings.
3. Run `npm install`, then `npm run dev`.
4. Vite proxies `/api/*` to the backend. Override the target with `VITE_API_PROXY_TARGET` if the API runs elsewhere.

The browser client uses same-origin requests with the server-issued HttpOnly session cookie. It keeps the CSRF token in memory and reacquires it from `GET /api/v1/auth/me` after a page reload. Do not persist session secrets or CSRF tokens in local storage.

## Current implemented screens

- Sign-in with pre-auth CSRF protection.
- TOTP sign-in verification, including one-time recovery-code use.
- Account security page for MFA status, recovery-code regeneration, and two-factor disable/re-enrollment.
- Server-provided `Retry-After` countdowns for throttled requests; the client does not automatically retry.
- Company-admin TOTP enrollment with an in-browser QR code and one-time recovery-code display.
- Active company membership chooser (only companies returned by the authenticated API are shown).
- Initial desktop dispatch overview and a phone-first assigned-job view. Driver-only accounts land in the phone view; a dispatcher or owner who also has a driver profile gets a **My driver jobs** page for their own assignments (the server decides which jobs are theirs).
- Tow-call intake, estimate calculation, explicit customer-acceptance recording, driver/truck assignment, dispatch, and driver status progression through the existing API.
- Only service types with configured company rates are offered for quoting; unpriced services fail closed.

The dispatch UI intentionally shows an unavailable map state. No map provider, live GPS feed, notification service, account provisioning, or password recovery has been connected yet. Company membership and every job/resource operation remain server-authorized; client-side navigation is not an access-control boundary.

## Checks

- `npm test` — frontend unit tests.
- `npm run build` — TypeScript and Vite production build.

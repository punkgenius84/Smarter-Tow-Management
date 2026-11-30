# Frontend

Reserved for the React + TypeScript web client proposed in `docs/ARCHITECTURE.md`.

The frontend is a presentation layer, not a security boundary. It must obtain company context from authenticated server capabilities and must never rely on hidden buttons or client-side tenant filters for authorization. Build responsive office and driver workflows from shared design primitives.


## Step 6B frontend implementation (in progress)

The current React client includes:
- Cookie-based sign-in and the pending-session authenticator/recovery-code step.
- Account security screens for TOTP enrollment, confirmation, one-time recovery-code display/regeneration, and disable.
- A company workspace entry point, API-backed dispatch job list, job detail/history, new-call intake, and a mobile driver job view.
- Responsive dark-first styling and visible API errors/loading states.

Configure `VITE_API_BASE_URL` to the backend origin when the frontend and API are hosted separately. When served from the same origin, leave it unset.

Important current limitations:
- The API does not yet expose a list of the signed-in user's company memberships, so this first pass asks the user for a company UUID. The server still validates membership on every request; knowing an ID grants no access.
- Authenticator setup currently shows the manual setup key and provisioning URI; a locally rendered QR code is still to be added. Do not send the TOTP provisioning URI to a third-party QR service.
- Dispatch assignment controls, pricing/quote workflows, and full lifecycle-specific action filtering are not complete. The UI delegates all authorization and transition validation to the API and displays server rejections rather than pretending an action succeeded.
- This first pass has not yet been run through the frontend build/test workflow; CI is required before merge.

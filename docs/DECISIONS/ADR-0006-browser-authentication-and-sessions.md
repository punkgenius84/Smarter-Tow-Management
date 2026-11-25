# ADR-0006: Browser Authentication and Server-Side Sessions

- **Status:** Accepted by project owner on 2026-11-24; implementation in progress.
- **Date:** 2026-11-24
- **Author:** ChatGPT
- **Depends on:** ADR-0004 tenant identity foundation (merged in PR #1).

## Context

The tenant schema now provides users, company memberships, roles, permissions, and append-only audit events. It deliberately does not expose login, session issuance, password reset, or tenant provisioning. Authentication must establish a verified user identity; tenant membership and authorization must then be resolved server-side for every request.

The application is a browser-first React + FastAPI product. A browser session is preferable to placing bearer tokens in browser storage for this first-party web client.

## Proposed decision

1. **Password hashing:** use a maintained Argon2id implementation through a supported high-level library (proposed Python dependency: `pwdlib[argon2]`). Never implement password hashing primitives directly. Verify algorithm parameters and upgrade hashes on successful login when the library indicates rehash is needed.
2. **Session model:** use opaque, cryptographically random session secrets in cookies. Store only a SHA-256 hash of the high-entropy secret in PostgreSQL. Session records include user, creation time, expiry, last-seen time, revocation time, and security metadata needed for auditing; never store the raw cookie secret. Throttle sliding idle-expiry refreshes to avoid per-request writes.
3. **Cookie policy:** `Secure`, `HttpOnly`, `SameSite=Lax`, host-only cookie, path `/`, no Domain attribute. Production must use HTTPS. Cookie name should use the `__Host-` prefix in production.
4. **Session lifecycle:** issue a new secret at login; rotate on privilege-sensitive transitions; revoke on logout, password change/reset, user disablement, and security-sensitive membership/role changes. Enforce both idle and absolute expiry. Validate the session and active user on each authenticated request; do not trust client-supplied user or company IDs.
5. **CSRF:** require a short-lived pre-session CSRF token bound to a same-site pre-auth cookie for login, plus a session-bound synchronizer token for authenticated state-changing requests. Compare tokens in constant time and validate exact request Origin against configured trusted origins; reject missing Origin. GET/HEAD/OPTIONS must not mutate application state. CORS must use explicit origins and credentials only where required.
6. **Tenant resolution:** authentication yields only a verified user identity. A separate dependency resolves the requested company membership using `load_active_membership()` and constructs `TenantContext`. The company selector is untrusted input and never grants access by itself.
7. **Authorization:** every protected service/action must check an explicit permission for the resolved tenant and object. Authentication is not authorization. Platform-admin authority is resolved separately and audited; a company role cannot grant platform permissions.
8. **Abuse controls:** apply shared PostgreSQL account/IP login throttling before password hashing, bound concurrent Argon2 work, use a dummy Argon2 verification for unknown/inactive users, enforce a 1,024-byte password input limit, and use generic login failure messages. Never trust arbitrary forwarded IP headers. Never log passwords, raw session tokens, reset tokens, or CSRF secrets.
9. **Recovery/MFA:** password reset and recovery are separate, audited workflows with single-use, expiring tokens. MFA is required for platform super-admins and should be required for company administrators before production. Do not silently treat this initial session foundation as satisfying MFA.
10. **Testing:** use PostgreSQL-backed integration tests for session persistence/revocation and migrated schema; test cookie attributes, expired/revoked sessions, disabled users, session fixation/rotation, CSRF rejection, Origin rejection, cross-tenant context resolution, and role-change revocation. Add tests for password-hash verification and rehashing without storing plaintext.

## Data model proposal

A tenant-independent `user_sessions` table:
- `id` UUID primary key;
- `user_id` FK to users with restrictive deletion behavior;
- `secret_hash` unique, non-null;
- `created_at`, `last_seen_at`, `idle_expires_at`, `absolute_expires_at`;
- nullable `revoked_at` and bounded `revoke_reason`;
- optional `user_agent` summary and keyed/hash-based network metadata only if a documented security need justifies collection.

Session rows must not contain raw credentials. Retention and cleanup must be bounded. Audit security events without recording secrets.

## Explicit non-goals for this increment

- Public self-service signup.
- Email delivery or password-reset delivery provider.
- Social/OIDC login.
- MFA enrollment UX (but architecture must not block MFA and privileged accounts must not be production-enabled without it).
- Company provisioning and role-template copying.
- Full permission policy engine.
- PostgreSQL RLS activation; design and test it separately after transaction/pool context behavior is proven.

## Consequences and risks

- Server-side sessions provide immediate revocation and avoid browser local-storage bearer tokens, at the cost of a database lookup on authenticated requests.
- Session secret hashing limits damage from a read-only database disclosure, but application/database write compromise remains serious.
- CSRF and Origin controls must be tested with the actual frontend deployment topology.
- Session idle/absolute durations are policy choices to confirm before production.
- A future native/mobile client may need a separate token-based flow; do not weaken browser cookie controls to accommodate it.

## Owner decisions requested

1. Approve opaque PostgreSQL-backed browser sessions and Argon2id password hashing as the first-party web authentication baseline.
2. Approve `SameSite=Lax` + synchronizer-token CSRF + strict Origin validation.
3. Set initial session durations to 30-minute idle expiry and 12-hour absolute expiry (configurable by environment/company policy).
4. Company-admin MFA is a production launch blocker; platform super-admin MFA is mandatory.

Implementation is authorized for the bounded authentication/session foundation. Production launch remains blocked until MFA, recovery, operational controls, and the security release gates are completed.


## Implementation review addendum (2026-11-24)

Claude's independent review identified login CSRF, timing-based account enumeration, shared rate limiting, Argon2 resource exhaustion, production cookie configuration, and per-request session-write amplification. The current implementation adds pre-session CSRF, strict Origin checks, shared PostgreSQL account/IP counters, bounded Argon2 concurrency, dummy verification for unknown/inactive accounts, production configuration guards, and conditional one-minute idle refresh using database time.

Remaining owner/product policy decision: driver session idle/absolute durations may need a separate shift-aware policy. The current 30-minute idle / 12-hour absolute policy is the approved office default; do not silently extend driver sessions until a policy is agreed.

The implementation is not production-ready until MFA, password recovery, credential bootstrap, permission enforcement, deployment proxy/CORS review, and session/rate-limit retention operations are completed and tested.

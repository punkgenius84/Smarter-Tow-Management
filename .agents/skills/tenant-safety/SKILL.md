---
name: tenant-safety
description: Use for any change touching authentication, company membership, authorization, database queries, tenant-owned records, files, reports, search, caches, background jobs, integrations, or platform administration.
---

# Tenant Safety Skill

## Required mental model
Every company is a security boundary. A valid user session does not automatically grant access to every company or every record.

## Review sequence
1. Identify the authenticated actor.
2. Resolve active company membership on the server.
3. Check the exact permission required for the action.
4. Scope the resource lookup by authorized tenant.
5. Enforce ownership again in service/data operations.
6. Ensure related records, files, exports, counts, and background work preserve the same scope.
7. Emit an audit event for privileged or sensitive actions.

## Required tests
- Tenant A cannot fetch, list, search, count, update, delete, or export Tenant B data.
- Changing a URL, body, query, or header tenant ID does not bypass authorization.
- A user removed from a company loses access immediately according to session policy.
- Background jobs and webhook processing cannot cross tenant boundaries.
- Object-storage links cannot be reused across tenants.
- Platform support access is explicit, scoped, time-bound, and audited.

Never weaken these checks to make a test pass. Report any untested path as a release blocker or explicit limitation.

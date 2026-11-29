"""Dispatch HTTP API (step 6A): thin, tenant-scoped routes over the domain services.

Every route lives under ``/api/v1/companies/{company_id}``. The company in the path is only
a **candidate**: each request resolves an active membership server-side
(``load_active_membership``, ADR-0002 / ADR-0006 §6), so a URL never grants access by itself.
Mutations also require the session's CSRF token and a trusted ``Origin``. Permissions,
driver-assignee scoping, optimistic versions and idempotency are enforced by the services;
handlers only translate HTTP to service calls and commit on success.
"""

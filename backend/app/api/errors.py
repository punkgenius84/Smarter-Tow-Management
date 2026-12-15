"""Map domain errors to safe HTTP responses.

Service messages are written for users and contain no secrets, so they're returned as
``detail``. Anything unexpected falls through to FastAPI's generic 500 (no internals leak).
Starlette picks a handler by walking the exception's MRO, so the "not found" subclasses are
registered explicitly (``JobNotFound``'s MRO reaches ``JobError`` before ``NotFound``).
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.assignments import AssignmentRejected
from app.authz import PermissionDenied
from app.company_profile import CompanyProfileError
from app.data_import import DataImportError
from app.errors import NotFound
from app.fleet import FleetError, FleetNotFound
from app.geocoding import GeocodingUnavailable
from app.invites import InviteError, InviteUnavailable
from app.jobs import JobConflict, JobError, JobNotFound, StatusChangeRejected
from app.mfa import MfaError, MfaRequired
from app.rate_limits import RateLimited
from app.routing import RoutingUnavailable
from app.tenant import TenantAccessDenied


def _json(status: int, detail: str, **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail, **extra})


def install_error_handlers(app: FastAPI) -> None:
    async def not_found(_: Request, exc: Exception) -> JSONResponse:
        return _json(404, str(exc))

    async def forbidden(_: Request, exc: Exception) -> JSONResponse:
        return _json(403, str(exc) or "Not allowed.")

    async def tenant_denied(_: Request, exc: Exception) -> JSONResponse:
        return _json(403, "Company access denied.")

    async def conflict(_: Request, exc: Exception) -> JSONResponse:
        return _json(409, str(exc))

    async def status_rejected(_: Request, exc: StatusChangeRejected) -> JSONResponse:
        return _json(422, str(exc), code=exc.code)

    async def assignment_rejected(_: Request, exc: AssignmentRejected) -> JSONResponse:
        return _json(422, str(exc), problems=list(exc.problems))

    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        return _json(422, str(exc))

    async def routing_unavailable(_: Request, exc: RoutingUnavailable) -> JSONResponse:
        return _json(503, str(exc), code="routing_unavailable")

    async def geocoding_unavailable(_: Request, exc: GeocodingUnavailable) -> JSONResponse:
        return _json(503, str(exc), code="geocoding_unavailable")

    async def mfa_required(_: Request, exc: MfaRequired) -> JSONResponse:
        return _json(403, str(exc), code=exc.code)

    async def invite_unavailable(_: Request, exc: InviteUnavailable) -> JSONResponse:
        # One answer for unknown, used, revoked and expired links: no state oracle.
        return _json(
            410,
            "This invite link isn't valid any more. Ask whoever invited you for a new one.",
            code="invite_unavailable",
        )

    async def rate_limited(_: Request, exc: RateLimited) -> JSONResponse:
        return JSONResponse(
            status_code=429,
            content={"detail": exc.detail},
            headers={"Retry-After": str(exc.retry_after)},
        )

    for cls in (NotFound, JobNotFound, FleetNotFound):
        app.add_exception_handler(cls, not_found)
    app.add_exception_handler(PermissionDenied, forbidden)
    app.add_exception_handler(TenantAccessDenied, tenant_denied)
    app.add_exception_handler(JobConflict, conflict)
    app.add_exception_handler(StatusChangeRejected, status_rejected)
    app.add_exception_handler(AssignmentRejected, assignment_rejected)
    app.add_exception_handler(InviteUnavailable, invite_unavailable)
    for cls in (JobError, FleetError, InviteError, CompanyProfileError, DataImportError):
        app.add_exception_handler(cls, invalid)
    app.add_exception_handler(RateLimited, rate_limited)
    app.add_exception_handler(RoutingUnavailable, routing_unavailable)
    app.add_exception_handler(GeocodingUnavailable, geocoding_unavailable)
    app.add_exception_handler(MfaRequired, mfa_required)
    app.add_exception_handler(MfaError, invalid)

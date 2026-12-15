"""Route choices for a tow and the routed loaded miles (owner request, 2026-12-14).

``route_options`` asks the configured provider (``app.routing``) for up to three driving
routes from pickup to destination. Each option carries a signed token, so a later choice
can only be one the server actually offered for that job (the browser can't send its own
mileage). ``choose_route`` records the chosen route's miles as the job's
``routing_estimate`` measurement: append-only, recorded once, and used on an invoice only
when the issuer picks routed miles as the source. When it differs from the accepted
quote's loaded miles, the job shows that difference for dispatch to approve on the
invoice (owner decision: "Yes, flag it"). Before a quote, dispatch uses the options to
fill the estimate's loaded miles with source ``routing_estimate`` instead of typed miles.

Who: dispatch staff (``jobs.dispatch``) on any towing job, or the job's active driver.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.assignments import is_assignee
from app.auth import CSRF_KEY
from app.authz import PermissionDenied, effective_permissions
from app.job_invoicing import (
    _CLOSED_WITHOUT_SERVICE,
    _measurements,
    _not_invoiced,
    _store_measurement,
    _towing_job,
)
from app.job_models import Job, JobStatus
from app.job_pricing import current_quote
from app.jobs import JOBS_DISPATCH, JobError, _company_job
from app.pricing_models import JobMeasurement, MeasurementKind
from app.rate_limits import hit, limit_key
from app.routing import RoutingUnavailable, configured_provider
from app.tenant import TenantContext

TOKEN_SECONDS = 30 * 60
LOOKUPS_PER_HOUR = 30
# Miles closer than this to the quote aren't flagged (provider rounding).
FLAG_THRESHOLD = Decimal("0.2")
_DRIVER_STATUSES = frozenset({
    JobStatus.ACCEPTED, JobStatus.EN_ROUTE, JobStatus.ON_SCENE, JobStatus.LOADED,
    JobStatus.EN_ROUTE_TO_DEST, JobStatus.AT_DEST,
})
_KEY = hashlib.sha256(b"stm-route-option-v1:" + CSRF_KEY.encode()).digest()


def _job_for_routes(db: Session, actor: TenantContext, job_id: Any, *, lock: bool) -> Job:
    job = _company_job(db, actor, job_id, lock=lock)
    if JOBS_DISPATCH in effective_permissions(db, actor):
        return job
    if not is_assignee(db, actor, job, active_only=True):
        raise PermissionDenied(f"Missing permission {JOBS_DISPATCH}.")
    if JobStatus(job.status) not in _DRIVER_STATUSES:
        raise JobError(
            f"Routes can be chosen from accepted until the destination (job is {job.status})."
        )
    return job


def _usable(job: Job) -> None:
    _towing_job(job)
    if not job.destination_address:
        raise JobError("Add the destination address first; a route needs both ends.")
    if JobStatus(job.status) in _CLOSED_WITHOUT_SERVICE:
        raise JobError(f"The job is {job.status}; there's nothing to route.")


def _sign(claims: dict[str, Any]) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims, sort_keys=True).encode()).decode()
    mac = hmac.new(_KEY, body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{mac}"


def _verify(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or token.count(".") != 1 or len(token) > 2000:
        raise JobError("That route choice isn't valid. Load the routes again.")
    body, mac = token.split(".")
    expected = hmac.new(_KEY, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(mac, expected):
        raise JobError("That route choice isn't valid. Load the routes again.")
    claims = json.loads(base64.urlsafe_b64decode(body.encode()))
    if claims.get("exp", 0) < time.time():
        raise JobError("Those routes are out of date. Load the routes again.")
    return claims


def quoted_loaded_miles(db: Session, job: Job) -> Decimal | None:
    quote = current_quote(db, job)
    if quote is None:
        return None
    for name, measurement in quote.payload.get("context", {}).get("measurements", []):
        if name == "loaded_miles":
            return Decimal(str(measurement["value"]))
    return None


def _recorded(db: Session, job: Job) -> JobMeasurement | None:
    return _measurements(db, job).get(MeasurementKind.ROUTING_ESTIMATE.value)


def _flag(quoted: Decimal | None, routed: Decimal | None) -> bool:
    return quoted is not None and routed is not None and abs(quoted - routed) >= FLAG_THRESHOLD


def route_status(db: Session, actor: TenantContext, *, job_id: UUID) -> dict[str, Any]:
    """What's recorded now; no provider call. Safe to load with the job panel."""
    job = _job_for_routes(db, actor, job_id, lock=False)
    quoted = quoted_loaded_miles(db, job)
    recorded = _recorded(db, job)
    try:
        provider = configured_provider()
    except RoutingUnavailable:
        provider = None
    return {
        "job_id": job.id,
        "routing_available": provider is not None,
        "provider_label": provider.label if provider else None,
        "quoted_miles": quoted,
        "routed_miles": recorded.value if recorded else None,
        "routed_by": recorded.provider if recorded else None,
        "needs_approval": _flag(quoted, recorded.value if recorded else None),
    }


def _places(job: Job) -> str:
    """A fingerprint of the pickup and drop-off a route was looked up for.

    A route choice carries it, so a route for A to B can't be saved after the call was
    edited to go somewhere else (ChatGPT review of #109).
    """
    def norm(address: str | None) -> str:
        return " ".join((address or "").split()).lower()

    joined = "\x1f".join((norm(job.pickup_address), norm(job.destination_address)))
    return hashlib.sha256(joined.encode()).hexdigest()


def route_options(db: Session, actor: TenantContext, *, job_id: UUID) -> dict[str, Any]:
    job = _job_for_routes(db, actor, job_id, lock=False)
    _usable(job)
    provider = configured_provider()
    if provider is None:
        raise RoutingUnavailable(
            "Route lookup isn't set up yet. Type the miles, or ask the owner to add a routing key."
        )
    hit(db, limit_key("routes", actor.user_id), limit=LOOKUPS_PER_HOUR, window_seconds=3600,
        detail="Too many route lookups. Try again later or type the miles.")
    options = provider.routes(job.pickup_address, job.destination_address)
    if not options:
        raise RoutingUnavailable(
            "The routing service found no driving route between these addresses."
        )
    expires = int(time.time()) + TOKEN_SECONDS
    quoted = quoted_loaded_miles(db, job)
    return {
        "provider_label": provider.label,
        "quoted_miles": quoted,
        "options": [
            {
                "token": _sign({
                    "job": str(job.id), "company": str(actor.company_id), "miles": str(o.miles),
                    "summary": o.summary, "provider": provider.label, "exp": expires,
                    "places": _places(job),
                }),
                "miles": o.miles,
                "minutes": o.minutes,
                "summary": o.summary,
                "differs_from_quote": _flag(quoted, o.miles),
            }
            for o in options
        ],
    }


def choose_route(db: Session, actor: TenantContext, *, job_id: UUID, token: Any) -> dict[str, Any]:
    claims = _verify(token)
    job = _job_for_routes(db, actor, job_id, lock=True)
    if claims.get("job") != str(job.id) or claims.get("company") != str(actor.company_id):
        raise JobError("That route choice is for a different job. Load the routes again.")
    if not hmac.compare_digest(str(claims.get("places", "")), _places(job)):
        raise JobError("The pickup or drop-off changed since these routes were looked up. "
                       "Load the routes again.")
    _usable(job)
    _not_invoiced(db, job)
    miles = Decimal(claims["miles"])
    source = f"{claims['provider']}: {claims['summary']}"[:80]
    _store_measurement(
        db, actor, job, kind=MeasurementKind.ROUTING_ESTIMATE, value=miles, provider=source
    )
    db.flush()
    return route_status(db, actor, job_id=job.id)

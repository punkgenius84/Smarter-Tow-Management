"""Put a job's pickup and destination on the map (owner request, 2026-12-14).

``locate_job`` looks up each address that has no map point yet with the configured free
geocoder and saves the points through the normal job correction, so the change is in the
job's history with old and new values and bumps the version like any other edit. Addresses
already placed are left alone; a changed address has its point cleared by the edit itself,
so it's looked up again here.

The lookup runs before the job row is locked, so a slow geocoder never holds the row.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.authz import require_permission
from app.geocoding import GeocodingUnavailable, configured_geocoder
from app.jobs import (
    JOBS_EDIT,
    TERMINAL_STATUSES,
    JobConflict,
    JobError,
    _company_job,
    update_job_details,
)
from app.rate_limits import hit, limit_key
from app.tenant import TenantContext

LOOKUPS_PER_HOUR = 120
REASON = "Placed the address on the map (address lookup)."
_SPOTS = (("pickup", "pickup_address", "pickup_lat", "pickup_lng"),
          ("destination", "destination_address", "destination_lat", "destination_lng"))


def locate_job(
    db: Session, actor: TenantContext, *, job_id: UUID, expected_version: int
) -> dict[str, Any]:
    require_permission(db, actor, JOBS_EDIT)
    job = _company_job(db, actor, job_id)
    if job.status in TERMINAL_STATUSES:
        raise JobError("This job is closed, so its map points stay as they are.")
    if job.version != expected_version:
        # The same check the edit makes, done before spending a lookup.
        raise JobConflict(
            f"The job changed since you loaded it (version {job.version}, "
            f"you had {expected_version}). Reload and try again."
        )
    wanted = [(name, getattr(job, address), lat, lng) for name, address, lat, lng in _SPOTS
              if getattr(job, address) and getattr(job, lat) is None]
    if not wanted:
        return {"job": job, "located": [], "not_found": [], "geocoder_label": None}
    geocoder = configured_geocoder()
    if geocoder is None:
        raise GeocodingUnavailable(
            "Address lookup isn't set up yet, so calls can't be placed on the map."
        )
    hit(db, limit_key("geocode", actor.user_id), limit=LOOKUPS_PER_HOUR, window_seconds=3600,
        detail="Too many address lookups for now. Try again later.")
    changes: dict[str, Any] = {}
    located: list[str] = []
    not_found: list[str] = []
    for name, address, lat_field, lng_field in wanted:
        point = geocoder.locate(address)
        if point is None:
            not_found.append(name)
            continue
        changes[lat_field] = str(point.lat)
        changes[lng_field] = str(point.lng)
        located.append(name)
    if changes:
        job = update_job_details(
            db, actor, job_id=job_id, expected_version=expected_version, changes=changes,
            reason=REASON,
        )
    return {"job": job, "located": located, "not_found": not_found,
            "geocoder_label": geocoder.label}

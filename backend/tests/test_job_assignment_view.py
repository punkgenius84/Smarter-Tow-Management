# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Dispatch can see who has a call (driver, truck) so it can phone the driver directly."""

from __future__ import annotations

import pytest

from app.assignments import assign_job, job_assignment, unassign_job
from app.authz import PermissionDenied
from app.fleet import update_driver_profile
from app.jobs import JobNotFound
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, shop  # noqa: F401


def test_no_assignment_is_none(db, shop) -> None:
    assert job_assignment(db, shop.disp, job_id=shop.job().id) is None


def test_active_and_queued_assignments_are_shown_and_ended_ones_are_not(db, shop) -> None:
    dee = shop.drivers[0]
    first, second = shop.job(), shop.job()
    active = assign_job(db, shop.disp, job_id=first.id, driver_id=dee.id, truck_id=shop.light.id)
    queued = assign_job(db, shop.disp, job_id=second.id, driver_id=dee.id, truck_id=shop.light2.id)
    assert job_assignment(db, shop.disp, job_id=first.id).id == active.id
    seen = job_assignment(db, shop.owner, job_id=second.id)
    assert (seen.id, seen.state, seen.driver_id) == (queued.id, "queued", dee.id)
    unassign_job(db, shop.disp, job_id=second.id, reason="Customer will wait")
    assert job_assignment(db, shop.disp, job_id=second.id) is None


def test_only_the_office_sees_it(db, shop) -> None:
    job = shop.job()
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    for actor in (shop.driver_ctx[0], shop.driver_ctx[1], shop.billing):
        with pytest.raises(PermissionDenied):
            job_assignment(db, actor, job_id=job.id)


def test_another_companys_job_is_not_found(db, shop) -> None:
    other = Shop(db, "b-towing")
    theirs = other.job()
    with pytest.raises(JobNotFound):
        job_assignment(db, shop.disp, job_id=theirs.id)


def test_http_dispatcher_sees_driver_and_phone(http, db, shop) -> None:
    dee = shop.drivers[0]
    update_driver_profile(
        db, shop.owner, driver_id=dee.id, changes={"phone": "(352) 555-0142"}, reason="test"
    )
    job = shop.job()
    disp = sign_in(db, shop.disp)
    assert disp.get(f"/jobs/{job.id}/assignment").json() is None
    assign_job(db, shop.disp, job_id=job.id, driver_id=dee.id, truck_id=shop.light.id)
    seen = disp.get(f"/jobs/{job.id}/assignment")
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert (body["driver_id"], body["truck_id"], body["state"]) == (
        str(dee.id),
        str(shop.light.id),
        "active",
    )
    # The phone comes from the driver list dispatch already loads (fleet.view).
    phones = {d["id"]: d["phone"] for d in disp.get("/drivers").json()}
    assert phones[str(dee.id)] == "+13525550142"
    assert sign_in(db, shop.driver_ctx[0]).get(f"/jobs/{job.id}/assignment").status_code == 403

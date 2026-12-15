"""Price-affecting corrections after dispatch (ChatGPT's review of #107).

The edit-call screen locks service, tow authority and vehicle class once a call is
dispatched; these tests prove the server enforces the same rule, and that the deliberate
re-pricing path (``reprice=True``, then a new accepted quote) works end to end.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.job_pricing import (
    accept_quote,
    basis_still_matches,
    current_quote,
    repricing_open,
    send_estimate,
)
from app.jobs import JobError, job_history, set_job_vehicle, update_job_details
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.test_assignments import KNOWN_CAR, Shop, catalog, move  # noqa: F401 - fixture
from tests.test_job_invoicing import drive_to, quoted_tow


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def tow_schedule(db: Session, shop: Shop):
    return publish_owner_tow_schedule(db, shop.owner)


def _version(db, job) -> int:
    return db.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id})


def _en_route_quoted_tow(db, shop):
    job, quote = quoted_tow(db, shop)
    drive_to(db, shop, job, "en_route")
    db.refresh(job)
    return job, quote


def _change_authority(db, actor, job, **kw):
    return update_job_details(
        db,
        actor,
        job_id=job.id,
        expected_version=_version(db, job),
        changes={"tow_authority": "private_property_nonconsent"},
        reason="Owner wasn't there; it's a private property tow",
        **kw,
    )


def test_a_priced_field_change_after_dispatch_is_refused_without_reprice(
    db: Session, shop, tow_schedule
) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    with pytest.raises(JobError, match="confirm re-pricing"):
        _change_authority(db, shop.disp, job)
    with pytest.raises(JobError, match="confirm re-pricing"):
        set_job_vehicle(
            db,
            shop.disp,
            job_id=job.id,
            expected_version=_version(db, job),
            vehicle={**KNOWN_CAR, "vehicle_class": "medium"},
            reason="It's a pickup with a plow",
        )
    db.refresh(job)
    assert job.tow_authority == "consent"
    assert basis_still_matches(db, job, current_quote(db, job))


def test_other_corrections_after_dispatch_still_work(db: Session, shop, tow_schedule) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    fixed = update_job_details(
        db,
        shop.disp,
        job_id=job.id,
        expected_version=_version(db, job),
        changes={"pickup_notes": "Behind the Publix"},
        reason="Customer called back",
    )
    assert fixed.pickup_notes == "Behind the Publix"
    assert basis_still_matches(db, job, current_quote(db, job))
    assert not repricing_open(db, job)


def test_deliberate_reprice_then_new_quote_after_dispatch(db: Session, shop, tow_schedule) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    # Nobody can quote an en-route job that hasn't been re-priced.
    with pytest.raises(JobError, match="re-priced after dispatch"):
        send_estimate(db, shop.disp, job_id=job.id, loaded_miles="7.30",
                      loaded_miles_source="dispatcher_entered")
    _change_authority(db, shop.disp, job, reprice=True)
    db.refresh(job)
    event = job_history(db, shop.disp, job_id=job.id)[-1]
    assert event.payload["repricing"] == {
        "superseded_quote_id": str(quote.id), "fields": ["tow_authority"]
    }
    assert repricing_open(db, job)
    assert job.status == "en_route"

    estimate = send_estimate(db, shop.disp, job_id=job.id, loaded_miles="7.30",
                             loaded_miles_source="dispatcher_entered")
    db.refresh(job)
    new_quote = accept_quote(db, shop.disp, job_id=job.id, estimate_id=estimate.id,
                             expected_version=job.version)
    db.refresh(job)
    assert job.status == "en_route"  # accepting never moves a dispatched job
    assert current_quote(db, job).id == new_quote.id
    assert basis_still_matches(db, job, new_quote)
    assert not repricing_open(db, job)
    # Re-pricing is closed again: another quote needs another deliberate correction.
    with pytest.raises(JobError, match="re-priced after dispatch"):
        send_estimate(db, shop.disp, job_id=job.id, loaded_miles="7.30",
                      loaded_miles_source="dispatcher_entered")


def test_a_vehicle_class_reprice_is_recorded_on_the_vehicle_event(
    db: Session, shop, tow_schedule
) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    set_job_vehicle(
        db,
        shop.disp,
        job_id=job.id,
        expected_version=_version(db, job),
        vehicle={**KNOWN_CAR, "vehicle_class": "medium"},
        reason="It's a pickup with a plow",
        reprice=True,
    )
    db.refresh(job)
    event = job_history(db, shop.disp, job_id=job.id)[-1]
    assert event.payload["repricing"]["fields"] == ["vehicle_class"]
    assert repricing_open(db, job)


def test_reprice_needs_the_quote_permission(db: Session, shop, tow_schedule) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    db.execute(
        text(
            "DELETE FROM role_permissions WHERE permission_id IN "
            "(SELECT id FROM permissions WHERE key = 'pricing.quote.create') "
            "AND role_id IN (SELECT role_id FROM membership_roles WHERE membership_id = :m)"
        ),
        {"m": shop.disp.membership_id},
    )
    db.expire_all()
    with pytest.raises(PermissionDenied):
        _change_authority(db, shop.disp, job, reprice=True)


def test_a_cancelled_job_is_never_requoted(db: Session, shop, tow_schedule) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    _change_authority(db, shop.disp, job, reprice=True)
    move(db, shop.disp, job, "cancelled", reason="Customer got it running")
    db.refresh(job)
    assert not repricing_open(db, job)


def test_an_unable_to_service_job_is_never_requoted(db: Session, shop, tow_schedule) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    _change_authority(db, shop.disp, job, reprice=True)
    move(db, shop.driver_ctx[0], job, "on_scene")
    db.refresh(job)
    assert repricing_open(db, job)
    move(db, shop.disp, job, "unable_to_service", reason="Vehicle buried to the frame")
    db.refresh(job)
    assert not repricing_open(db, job)
    with pytest.raises(JobError, match="re-priced after dispatch"):
        send_estimate(db, shop.disp, job_id=job.id, loaded_miles="7.30",
                      loaded_miles_source="dispatcher_entered")


def test_a_completed_job_with_a_stale_quote_can_still_be_requoted(
    db: Session, shop, tow_schedule
) -> None:
    job, quote = _en_route_quoted_tow(db, shop)
    _change_authority(db, shop.disp, job, reprice=True)
    driver = shop.driver_ctx[0]
    for step in ("on_scene", "loaded", "en_route_to_dest", "at_dest", "completed"):
        move(db, driver, job, step)
    db.refresh(job)
    assert job.status == "completed"
    assert repricing_open(db, job)
    estimate = send_estimate(db, shop.disp, job_id=job.id, loaded_miles="7.30",
                             loaded_miles_source="dispatcher_entered")
    db.refresh(job)
    new_quote = accept_quote(db, shop.disp, job_id=job.id, estimate_id=estimate.id,
                             expected_version=job.version)
    db.refresh(job)
    assert basis_still_matches(db, job, new_quote)
    assert not repricing_open(db, job)

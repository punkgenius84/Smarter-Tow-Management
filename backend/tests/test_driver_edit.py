"""Editing a driver profile: license and truck-class qualifications, with an audit diff."""

from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.fleet import FleetError, FleetNotFound, update_driver_profile
from app.models import AuditEvent
from tests.test_api import http, sign_in  # noqa: F401 - fixture
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def audits(db: Session, shop: Shop) -> list[AuditEvent]:
    return list(
        db.scalars(
            select(AuditEvent).where(
                AuditEvent.company_id == shop.company.id,
                AuditEvent.action == "fleet.driver_updated",
            )
        )
    )


def test_owner_edits_license_and_classes_with_old_and_new_in_audit(db: Session, shop) -> None:
    d = shop.drivers[0]
    update_driver_profile(
        db, shop.owner, driver_id=d.id, reason="Got his Class B",
        changes={"license_class": "B", "license_expires_on": date(2028, 5, 1),
                 "can_operate_medium": True},
    )
    db.refresh(d)
    assert (d.license_class, d.license_expires_on, d.can_operate_medium) == (
        "B", date(2028, 5, 1), True)
    (row,) = audits(db, shop)
    assert row.details["reason"] == "Got his Class B"
    assert row.details["changes"]["license_class"] == {"old": None, "new": "B"}
    assert row.details["changes"]["license_expires_on"] == {"old": None, "new": "2028-05-01"}
    assert row.details["changes"]["can_operate_medium"] == {"old": False, "new": True}
    assert row.actor_user_id == shop.owner.user_id


def test_no_real_change_writes_no_audit(db: Session, shop) -> None:
    d = shop.drivers[0]
    update_driver_profile(db, shop.owner, driver_id=d.id, reason="x",
                          changes={"can_operate_light": d.can_operate_light})
    assert audits(db, shop) == []


@pytest.mark.parametrize(
    ("changes", "reason", "message"),
    [
        ({"license_class": "B"}, "  ", "reason is required"),
        ({"display_name": "Bob"}, "x", "can't be edited"),
        ({"license_class": "Z"}, "x", "license class"),
        ({"can_operate_light": "yes"}, "x", "true or false"),
        ({"license_expires_on": "2028-01-01"}, "x", "must be a date"),
        ({"can_operate_light": False, "can_operate_medium": False, "can_operate_heavy": False},
         "x", "at least one truck class"),
    ],
)
def test_bad_edits_are_refused(db: Session, shop, changes, reason, message) -> None:
    with pytest.raises(FleetError, match=message):
        update_driver_profile(db, shop.owner, driver_id=shop.drivers[0].id, changes=changes,
                              reason=reason)
    assert audits(db, shop) == []


def test_dispatcher_and_driver_cannot_edit(db: Session, shop) -> None:
    for actor in (shop.disp, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            update_driver_profile(db, actor, driver_id=shop.drivers[0].id,
                                  changes={"can_operate_heavy": True}, reason="x")


def test_other_company_driver_is_not_found(db: Session, catalog) -> None:  # noqa: F811
    a, b = Shop(db, "a-towing"), Shop(db, "b-towing")
    with pytest.raises(FleetNotFound):
        update_driver_profile(db, a.owner, driver_id=b.drivers[0].id,
                              changes={"can_operate_heavy": True}, reason="x")


def test_cannot_remove_the_class_of_the_truck_on_an_active_job(db: Session, shop) -> None:
    d = shop.drivers[0]
    job = shop.job()
    a = assign_job(db, shop.disp, job_id=job.id, driver_id=d.id, truck_id=shop.light.id)
    assert a.state == "active"
    with pytest.raises(FleetError, match="active job"):
        update_driver_profile(db, shop.owner, driver_id=d.id, reason="x",
                              changes={"can_operate_light": False, "can_operate_heavy": True})
    # Other qualifications can still change.
    update_driver_profile(db, shop.owner, driver_id=d.id, reason="x",
                          changes={"can_operate_heavy": True})


def test_patch_route(db: Session, shop, http) -> None:  # noqa: F811
    api = sign_in(db, shop.owner)
    d = shop.drivers[1]
    response = api.patch(f"/drivers/{d.id}", {"license_class": "A", "reason": "Renewed"})
    assert response.status_code == 200, response.text
    assert response.json()["license_class"] == "A"
    assert api.patch(f"/drivers/{d.id}", {"license_class": "A"}).status_code == 422
    assert api.patch(f"/drivers/{d.id}", {"license_class": "C", "reason": "x"},
                     csrf=False).status_code == 403
    other = Shop(db, "b-towing")
    assert api.patch(f"/drivers/{other.drivers[0].id}",
                     {"license_class": "A", "reason": "x"}).status_code == 404


def test_phone_is_normalized_on_create_and_edit(db: Session, shop, http) -> None:  # noqa: F811
    d = shop.drivers[0]
    update_driver_profile(db, shop.owner, driver_id=d.id, reason="New cell",
                          changes={"phone": "(352) 555-0142"})
    db.refresh(d)
    assert d.phone == "+13525550142"
    with pytest.raises(FleetError):
        update_driver_profile(db, shop.owner, driver_id=d.id, reason="x",
                              changes={"phone": "call me"})
    update_driver_profile(db, shop.owner, driver_id=d.id, reason="Left company phone",
                          changes={"phone": ""})
    db.refresh(d)
    assert d.phone is None
    api = sign_in(db, shop.owner)
    rows = api.get("/drivers").json()
    assert all("phone" in row for row in rows)

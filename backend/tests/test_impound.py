# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Impound custody and parties on a call (Milestone 5, issue #67)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.authz import PermissionDenied
from app.impound import (
    ImpoundConflict,
    ImpoundError,
    ImpoundNotFound,
    _days_held,
    add_note,
    add_party,
    change_party,
    current_parties,
    impound_detail,
    lift_hold,
    list_impounds,
    move_vehicle,
    place_hold,
    release_vehicle,
    take_into_impound,
    withdraw_party,
)
from app.impound_models import ImpoundRecord
from app.models import AuditEvent
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, force  # noqa: F401

VIN = "1HGCM82633A004352"
OWNER_PARTY = {
    "role": "owner", "name": "Pat Rivera", "source": "Registration lookup by the officer on scene",
    "address_line1": "12 Palm Ave", "city": "Tampa", "state": "fl", "postal_code": "33601",
}


def towed(shop: Shop, status: str = "at_dest", **vehicle):
    job = shop.tow(**(vehicle or {"vin": VIN, "make": "Honda", "model": "Accord", "color": "Blue"}))
    force(shop.db, job, status)
    return job


def intake(shop: Shop, job=None, **kw):
    job = job or towed(shop)
    where = kw.pop("location", "Row A")
    return take_into_impound(shop.db, shop.disp, job_id=job.id, location=where, **kw)


def actions(db, shop: Shop) -> list[str]:
    """The impound and party audit actions, sorted by name.

    Each test runs in one transaction, so every row's ``created_at`` is the same ``now()``
    and ordering by it was arbitrary (it failed at random in CI). Sorting checks that each
    expected action was audited exactly as many times as expected.
    """
    return sorted(db.scalars(select(AuditEvent.action).where(
        AuditEvent.company_id == shop.company.id,
        AuditEvent.action.like("impound.%") | AuditEvent.action.like("job_party.%"),
    )))


# ------------------------------------------------------------------ intake


def test_intake_snapshots_vehicle_and_is_listed(db, shop) -> None:
    job = towed(shop)
    record = intake(shop, job, condition_notes="Scratch on rear bumper", keys_present=True)
    assert record.vehicle["vin"] == VIN and record.vehicle["make"] == "Honda"
    assert record.keys_present is True
    rows = list_impounds(db, shop.disp)
    assert [(r["job_number"], r["location"], r["active_holds"]) for r in rows] == [
        (job.number, "Row A", 0)
    ]
    assert rows[0]["days_held"] == 0
    assert actions(db, shop) == ["impound.intake"]


def test_intake_needs_a_finished_tow_with_an_identified_vehicle(db, shop) -> None:
    with pytest.raises(ImpoundError, match="tow, transport"):
        lockout = shop.job("lockout")
        force(db, lockout, "completed")
        intake(shop, lockout)
    with pytest.raises(ImpoundError, match="destination"):
        intake(shop, towed(shop, status="loaded"))
    with pytest.raises(ImpoundError, match="VIN or plate"):
        intake(shop, towed(shop, make="Ford"))
    plate_only = towed(shop, plate="ABC123", plate_state="FL")
    assert intake(shop, plate_only).vehicle["plate"] == "ABC123"
    with pytest.raises(ImpoundError, match="location"):
        intake(shop, location="  ")


def test_a_job_is_impounded_once(db, shop) -> None:
    job = towed(shop)
    intake(shop, job)
    with pytest.raises(ImpoundConflict, match="already"):
        intake(shop, job)


def test_drivers_and_billing_cannot_take_vehicles_in(db, shop) -> None:
    job = towed(shop)
    for actor in (shop.driver_ctx[0], shop.billing):
        with pytest.raises(PermissionDenied):
            take_into_impound(db, actor, job_id=job.id, location="Row A")
    assert list_impounds(db, shop.billing) == []  # billing may look
    with pytest.raises(PermissionDenied):
        list_impounds(db, shop.driver_ctx[0])


def test_other_company_sees_nothing(db, shop) -> None:
    record = intake(shop)
    other = Shop(db, "b-towing")
    assert list_impounds(db, other.disp) == []
    with pytest.raises(ImpoundNotFound):
        impound_detail(db, other.disp, impound_id=record.id)
    with pytest.raises(ImpoundNotFound):
        place_hold(db, other.owner, impound_id=record.id, kind="other", reason="x")
    with pytest.raises(ImpoundNotFound):
        release_vehicle(db, other.owner, impound_id=record.id, released_to_name="X",
                        released_to_role="owner", id_checked=True)


# ------------------------------------------------------------------ custody


def test_move_tracks_current_location(db, shop) -> None:
    record = intake(shop)
    move_vehicle(db, shop.disp, impound_id=record.id, location="Back lot 3", note="Row A full")
    detail = impound_detail(db, shop.disp, impound_id=record.id)
    assert detail["location"] == "Back lot 3" and detail["intake_location"] == "Row A"
    assert detail["events"][0]["details"] == {"from": "Row A", "to": "Back lot 3",
                                              "note": "Row A full"}
    with pytest.raises(ImpoundError, match="already at"):
        move_vehicle(db, shop.disp, impound_id=record.id, location="Back lot 3")


def test_release_is_blocked_while_a_hold_is_active(db, shop) -> None:
    record = intake(shop)
    hold = place_hold(db, shop.disp, impound_id=record.id, kind="law_enforcement",
                      reason="Evidence hold", requested_by="Officer Diaz", reference="24-1188")
    with pytest.raises(ImpoundConflict, match="1 active hold"):
        release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat Rivera",
                        released_to_role="owner", id_checked=True)
    with pytest.raises(PermissionDenied):  # dispatchers place holds but don't lift them
        lift_hold(db, shop.disp, impound_id=record.id, hold_id=hold.id, reason="Cleared")
    lift_hold(db, shop.owner, impound_id=record.id, hold_id=hold.id, reason="Officer cleared it")
    with pytest.raises(ImpoundConflict, match="already been lifted"):
        lift_hold(db, shop.owner, impound_id=record.id, hold_id=hold.id, reason="again")
    released = release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat Rivera",
                               released_to_role="owner", id_checked=True,
                               unpaid_acknowledged=True)
    assert released.details["released_to_name"] == "Pat Rivera"
    detail = impound_detail(db, shop.disp, impound_id=record.id)
    assert detail["released_at"] is not None
    assert detail["holds"][0]["active"] is False
    assert detail["holds"][0]["lift_reason"] == "Officer cleared it"
    assert actions(db, shop) == sorted([
        "impound.intake", "impound.hold_placed", "impound.hold_lifted", "impound.released"
    ])
    assert list_impounds(db, shop.disp) == []
    assert len(list_impounds(db, shop.disp, state="released")) == 1


def test_lot_list_filters_before_its_row_cap(db, shop, monkeypatch) -> None:
    """Released records never take the cap's room, so every vehicle on the lot is listed."""
    import app.impound as impound

    on_lot = intake(shop)
    gone = [intake(shop) for _ in range(3)]
    for record in gone:
        release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat Rivera",
                        released_to_role="owner", id_checked=True, unpaid_acknowledged=True)
    monkeypatch.setattr(impound, "LIST_LIMIT", 1)
    assert [r["id"] for r in list_impounds(db, shop.disp)] == [on_lot.id]
    released = list_impounds(db, shop.disp, state="released")
    assert len(released) == 1 and released[0]["id"] in {r.id for r in gone}
    assert len(list_impounds(db, shop.disp, state="all")) == 1
    monkeypatch.setattr(impound, "LIST_LIMIT", 500)
    assert len(list_impounds(db, shop.disp, state="released")) == 3
    assert len(list_impounds(db, shop.disp, state="all")) == 4


def test_release_needs_id_check_and_happens_once(db, shop) -> None:
    record = intake(shop)
    for checked in (False, None, "yes"):
        with pytest.raises(ImpoundError, match="photo ID"):
            release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat",
                            released_to_role="owner", id_checked=checked)
    with pytest.raises(ImpoundError, match="released-to role"):
        release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat",
                        released_to_role="friend", id_checked=True)
    with pytest.raises(PermissionDenied):
        release_vehicle(db, shop.disp, impound_id=record.id, released_to_name="Pat",
                        released_to_role="owner", id_checked=True)
    release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat",
                    released_to_role="agent", id_checked=True, unpaid_acknowledged=True)
    with pytest.raises(ImpoundConflict, match="already been released"):
        release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat",
                        released_to_role="owner", id_checked=True)
    with pytest.raises(ImpoundConflict, match="already been released"):
        place_hold(db, shop.disp, impound_id=record.id, kind="other", reason="late")
    with pytest.raises(ImpoundConflict, match="already been released"):
        move_vehicle(db, shop.disp, impound_id=record.id, location="Row B")
    add_note(db, shop.disp, impound_id=record.id, note="Owner called back about a scratch")


def test_hold_kind_is_checked(db, shop) -> None:
    record = intake(shop)
    with pytest.raises(ImpoundError, match="hold kind"):
        place_hold(db, shop.disp, impound_id=record.id, kind="vibes", reason="x")
    with pytest.raises(ImpoundError, match="Reason"):
        place_hold(db, shop.disp, impound_id=record.id, kind="unpaid", reason=" ")


def test_days_held_counts_company_calendar_days(db, shop) -> None:
    # 11:30 PM on Dec 10 in New York is already Dec 11 in UTC; the count uses company days.
    record = ImpoundRecord(company_id=shop.company.id,
                           intake_at=datetime(2026, 12, 11, 4, 30, tzinfo=UTC))
    released = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)  # 1 AM Dec 14 in New York
    assert _days_held(db, record, released) == 4


def test_records_and_events_are_append_only(db, shop) -> None:
    record = intake(shop)
    place_hold(db, shop.disp, impound_id=record.id, kind="other", reason="x")
    for table in ("impound_records", "impound_events"):
        with pytest.raises(DBAPIError, match="append-only|permission denied"):
            with db.begin_nested():
                db.execute(text(f"DELETE FROM {table}"))  # noqa: S608 - fixed table names


# ------------------------------------------------------------------ parties


def test_parties_record_change_and_withdraw(db, shop) -> None:
    job = towed(shop)
    owner_row = add_party(db, shop.disp, job_id=job.id, **OWNER_PARTY, phone="(813) 555-0142")
    assert owner_row.state == "FL" and owner_row.phone == "+18135550142"
    lender = add_party(db, shop.disp, job_id=job.id, role="lienholder", name="Gulf Credit Union",
                       source="Title record")
    parties = current_parties(db, shop.billing, job_id=job.id)
    assert [(p["role"], p["has_mailing_address"]) for p in parties] == [
        ("owner", True), ("lienholder", False)
    ]
    changed = change_party(db, shop.disp, party_id=owner_row.id,
                           change_reason="Owner gave a new address",
                           **{**OWNER_PARTY, "address_line1": "40 Bay St"})
    assert changed.supersedes_id == owner_row.id
    with pytest.raises(ImpoundConflict, match="already been changed"):
        change_party(db, shop.disp, party_id=owner_row.id, change_reason="again", **OWNER_PARTY)
    withdraw_party(db, shop.disp, party_id=lender.id, reason="Loan was paid off")
    parties = current_parties(db, shop.disp, job_id=job.id)
    assert [(p["name"], p["address_line1"], p["changed"]) for p in parties] == [
        ("Pat Rivera", "40 Bay St", True)
    ]
    assert actions(db, shop) == sorted(["job_party.recorded", "job_party.recorded",
                                        "job_party.changed", "job_party.withdrawn"])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"city": None}, "street, city, state and ZIP"),
        ({"state": "Florida"}, "two-letter"),
        ({"postal_code": "3360"}, "ZIP code"),
        ({"source": " "}, "came from"),
        ({"role": "neighbor"}, "party role"),
        ({"email": "not-an-email"}, "email"),
    ],
)
def test_party_details_are_checked(db, shop, change, message) -> None:
    job = towed(shop)
    with pytest.raises(ImpoundError, match=message):
        add_party(db, shop.disp, job_id=job.id, **{**OWNER_PARTY, **change})


def test_parties_are_tenant_scoped_and_need_manage(db, shop) -> None:
    job = towed(shop)
    row = add_party(db, shop.disp, job_id=job.id, **OWNER_PARTY)
    with pytest.raises(PermissionDenied):
        add_party(db, shop.billing, job_id=job.id, **OWNER_PARTY)
    other = Shop(db, "b-towing")
    with pytest.raises(ImpoundNotFound):
        withdraw_party(db, other.disp, party_id=row.id, reason="x")
    with pytest.raises(Exception, match="not found"):
        current_parties(db, other.disp, job_id=job.id)


# ------------------------------------------------------------------ HTTP


def test_http_intake_hold_release_flow(http, db, shop) -> None:
    job = towed(shop)
    disp = sign_in(db, shop.disp)
    assert disp.get(f"/jobs/{job.id}/impound").json() == {"impound_id": None}
    created = disp.post(f"/jobs/{job.id}/impound", {"location": "Row C", "keys_present": False})
    assert created.status_code == 201, created.text
    impound_id = created.json()["id"]
    assert created.json()["can_manage"] is True and created.json()["can_release"] is False
    assert disp.get(f"/jobs/{job.id}/impound").json() == {"impound_id": impound_id}
    held = disp.post(f"/impounds/{impound_id}/holds", {"kind": "unpaid", "reason": "Balance due"})
    assert held.status_code == 201, held.text
    hold_id = held.json()["holds"][0]["id"]
    party = disp.post(f"/jobs/{job.id}/parties", OWNER_PARTY)
    assert party.status_code == 201 and party.json()[0]["state"] == "FL"
    assert disp.post(f"/impounds/{impound_id}/release", {
        "released_to_name": "Pat", "released_to_role": "owner", "id_checked": True,
    }).status_code == 403

    owner = sign_in(db, shop.owner)
    blocked = owner.post(f"/impounds/{impound_id}/release", {
        "released_to_name": "Pat", "released_to_role": "owner", "id_checked": True,
    })
    assert blocked.status_code == 409, blocked.text
    assert owner.post(f"/impounds/{impound_id}/holds/{hold_id}/lift",
                      {"reason": "Paid in cash"}).status_code == 200
    unacknowledged = owner.post(f"/impounds/{impound_id}/release", {
        "released_to_name": "Pat Rivera", "released_to_role": "owner", "id_checked": True,
    })
    assert unacknowledged.status_code == 409 and "isn't invoiced yet" in unacknowledged.text
    done = owner.post(f"/impounds/{impound_id}/release", {
        "released_to_name": "Pat Rivera", "released_to_role": "owner", "id_checked": True,
        "unpaid_acknowledged": True,
    })
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["released"]["released_to_name"] == "Pat Rivera"
    assert [e["kind"] for e in body["events"]] == ["hold_placed", "hold_lifted", "released"]
    assert body["parties"][0]["name"] == "Pat Rivera"
    listed = owner.get("/impounds?state=released").json()
    assert [r["id"] for r in listed] == [impound_id]
    assert owner.get("/impounds?state=bogus").status_code == 422


def test_http_driver_has_no_impound_access(http, db, shop) -> None:
    record = intake(shop)
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get("/impounds").status_code == 403
    assert driver.get(f"/impounds/{record.id}").status_code == 403


# ------------------------------------------------------------------ role sync


def test_role_sync_adds_new_template_permissions_to_existing_roles(db, shop) -> None:
    from app.authz import effective_permissions
    from app.models import Permission, Role, role_permissions
    from app.role_sync import apply, plan

    disp_role = db.scalar(select(Role).where(Role.company_id == shop.company.id,
                                             Role.key == "dispatcher"))
    manage = db.scalar(select(Permission.id).where(Permission.key == "impound.manage"))
    db.execute(role_permissions.delete().where(role_permissions.c.role_id == disp_role.id,
                                               role_permissions.c.permission_id == manage))
    custom = Role(company_id=shop.company.id, template_id=disp_role.template_id,
                  key="night_dispatch", name="Night dispatch")
    db.add(custom)
    db.flush()
    with pytest.raises(PermissionDenied):
        intake(shop)

    additions = plan(db)
    assert [(a.company_slug, a.role_key, a.permission_keys) for a in additions] == [
        ("a-towing", "dispatcher", ("impound.manage",))
    ]  # the custom role started from a template but isn't touched
    apply(db, additions, {"operator": "test", "operator_uid": 0, "operator_claimed": None})
    assert "impound.manage" in effective_permissions(db, shop.disp)
    assert plan(db) == []
    audit = db.scalar(select(AuditEvent.details).where(
        AuditEvent.company_id == shop.company.id, AuditEvent.action == "company.roles_synced"))
    assert audit["added"] == {"dispatcher": ["impound.manage"]}

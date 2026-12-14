# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Truck inspections, defects, maintenance, documents and reminders (Milestone 4)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.authz import PermissionDenied
from app.fleet import FleetError, FleetNotFound, create_truck, set_truck_status
from app.fleet_models import TruckDefect
from app.fleet_upkeep import (
    ITEM_KEYS,
    inspectable_trucks,
    record_document,
    record_maintenance,
    reminders,
    report_defect,
    resolve_defect,
    submit_inspection,
    truck_upkeep,
)
from app.models import AuditEvent, Company
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401

NOON = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)  # noon in New York


def answers(**failed: tuple[str, str]) -> list[dict]:
    """All items pass except the named ones: item -> (note, severity)."""
    out = []
    for key in ITEM_KEYS:
        if key in failed:
            note, severity = failed[key]
            out.append({"item": key, "ok": False, "note": note, "severity": severity})
        else:
            out.append({"item": key, "ok": True})
    return out


def _actions(db, shop: Shop) -> list[str]:
    return list(db.scalars(select(AuditEvent.action).where(
        AuditEvent.company_id == shop.company.id).order_by(AuditEvent.created_at)))


# ------------------------------------------------------------------ inspections


def test_driver_inspects_a_clean_truck(db, shop) -> None:
    driver = shop.driver_ctx[0]
    inspection, defects = submit_inspection(
        db, driver, truck_id=shop.light.id, kind="pre_trip", items=answers(), odometer=48210,
    )
    assert defects == [] and inspection.odometer == 48210
    assert [i["item"] for i in inspection.items] == list(ITEM_KEYS)
    assert shop.light.status == "in_service"
    assert "fleet.inspection_recorded" in _actions(db, shop)


def test_minor_defect_keeps_truck_in_service(db, shop) -> None:
    _, defects = submit_inspection(
        db, shop.driver_ctx[0], truck_id=shop.light.id, kind="post_trip",
        items=answers(mirrors_glass=("Chip in windshield, passenger side", "minor")),
    )
    assert [(d.item, d.severity) for d in defects] == [("mirrors_glass", "minor")]
    assert shop.light.status == "in_service"


def test_out_of_service_defect_takes_truck_out_and_blocks_return(db, shop) -> None:
    _, defects = submit_inspection(
        db, shop.driver_ctx[0], truck_id=shop.light.id, kind="pre_trip",
        items=answers(brakes=("Pedal goes to the floor", "out_of_service")),
    )
    assert shop.light.status == "out_of_service"
    audit = db.execute(select(AuditEvent.details).where(
        AuditEvent.action == "fleet.truck_status_changed",
        AuditEvent.target_id == str(shop.light.id))).scalars().all()
    assert audit[-1]["automatic"] is True and audit[-1]["new"] == "out_of_service"
    with pytest.raises(FleetError, match="unresolved out-of-service"):
        set_truck_status(db, shop.owner, truck_id=shop.light.id, status="in_service",
                         reason="Looks fine")
    resolve_defect(db, shop.owner, defect_id=defects[0].id, note="Replaced master cylinder")
    set_truck_status(db, shop.owner, truck_id=shop.light.id, status="in_service",
                     reason="Brakes repaired")
    assert shop.light.status == "in_service"


def test_inspection_must_answer_every_item_once(db, shop) -> None:
    driver = shop.driver_ctx[0]
    with pytest.raises(FleetError, match="missing: brakes"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip",
                          items=[a for a in answers() if a["item"] != "brakes"])
    with pytest.raises(FleetError, match="answered twice"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip",
                          items=[*answers(), {"item": "brakes", "ok": True}])
    with pytest.raises(FleetError, match="Unknown checklist item"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip",
                          items=[*answers(), {"item": "flux_capacitor", "ok": True}])
    with pytest.raises(FleetError, match="note for lights is required"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip",
                          items=answers(lights=("  ", "minor")))
    with pytest.raises(FleetError, match="severity for lights"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip",
                          items=answers(lights=("Left blinker out", "kinda bad")))
    with pytest.raises(FleetError, match="inspection kind"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="weekly", items=answers())
    with pytest.raises(FleetError, match="odometer must be a whole number"):
        submit_inspection(db, driver, truck_id=shop.light.id, kind="pre_trip", items=answers(),
                          odometer=12.5)


def test_who_may_inspect(db, shop) -> None:
    # Dispatchers can view the fleet but aren't drivers or fleet managers.
    with pytest.raises(PermissionDenied):
        submit_inspection(db, shop.disp, truck_id=shop.light.id, kind="pre_trip",
                          items=answers())
    with pytest.raises(PermissionDenied):
        inspectable_trucks(db, shop.billing)
    # An owner (fleet.manage) may, without a driver profile.
    submit_inspection(db, shop.owner, truck_id=shop.light.id, kind="pre_trip", items=answers())
    rows = inspectable_trucks(db, shop.driver_ctx[1])
    assert {r.unit_number for r in rows} >= {"T1"}


def test_another_company_truck_is_not_found(db, shop) -> None:
    other = Shop(db, "b-towing")
    with pytest.raises(FleetNotFound):
        submit_inspection(db, shop.driver_ctx[0], truck_id=other.light.id, kind="pre_trip",
                          items=answers())
    with pytest.raises(FleetNotFound):
        truck_upkeep(db, shop.owner, truck_id=other.light.id)
    with pytest.raises(FleetNotFound):
        record_maintenance(db, shop.owner, truck_id=other.light.id,
                           performed_on=date(2026, 12, 1), work="Oil")
    defect = report_defect(db, other.owner, truck_id=other.light.id,
                           description="Flat", severity="minor")
    with pytest.raises(FleetNotFound):
        resolve_defect(db, shop.owner, defect_id=defect.id, note="Not yours")


def test_defect_counts_and_resolution(db, shop) -> None:
    d1 = report_defect(db, shop.driver_ctx[0], truck_id=shop.light.id,
                       description="Strap frayed", severity="minor")
    report_defect(db, shop.driver_ctx[0], truck_id=shop.light.id,
                  description="Winch won't pay out", severity="out_of_service")
    row = next(r for r in inspectable_trucks(db, shop.driver_ctx[0]) if r.id == shop.light.id)
    assert (row.open_defects, row.out_of_service_defects, row.status) == (
        2, 1, "out_of_service")
    resolve_defect(db, shop.owner, defect_id=d1.id, note="New strap")
    with pytest.raises(FleetError, match="already resolved"):
        resolve_defect(db, shop.owner, defect_id=d1.id, note="Again")
    with pytest.raises(PermissionDenied):
        resolve_defect(db, shop.driver_ctx[0], defect_id=d1.id, note="Driver says fixed")
    with pytest.raises(FleetError, match="note on what was done"):
        resolve_defect(db, shop.owner, defect_id=d1.id, note=" ")
    row = next(r for r in inspectable_trucks(db, shop.owner) if r.id == shop.light.id)
    assert (row.open_defects, row.out_of_service_defects) == (1, 1)
    upkeep = truck_upkeep(db, shop.disp, truck_id=shop.light.id)
    by_desc = {d["description"]: d for d in upkeep["defects"]}
    assert by_desc["Strap frayed"]["resolution_note"] == "New strap"
    assert by_desc["Winch won't pay out"]["resolved_at"] is None


def test_upkeep_records_are_append_only(db, shop) -> None:
    defect = report_defect(db, shop.driver_ctx[0], truck_id=shop.light.id,
                           description="Flat", severity="minor")
    db.flush()
    with pytest.raises(DBAPIError, match="append-only|permission denied"), db.begin_nested():
        db.execute(text("UPDATE truck_defects SET severity = 'minor' WHERE id = :i"),
                   {"i": defect.id})
    with pytest.raises(DBAPIError, match="append-only|permission denied"), db.begin_nested():
        db.execute(text("DELETE FROM truck_defects WHERE id = :i"), {"i": defect.id})
    assert db.get(TruckDefect, defect.id) is not None


# ------------------------------------------------------------------ maintenance and documents


def test_maintenance_rules(db, shop) -> None:
    row = record_maintenance(
        db, shop.owner, truck_id=shop.light.id, performed_on=date(2026, 12, 1),
        work="Oil and filter", odometer=48000, vendor="Main St Garage", cost_minor=8999,
        next_due_on=date(2027, 3, 1), next_due_odometer=53000,
    )
    assert row.cost_minor == 8999
    with pytest.raises(FleetError, match="after the service date"):
        record_maintenance(db, shop.owner, truck_id=shop.light.id,
                           performed_on=date(2026, 12, 1), work="Oil",
                           next_due_on=date(2026, 12, 1))
    with pytest.raises(FleetError, match="higher than the service odometer"):
        record_maintenance(db, shop.owner, truck_id=shop.light.id,
                           performed_on=date(2026, 12, 1), work="Oil", odometer=100,
                           next_due_odometer=100)
    with pytest.raises(FleetError, match="What was done is required"):
        record_maintenance(db, shop.owner, truck_id=shop.light.id,
                           performed_on=date(2026, 12, 1), work=" ")
    with pytest.raises(FleetError, match="cost must be between"):
        record_maintenance(db, shop.owner, truck_id=shop.light.id,
                           performed_on=date(2026, 12, 1), work="Oil", cost_minor=-1)
    with pytest.raises(PermissionDenied):
        record_maintenance(db, shop.disp, truck_id=shop.light.id,
                           performed_on=date(2026, 12, 1), work="Oil")


def test_documents_newest_is_current(db, shop) -> None:
    record_document(db, shop.owner, truck_id=shop.light.id, kind="insurance",
                    reference="POL-1", expires_on=date(2026, 12, 20))
    record_document(db, shop.owner, truck_id=shop.light.id, kind="insurance",
                    reference="POL-2", expires_on=date(2027, 12, 20))
    docs = {d["reference"]: d["current"] for d in
            truck_upkeep(db, shop.owner, truck_id=shop.light.id)["documents"]}
    assert docs == {"POL-1": False, "POL-2": True}
    with pytest.raises(FleetError, match="label is required"):
        record_document(db, shop.owner, truck_id=shop.light.id, kind="other",
                        reference="X", expires_on=date(2027, 1, 1))
    with pytest.raises(FleetError, match="document kind"):
        record_document(db, shop.owner, truck_id=shop.light.id, kind="title",
                        reference="X", expires_on=date(2027, 1, 1))
    with pytest.raises(PermissionDenied):
        record_document(db, shop.driver_ctx[0], truck_id=shop.light.id, kind="insurance",
                        reference="X", expires_on=date(2027, 1, 1))


# ------------------------------------------------------------------ reminders


def test_reminders_use_the_company_calendar(db, shop) -> None:
    db.get(Company, shop.company.id).timezone = "America/New_York"
    record_document(db, shop.owner, truck_id=shop.light.id, kind="registration",
                    reference="ABC123", expires_on=date(2026, 12, 13))  # yesterday: overdue
    record_document(db, shop.owner, truck_id=shop.light.id, kind="insurance",
                    reference="POL-9", expires_on=date(2027, 1, 5))  # within 30 days
    record_document(db, shop.owner, truck_id=shop.light2.id, kind="insurance",
                    reference="POL-FAR", expires_on=date(2027, 6, 1))  # outside
    record_maintenance(db, shop.owner, truck_id=shop.light.id, performed_on=date(2026, 9, 1),
                       work="Oil", next_due_on=date(2026, 12, 1))
    # A newer service replaces the older due date.
    record_maintenance(db, shop.owner, truck_id=shop.light2.id, performed_on=date(2026, 6, 1),
                       work="Old", next_due_on=date(2026, 7, 1))
    record_maintenance(db, shop.owner, truck_id=shop.light2.id, performed_on=date(2026, 12, 1),
                       work="New", next_due_on=date(2027, 6, 1))
    shop.drivers[0].license_expires_on = date(2026, 12, 30)
    report_defect(db, shop.driver_ctx[0], truck_id=shop.light2.id, description="No brakes",
                  severity="out_of_service")
    db.flush()
    rows = reminders(db, shop.disp, now=NOON)
    got = [(r.kind, r.subject, r.due_on, r.overdue) for r in rows]
    assert ("registration", "T1", date(2026, 12, 13), True) in got
    assert ("insurance", "T1", date(2027, 1, 5), False) in got
    assert ("maintenance", "T1", date(2026, 12, 1), True) in got
    assert ("driver_license", "dee", date(2026, 12, 30), False) in got
    assert any(k == "defect" and o for k, _, _, o in got)
    assert not any(r.detail.endswith("POL-FAR") or r.detail.endswith("Old") for r in rows)
    assert all(r.overdue for r in rows[:3])  # overdue first
    assert len(reminders(db, shop.disp, within_days=365, now=NOON)) > len(rows)
    with pytest.raises(FleetError):
        reminders(db, shop.disp, within_days=400)
    with pytest.raises(PermissionDenied):
        reminders(db, shop.driver_ctx[0])


def test_reminder_day_boundary_follows_timezone(db, shop) -> None:
    db.get(Company, shop.company.id).timezone = "America/New_York"
    record_document(db, shop.owner, truck_id=shop.light.id, kind="registration",
                    reference="R", expires_on=date(2026, 12, 14))
    late_evening = datetime(2026, 12, 15, 3, 0, tzinfo=UTC)  # still Dec 14 in New York
    row = next(r for r in reminders(db, shop.owner, within_days=0, now=late_evening))
    assert not row.overdue
    next_day = late_evening + timedelta(hours=6)
    assert next(r for r in reminders(db, shop.owner, within_days=0, now=next_day)).overdue


# ------------------------------------------------------------------ truck VIN


def test_truck_vin_check_digit(db, shop) -> None:
    with pytest.raises(FleetError, match="check digit"):
        create_truck(db, shop.owner, unit_number="V1", truck_class="light",
                     body_type="rollback", vin="1HGCM82633A004353")
    truck = create_truck(db, shop.owner, unit_number="V1", truck_class="light",
                         body_type="rollback", vin="1hgcm 82633a004353",
                         allow_unverified_vin=True)
    assert truck.vin == "1HGCM82633A004353"
    with pytest.raises(FleetError, match="17 letters"):
        create_truck(db, shop.owner, unit_number="V2", truck_class="light",
                     body_type="rollback", vin="1HGCM82633A00435O")


# ------------------------------------------------------------------ HTTP


def test_http_driver_inspection_and_manager_upkeep(http, db, shop) -> None:
    driver = sign_in(db, shop.driver_ctx[0])
    setup = driver.get("/trucks/for-inspection")
    assert setup.status_code == 200, setup.text
    assert [c["item"] for c in setup.json()["checklist"]] == list(ITEM_KEYS)
    sent = driver.post(f"/trucks/{shop.light.id}/inspections", {
        "kind": "pre_trip", "odometer": 1200,
        "items": answers(hydraulics=("Bed leaks down", "out_of_service")),
    })
    assert sent.status_code == 201, sent.text
    assert sent.json()["defects"] == 1 and sent.json()["truck_status"] == "out_of_service"
    assert driver.get(f"/trucks/{shop.light.id}/upkeep").status_code == 403  # no fleet.view

    owner = sign_in(db, shop.owner)
    upkeep = owner.get(f"/trucks/{shop.light.id}/upkeep").json()
    defect_id = upkeep["defects"][0]["id"]
    assert upkeep["inspections"][0]["inspected_by"] == "dee"
    back = owner.post(f"/trucks/{shop.light.id}/status",
                      {"status": "in_service", "reason": "ok"})
    assert back.status_code == 422
    assert owner.post(f"/defects/{defect_id}/resolve", {"note": "Hose replaced"}).status_code == 200
    assert owner.post(f"/trucks/{shop.light.id}/maintenance", {
        "performed_on": "2026-12-14", "work": "Hydraulic hose", "cost_minor": 15000,
    }).status_code == 201
    assert owner.post(f"/trucks/{shop.light.id}/documents", {
        "kind": "insurance", "reference": "POL-7", "expires_on": "2027-01-01",
    }).status_code == 201
    reminders_response = owner.get("/fleet/reminders?within_days=60")
    assert reminders_response.status_code == 200
    assert any(r["detail"] == "Insurance POL-7" for r in reminders_response.json())
    assert owner.get("/fleet/reminders?within_days=900").status_code == 422
    # Writes need CSRF.
    assert owner.post(f"/trucks/{shop.light.id}/defects",
                      {"description": "x", "severity": "minor"}, csrf=False).status_code == 403


def test_http_dispatcher_cannot_inspect_or_manage(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    assert disp.get("/trucks/for-inspection").status_code == 403
    assert disp.get(f"/trucks/{shop.light.id}/upkeep").status_code == 200
    assert disp.post(f"/trucks/{shop.light.id}/maintenance", {
        "performed_on": "2026-12-14", "work": "Oil"}).status_code == 403

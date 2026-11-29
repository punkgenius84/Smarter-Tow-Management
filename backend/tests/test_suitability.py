"""Pure tests for the truck suitability check (DISPATCH.md §4). Nothing is guessed."""

import pytest

from app.suitability import TruckFacts, VehicleFacts, Verdict, check_suitability

LIGHT_ROLLBACK = TruckFacts("light", "rollback", False, True, 10000)
MEDIUM_WRECKER = TruckFacts("medium", "wheel_lift", True, False, 16000)
SERVICE_VAN = TruckFacts("light", "service_vehicle", False, False, None)
CAR = VehicleFacts("light", 3500, False)


def check(service="tow", truck=LIGHT_ROLLBACK, vehicle=CAR):
    return check_suitability(service_type=service, truck=truck, vehicle=vehicle)


def test_suitable_when_every_fact_is_known_and_fits() -> None:
    result = check()
    assert (result.verdict, result.reasons, result.missing) == (Verdict.SUITABLE, (), ())
    assert not result.needs_override


@pytest.mark.parametrize(
    "truck, vehicle, reason",
    [
        (LIGHT_ROLLBACK, VehicleFacts("heavy", 30000, False), "can't tow a heavy"),
        (LIGHT_ROLLBACK, VehicleFacts("light", 12000, False), "over the truck's 10000 lb"),
        (MEDIUM_WRECKER, VehicleFacts("light", 3000, True), "low-clearance"),
        (SERVICE_VAN, CAR, "service vehicle can't tow"),
    ],
)
def test_known_facts_can_rule_a_truck_out(truck, vehicle, reason) -> None:
    result = check(truck=truck, vehicle=vehicle)
    assert result.verdict is Verdict.UNSUITABLE
    assert any(reason in r for r in result.reasons), result.reasons
    assert result.needs_override


@pytest.mark.parametrize(
    "vehicle, missing",
    [
        (
            None,
            {"vehicle", "vehicle class", "vehicle weight", "whether the vehicle is low-clearance"},
        ),
        (VehicleFacts(None, 3500, False), {"vehicle class"}),
        (VehicleFacts("light", None, False), {"vehicle weight"}),
        (VehicleFacts("light", 3500, None), {"whether the vehicle is low-clearance"}),
    ],
)
def test_missing_facts_make_it_unknown_never_suitable(vehicle, missing) -> None:
    result = check(vehicle=vehicle)
    assert result.verdict is Verdict.UNKNOWN
    assert set(result.missing) == missing
    assert result.needs_override


def test_unknown_truck_capacity_is_missing_not_assumed() -> None:
    truck = TruckFacts("heavy", "heavy_wrecker", True, True, None)
    assert check(truck=truck).missing == ("truck max tow weight",)


def test_unsuitable_wins_over_missing() -> None:
    result = check(truck=SERVICE_VAN, vehicle=VehicleFacts(None, None, None))
    assert result.verdict is Verdict.UNSUITABLE
    assert result.missing  # still reported


def test_heavier_truck_class_covers_lighter_vehicles() -> None:
    heavy = TruckFacts("heavy", "heavy_wrecker", True, True, 50000)
    for cls in ("light", "medium", "heavy"):
        assert check(truck=heavy, vehicle=VehicleFacts(cls, 20000, False)).verdict is (
            Verdict.SUITABLE
        )


@pytest.mark.parametrize("service", ["jump_start", "lockout", "tire_change", "fuel_delivery"])
def test_roadside_needs_no_vehicle_facts(service) -> None:
    assert check(service=service, truck=SERVICE_VAN, vehicle=None).verdict is Verdict.SUITABLE


def test_winch_out_needs_a_winch() -> None:
    assert check(service="winch_out", truck=LIGHT_ROLLBACK, vehicle=None).verdict is (
        Verdict.UNSUITABLE
    )
    assert check(service="winch_out", truck=MEDIUM_WRECKER, vehicle=None).verdict is (
        Verdict.SUITABLE
    )


def test_as_dict() -> None:
    assert check(vehicle=None).as_dict()["verdict"] == "unknown"

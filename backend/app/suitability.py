"""Is this truck suitable for this job? Pure (DISPATCH.md §4). Nothing is guessed.

"A truck being available does not mean it is suitable." The result is one of:

- ``suitable``: every required fact is known and every check passes;
- ``unsuitable``: a known fact rules the truck out (``reasons`` says which);
- ``unknown``: no known fact rules it out, but required facts are missing (``missing``).

``unsuitable`` and ``unknown`` both need a dispatcher override with a reason. Vehicle facts
come from what the dispatcher recorded on the job; vehicle dimensions and clearance data
from vehicle intelligence (Milestone 4) are not used, so the check is deliberately simple.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from app.job_models import TOWING_SERVICES, ServiceType

_CLASS_RANK = {"light": 1, "medium": 2, "heavy": 3}


class Verdict(enum.StrEnum):
    SUITABLE = "suitable"
    UNSUITABLE = "unsuitable"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class TruckFacts:
    truck_class: str
    body_type: str
    has_winch: bool
    low_clearance_capable: bool
    max_tow_weight_lbs: int | None


@dataclass(frozen=True)
class VehicleFacts:
    vehicle_class: str | None = None
    weight_lbs: int | None = None
    low_clearance: bool | None = None


@dataclass(frozen=True)
class Suitability:
    verdict: Verdict
    reasons: tuple[str, ...] = field(default=())
    missing: tuple[str, ...] = field(default=())

    @property
    def needs_override(self) -> bool:
        return self.verdict is not Verdict.SUITABLE

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict.value,
            "reasons": list(self.reasons),
            "missing": list(self.missing),
        }


def check_suitability(
    *, service_type: str, truck: TruckFacts, vehicle: VehicleFacts | None
) -> Suitability:
    reasons: list[str] = []
    missing: list[str] = []
    service = ServiceType(service_type)

    if service in TOWING_SERVICES:
        if truck.body_type == "service_vehicle":
            reasons.append("A service vehicle can't tow.")
        if vehicle is None:
            missing.append("vehicle")
            vehicle = VehicleFacts()
        if vehicle.vehicle_class is None:
            missing.append("vehicle class")
        elif _CLASS_RANK[truck.truck_class] < _CLASS_RANK[vehicle.vehicle_class]:
            reasons.append(
                f"A {truck.truck_class}-duty truck can't tow a {vehicle.vehicle_class} vehicle."
            )
        if vehicle.weight_lbs is None:
            missing.append("vehicle weight")
        elif truck.max_tow_weight_lbs is None:
            missing.append("truck max tow weight")
        elif vehicle.weight_lbs > truck.max_tow_weight_lbs:
            reasons.append(
                f"The vehicle ({vehicle.weight_lbs} lb) is over the truck's "
                f"{truck.max_tow_weight_lbs} lb limit."
            )
        if vehicle.low_clearance is None:
            missing.append("whether the vehicle is low-clearance")
        elif vehicle.low_clearance and not truck.low_clearance_capable:
            reasons.append("The vehicle is low-clearance and this truck isn't equipped for it.")
    elif service == ServiceType.WINCH_OUT and not truck.has_winch:
        reasons.append("A winch-out needs a truck with a winch.")

    if reasons:
        return Suitability(Verdict.UNSUITABLE, tuple(reasons), tuple(missing))
    if missing:
        return Suitability(Verdict.UNKNOWN, (), tuple(missing))
    return Suitability(Verdict.SUITABLE)

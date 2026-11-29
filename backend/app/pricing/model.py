"""Immutable pricing inputs and outputs. See docs/PRICING_ENGINE.md.

All numeric fields are ``Decimal`` (rates, quantities) or ``int`` (minor units, basis
points). Construction rejects floats.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal

from app.pricing.money import FloatNotAllowed, dec


class PricingError(Exception):
    """Base class for pricing failures. Never caught and defaulted silently."""


class InvalidContext(PricingError):
    """Inputs are missing, negative, or inconsistent."""


class ConfigurationError(PricingError):
    """A schedule/rule is malformed or ambiguous."""


class Computation(enum.StrEnum):
    FLAT = "flat"
    PER_UNIT = "per_unit"
    PER_UNIT_WITH_INCLUDED = "per_unit_with_included"
    GRADUATED_TIERS = "graduated_tiers"
    VOLUME_TIER = "volume_tier"
    PERCENTAGE = "percentage"
    MINIMUM_CHARGE = "minimum_charge"
    MAXIMUM_CHARGE = "maximum_charge"


QUANTITY_COMPUTATIONS = frozenset(
    {
        Computation.PER_UNIT,
        Computation.PER_UNIT_WITH_INCLUDED,
        Computation.GRADUATED_TIERS,
        Computation.VOLUME_TIER,
    }
)
AGGREGATE_COMPUTATIONS = frozenset(
    {Computation.PERCENTAGE, Computation.MINIMUM_CHARGE, Computation.MAXIMUM_CHARGE}
)


class RuleMode(enum.StrEnum):
    CHARGE = "charge"  # this layer prices the charge code
    EXCLUDE = "exclude"  # this layer removes the charge code (e.g. contract includes it)


class QtyRounding(enum.StrEnum):
    UP = "up_to_increment"
    NEAREST = "nearest_increment"
    DOWN = "down_to_increment"
    NONE = "none"


class Layer(enum.StrEnum):
    COMPANY_BASE = "company_base"
    ACCOUNT = "account"  # exactly one of: customer/contract schedule or program schedule


class RoundingPolicy(enum.StrEnum):
    PER_LINE = "per_line"  # each line rounded to cents once (design §5; owner decision D3)


MAX_RATE_DECIMAL_PLACES = 4


def _check_rate_precision(rate: Decimal, where: str) -> None:
    """Rates allow at most 4 decimal places (design §5)."""
    exponent = rate.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -MAX_RATE_DECIMAL_PLACES:
        raise ConfigurationError(
            f"{where}: rate allows at most {MAX_RATE_DECIMAL_PLACES} decimal places."
        )


def _reject_floats(obj: object) -> None:
    for name, value in vars(obj).items():
        if isinstance(value, float):
            raise FloatNotAllowed(f"{type(obj).__name__}.{name} must not be a float.")


@dataclass(frozen=True)
class QuantityRule:
    rounding: QtyRounding = QtyRounding.NONE
    increment: Decimal = Decimal("1")
    minimum: Decimal | None = None

    def __post_init__(self) -> None:
        _reject_floats(self)
        object.__setattr__(self, "increment", dec(self.increment))
        if self.minimum is not None:
            object.__setattr__(self, "minimum", dec(self.minimum))
        if self.increment <= 0:
            raise ConfigurationError("Quantity increment must be positive.")
        if self.minimum is not None and self.minimum < 0:
            raise ConfigurationError("Quantity minimum cannot be negative.")


@dataclass(frozen=True)
class Tier:
    """A band ending at ``up_to`` (inclusive). ``None`` means unbounded (last tier only)."""

    up_to: Decimal | None
    rate: Decimal

    def __post_init__(self) -> None:
        _reject_floats(self)
        object.__setattr__(self, "rate", dec(self.rate))
        if self.up_to is not None:
            object.__setattr__(self, "up_to", dec(self.up_to))
        if self.rate < 0:
            raise ConfigurationError("Tier rate cannot be negative.")
        _check_rate_precision(self.rate, f"Tier (up to {self.up_to})")


@dataclass(frozen=True)
class TimeWindow:
    """Local-time window in the company timezone, e.g. after-hours 22:00-06:00.

    ``start == end`` is rejected. If ``end < start`` the window wraps past midnight.
    ``weekdays`` (0=Mon..6=Sun) and ``dates`` filter on the local date of the instant;
    empty means any day. A window with only ``dates`` and start=end=None is all-day.
    """

    name: str
    start: time | None = None
    end: time | None = None
    weekdays: frozenset[int] = frozenset()
    dates: frozenset[date] = frozenset()

    def __post_init__(self) -> None:
        if (self.start is None) != (self.end is None):
            raise ConfigurationError(f"Window {self.name!r}: set both start and end, or neither.")
        if self.start is not None and self.start == self.end:
            raise ConfigurationError(f"Window {self.name!r}: start and end must differ.")
        if any(d not in range(7) for d in self.weekdays):
            raise ConfigurationError(f"Window {self.name!r}: weekdays must be 0-6.")
        if self.start is None and not self.dates and not self.weekdays:
            raise ConfigurationError(f"Window {self.name!r} would match every instant.")

    def contains(self, local: datetime) -> bool:
        if self.weekdays and local.weekday() not in self.weekdays:
            return False
        if self.dates and local.date() not in self.dates:
            return False
        if self.start is None:
            return True
        t = local.timetz().replace(tzinfo=None)
        if self.start < self.end:  # type: ignore[operator]
            return self.start <= t < self.end  # type: ignore[operator]
        return t >= self.start or t < self.end  # type: ignore[operator]


@dataclass(frozen=True)
class AppliesWhen:
    """AND of dimensions; an empty set matches any value."""

    service_types: frozenset[str] = frozenset()
    tow_authorities: frozenset[str] = frozenset()
    vehicle_classes: frozenset[str] = frozenset()
    truck_classes: frozenset[str] = frozenset()
    zones: frozenset[str] = frozenset()
    time_windows: frozenset[str] = frozenset()  # names; ANY listed window must contain the time
    # Optional add-ons (engine 0.2.0): the rule applies only when EVERY named measurement is
    # recorded with a value > 0 (e.g. winching only when winch feet were recorded). A rule
    # without this still requires its own quantity measurement (never defaulted to zero).
    measurements: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RateRule:
    id: str
    charge_code: str
    computation: Computation
    mode: RuleMode = RuleMode.CHARGE
    applies_when: AppliesWhen = field(default_factory=AppliesWhen)
    description: str = ""
    amount: Decimal | None = None  # flat / minimum / maximum (dollars)
    rate: Decimal | None = None  # per-unit rate (dollars, up to 4 dp)
    quantity_key: str | None = None  # measurement name in the context, e.g. "loaded_miles"
    quantity: QuantityRule = field(default_factory=QuantityRule)
    included_qty: Decimal = Decimal("0")
    tiers: tuple[Tier, ...] = ()
    basis_points: int | None = None
    targets: tuple[str, ...] = ()  # charge codes for percentage / minimum / maximum

    def __post_init__(self) -> None:
        _reject_floats(self)
        for name in ("amount", "rate"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, dec(value))
        object.__setattr__(self, "included_qty", dec(self.included_qty))
        object.__setattr__(self, "tiers", tuple(self.tiers))
        object.__setattr__(self, "targets", tuple(self.targets))
        self._validate()

    def _validate(self) -> None:
        c, where = self.computation, f"Rule {self.id} ({self.charge_code})"
        if not self.id or not self.charge_code:
            raise ConfigurationError("Rules need an id and a charge_code.")
        if self.mode is RuleMode.EXCLUDE:
            return
        if self.amount is not None and self.amount < 0:
            raise ConfigurationError(f"{where}: amount cannot be negative.")
        if self.rate is not None and self.rate < 0:
            raise ConfigurationError(f"{where}: rate cannot be negative.")
        if self.rate is not None:
            _check_rate_precision(self.rate, where)
        if self.included_qty < 0:
            raise ConfigurationError(f"{where}: included quantity cannot be negative.")
        needs = {
            Computation.FLAT: ("amount",),
            Computation.PER_UNIT: ("rate", "quantity_key"),
            Computation.PER_UNIT_WITH_INCLUDED: ("rate", "quantity_key"),
            Computation.GRADUATED_TIERS: ("tiers", "quantity_key"),
            Computation.VOLUME_TIER: ("tiers", "quantity_key"),
            Computation.PERCENTAGE: ("basis_points", "targets"),
            Computation.MINIMUM_CHARGE: ("amount", "targets"),
            Computation.MAXIMUM_CHARGE: ("amount", "targets"),
        }[c]
        for name in needs:
            if not getattr(self, name):
                if name == "amount" and self.amount == 0:
                    continue
                raise ConfigurationError(f"{where}: {c.value} requires {name}.")
        if c in (Computation.GRADUATED_TIERS, Computation.VOLUME_TIER):
            bounds = [t.up_to for t in self.tiers]
            if any(b is None for b in bounds[:-1]):
                raise ConfigurationError(f"{where}: only the last tier may be unbounded.")
            finite = [b for b in bounds if b is not None]
            if finite != sorted(finite) or len(set(finite)) != len(finite) or (
                finite and finite[0] <= 0
            ):
                raise ConfigurationError(f"{where}: tier bounds must be positive and increasing.")
        if c is Computation.PERCENTAGE and (self.basis_points or 0) < 0:
            raise ConfigurationError(f"{where}: basis points cannot be negative.")
        if self.charge_code in self.targets:
            raise ConfigurationError(f"{where}: a rule cannot target its own charge code.")


@dataclass(frozen=True)
class ScheduleVersion:
    layer: Layer
    schedule_id: str
    version_id: str
    version: int
    currency: str
    rules: tuple[RateRule, ...]
    time_windows: tuple[TimeWindow, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "rules", tuple(self.rules))
        object.__setattr__(self, "time_windows", tuple(self.time_windows))
        names = [w.name for w in self.time_windows]
        if len(names) != len(set(names)):
            raise ConfigurationError(f"Schedule {self.schedule_id}: duplicate window names.")
        ids = [r.id for r in self.rules]
        if len(ids) != len(set(ids)):
            raise ConfigurationError(f"Schedule {self.schedule_id}: duplicate rule ids.")
        known = set(names)
        for r in self.rules:
            missing = r.applies_when.time_windows - known
            if missing:
                raise ConfigurationError(
                    f"Rule {r.id} references unknown time window(s) {sorted(missing)}."
                )


@dataclass(frozen=True)
class Measurement:
    value: Decimal
    source: str  # e.g. "routing_estimate", "odometer", "dispatcher_entered"

    def __post_init__(self) -> None:
        _reject_floats(self)
        object.__setattr__(self, "value", dec(self.value))
        if not self.source:
            raise InvalidContext("Measurements must record their source.")


@dataclass(frozen=True)
class PricingContext:
    service_type: str
    service_time: datetime  # timezone-aware instant used for time windows
    company_timezone: str
    currency: str
    tow_authority: str | None = None
    vehicle_class: str | None = None
    truck_class: str | None = None
    zone: str | None = None
    measurements: tuple[tuple[str, Measurement], ...] = ()

    def __post_init__(self) -> None:
        if self.service_time.tzinfo is None or self.service_time.utcoffset() is None:
            raise InvalidContext("service_time must be timezone-aware.")
        m = dict(self.measurements)
        if len(m) != len(self.measurements):
            raise InvalidContext("Duplicate measurement names.")
        object.__setattr__(self, "measurements", tuple(sorted(m.items())))

    def measurement(self, key: str) -> Measurement | None:
        return dict(self.measurements).get(key)


@dataclass(frozen=True)
class Adjustment:
    """An authorized manual change. Permission checks happen in the service layer."""

    code: str
    amount_minor: int  # negative = discount/credit
    reason_code: str
    note: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.amount_minor, bool) or not isinstance(self.amount_minor, int):
            raise InvalidContext("Adjustment amount must be integer minor units.")
        if not self.reason_code.strip():
            raise InvalidContext("Adjustments require a reason code.")


@dataclass(frozen=True)
class Line:
    code: str
    rule_id: str
    layer: Layer
    schedule_version_id: str
    amount_minor: int
    raw_qty: Decimal | None = None
    billable_qty: Decimal | None = None
    rate: Decimal | None = None
    explain: str = ""


@dataclass(frozen=True)
class PriceResult:
    currency: str
    lines: tuple[Line, ...]
    adjustments: tuple[Adjustment, ...]
    subtotal_minor: int
    adjustments_minor: int
    total_minor: int
    trace: tuple[str, ...]

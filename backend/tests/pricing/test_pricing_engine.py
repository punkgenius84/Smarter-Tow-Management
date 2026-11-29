"""Pricing engine core tests (pure; no database). Maps to docs/PRICING_ENGINE.md §13.

All rates here are illustrative test values, not real or recommended prices.
"""

from datetime import UTC, date, datetime, time
from decimal import Decimal as D

import pytest

from app.pricing import (
    Adjustment,
    AppliesWhen,
    Computation,
    ConfigurationError,
    InvalidContext,
    Layer,
    Measurement,
    PricingContext,
    QtyRounding,
    QuantityRule,
    RateRule,
    RuleMode,
    ScheduleVersion,
    Tier,
    TimeWindow,
    price,
)
from app.pricing.money import FloatNotAllowed, to_minor

NY = "America/New_York"
AFTER_HOURS = TimeWindow("after_hours", time(22, 0), time(6, 0))


def flat(rid: str, code: str, amount: str, **kw) -> RateRule:
    return RateRule(rid, code, Computation.FLAT, amount=D(amount), **kw)


def per_unit(rid: str, code: str, rate: str, key: str, **kw) -> RateRule:
    return RateRule(rid, code, Computation.PER_UNIT, rate=D(rate), quantity_key=key, **kw)


def base(*rules: RateRule, windows=(AFTER_HOURS,), version: int = 7) -> ScheduleVersion:
    return ScheduleVersion(
        Layer.COMPANY_BASE, "std", f"std-v{version}", version, "USD", rules, windows
    )


def account(*rules: RateRule, windows=()) -> ScheduleVersion:
    return ScheduleVersion(Layer.ACCOUNT, "acme", "acme-v3", 3, "USD", rules, windows)


def ctx(
    when: datetime = datetime(2027, 1, 15, 17, 0, tzinfo=UTC),  # 12:00 local (EST)
    service_type: str = "tow",
    tow_authority: str | None = "consent",
    **measurements: str,
) -> PricingContext:
    return PricingContext(
        service_type=service_type,
        service_time=when,
        company_timezone=NY,
        currency="USD",
        tow_authority=tow_authority,
        vehicle_class="light",
        measurements=tuple(
            (k, Measurement(D(v), "test_input")) for k, v in measurements.items()
        ),
    )


def amounts(result) -> dict[str, int]:
    return {line.code: line.amount_minor for line in result.lines}


# --------------------------------------------------------------- worked example (§6)


def worked_example_schedule() -> ScheduleVersion:
    return base(
        flat("r101", "hookup", "95.00"),
        RateRule(
            "r102", "loaded_mile", Computation.PER_UNIT_WITH_INCLUDED, rate=D("4.00"),
            quantity_key="loaded_miles", quantity=QuantityRule(QtyRounding.UP, D("1")),
            included_qty=D("5"),
        ),
        RateRule(
            "r103", "after_hours", Computation.PERCENTAGE, basis_points=2500,
            targets=("hookup", "loaded_mile"),
            applies_when=AppliesWhen(time_windows=frozenset({"after_hours"})),
        ),
        per_unit(
            "r104", "winch_hour", "75.00", "winch_hours",
            quantity=QuantityRule(QtyRounding.UP, D("0.25"), D("0.5")),
        ),
    )


def test_design_worked_example_reproduces_exactly() -> None:
    result = price(
        ctx(datetime(2027, 1, 15, 3, 40, tzinfo=UTC), loaded_miles="18.4", winch_hours="0.3"),
        [worked_example_schedule()],
    )
    assert amounts(result) == {
        "hookup": 9500, "loaded_mile": 5600, "after_hours": 3775, "winch_hour": 3750,
    }
    assert (result.subtotal_minor, result.total_minor) == (22625, 22625)
    assert any("routing" in t or "test_input" in t for t in result.trace)


def test_pricing_is_deterministic() -> None:
    c = ctx(loaded_miles="18.4", winch_hours="0.3")
    assert price(c, [worked_example_schedule()]) == price(c, [worked_example_schedule()])


# --------------------------------------------------------------- resolution (§3.3)


def test_account_rule_replaces_company_rule() -> None:
    r = price(ctx(), [base(flat("b1", "hookup", "95.00")), account(flat("a1", "hookup", "80.00"))])
    assert amounts(r) == {"hookup": 8000}
    assert r.lines[0].layer is Layer.ACCOUNT and r.lines[0].rule_id == "a1"


def test_account_exclude_removes_charge() -> None:
    r = price(
        ctx(winch_hours="1"),
        [
            base(flat("b1", "hookup", "95.00"), per_unit("b2", "winch_hour", "75", "winch_hours")),
            account(RateRule("a1", "winch_hour", Computation.FLAT, mode=RuleMode.EXCLUDE)),
        ],
    )
    assert amounts(r) == {"hookup": 9500}
    assert any("excluded" in t for t in r.trace)


def test_account_without_rule_inherits_company_rule() -> None:
    r = price(ctx(), [base(flat("b1", "hookup", "95.00")), account(flat("a1", "dolly", "40"))])
    assert amounts(r) == {"hookup": 9500, "dolly": 4000}


def test_inapplicable_account_rule_falls_through_to_base() -> None:
    contract_lockout = flat(
        "a1", "hookup", "50.00", applies_when=AppliesWhen(service_types=frozenset({"lockout"}))
    )
    r = price(
        ctx(service_type="tow"), [base(flat("b1", "hookup", "95.00")), account(contract_lockout)]
    )
    assert r.lines[0].rule_id == "b1"


def test_no_applicable_rule_means_no_charge_never_invented() -> None:
    heavy_only = flat(
        "b1", "hookup", "300", applies_when=AppliesWhen(vehicle_classes=frozenset({"heavy"}))
    )
    r = price(ctx(), [base(heavy_only)])
    assert r.lines == () and r.total_minor == 0
    assert any("not charged" in t for t in r.trace)


def test_two_applicable_rules_in_one_layer_is_a_configuration_error() -> None:
    with pytest.raises(ConfigurationError, match="Ambiguous"):
        price(ctx(), [base(flat("b1", "hookup", "95"), flat("b2", "hookup", "90"))])


def test_schedule_set_validation() -> None:
    with pytest.raises(ConfigurationError, match="company base"):
        price(ctx(), [account(flat("a1", "hookup", "1"))])
    with pytest.raises(ConfigurationError, match="More than one"):
        price(ctx(), [base(flat("b", "x", "1")), account(), account()])
    usd_eur = ScheduleVersion(Layer.COMPANY_BASE, "s", "v", 1, "EUR", (flat("b", "x", "1"),))
    with pytest.raises(ConfigurationError, match="currency"):
        price(ctx(), [usd_eur])


@pytest.mark.parametrize(
    ("authority", "charged"), [("private_property_nonconsent", True), ("consent", False)]
)
def test_applicability_dimensions(authority: str, charged: bool) -> None:
    rule = flat(
        "b1", "admin_fee", "25",
        applies_when=AppliesWhen(tow_authorities=frozenset({"private_property_nonconsent"})),
    )
    r = price(ctx(tow_authority=authority), [base(rule)])
    assert ("admin_fee" in amounts(r)) is charged


# --------------------------------------------------------------- time windows / DST


def after_hours_flat() -> ScheduleVersion:
    return base(
        flat(
            "b1", "after_hours", "50",
            applies_when=AppliesWhen(time_windows=frozenset({"after_hours"})),
        )
    )


@pytest.mark.parametrize(
    ("utc_instant", "expected"),
    [
        (datetime(2027, 1, 16, 2, 59, tzinfo=UTC), False),  # 21:59 EST
        (datetime(2027, 1, 16, 3, 0, tzinfo=UTC), True),  # 22:00 EST (start inclusive)
        (datetime(2027, 1, 16, 10, 59, tzinfo=UTC), True),  # 05:59 EST
        (datetime(2027, 1, 16, 11, 0, tzinfo=UTC), False),  # 06:00 EST (end exclusive)
        # DST spring forward (2027-03-14): 10:30Z is 06:30 EDT -> outside.
        # A fixed -05:00 offset would wrongly give 05:30 (inside).
        (datetime(2027, 3, 14, 10, 30, tzinfo=UTC), False),
        # DST fall back (2027-11-07): 10:30Z is 05:30 EST -> inside.
        # A fixed -04:00 offset would wrongly give 06:30 (outside).
        (datetime(2027, 11, 7, 10, 30, tzinfo=UTC), True),
    ],
)
def test_after_hours_window_uses_company_timezone(utc_instant: datetime, expected: bool) -> None:
    r = price(ctx(when=utc_instant), [after_hours_flat()])
    assert ("after_hours" in amounts(r)) is expected


def test_weekend_and_holiday_windows() -> None:
    weekend = TimeWindow("weekend", weekdays=frozenset({5, 6}))
    holiday = TimeWindow("holiday", dates=frozenset({date(2027, 7, 5)}))
    rule = flat(
        "b1", "surcharge", "30",
        applies_when=AppliesWhen(time_windows=frozenset({"weekend", "holiday"})),
    )
    sched = base(rule, windows=(weekend, holiday))
    saturday = datetime(2027, 1, 16, 17, 0, tzinfo=UTC)
    monday_holiday = datetime(2027, 7, 5, 16, 0, tzinfo=UTC)
    plain_tuesday = datetime(2027, 1, 19, 17, 0, tzinfo=UTC)
    assert "surcharge" in amounts(price(ctx(when=saturday), [sched]))
    assert "surcharge" in amounts(price(ctx(when=monday_holiday), [sched]))
    assert "surcharge" not in amounts(price(ctx(when=plain_tuesday), [sched]))


def test_window_validation() -> None:
    with pytest.raises(ConfigurationError):
        TimeWindow("bad", time(6), time(6))
    with pytest.raises(ConfigurationError, match="every instant"):
        TimeWindow("always")
    with pytest.raises(ConfigurationError, match="unknown time window"):
        base(flat("b1", "x", "1", applies_when=AppliesWhen(time_windows=frozenset({"nope"}))))


# --------------------------------------------------------------- quantities (§4.3)


@pytest.mark.parametrize(
    ("rounding", "increment", "minimum", "raw", "billable"),
    [
        (QtyRounding.UP, "1", None, "18.1", "19"),
        (QtyRounding.UP, "1", None, "18.0", "18"),
        (QtyRounding.NEAREST, "1", None, "18.5", "19"),
        (QtyRounding.NEAREST, "1", None, "18.49", "18"),
        (QtyRounding.DOWN, "1", None, "18.9", "18"),
        (QtyRounding.UP, "0.25", None, "1.01", "1.25"),
        (QtyRounding.UP, "0.25", "0.5", "0.1", "0.5"),
        (QtyRounding.NONE, "1", None, "18.37", "18.37"),
        (QtyRounding.UP, "1", None, "0", "0"),
    ],
)
def test_quantity_rounding(rounding, increment, minimum, raw, billable) -> None:
    rule = per_unit(
        "b1", "labor_hour", "1.00", "hours",
        quantity=QuantityRule(rounding, D(increment), D(minimum) if minimum else None),
    )
    line = price(ctx(hours=raw), [base(rule)]).lines[0]
    assert line.billable_qty == D(billable)
    assert line.amount_minor == to_minor(D(billable))


def test_included_units_larger_than_quantity_bill_zero() -> None:
    rule = RateRule(
        "b1", "loaded_mile", Computation.PER_UNIT_WITH_INCLUDED, rate=D("4"),
        quantity_key="loaded_miles", included_qty=D("10"),
    )
    line = price(ctx(loaded_miles="3"), [base(rule)]).lines[0]
    assert (line.billable_qty, line.amount_minor) == (D(0), 0)


def test_missing_measurement_is_an_error_not_zero() -> None:
    with pytest.raises(InvalidContext, match="required"):
        price(ctx(), [base(per_unit("b1", "loaded_mile", "4", "loaded_miles"))])


def test_negative_measurement_is_rejected() -> None:
    with pytest.raises(InvalidContext, match="negative"):
        price(ctx(loaded_miles="-1"), [base(per_unit("b1", "loaded_mile", "4", "loaded_miles"))])


# --------------------------------------------------------------- tiers (§4.2)

TIERS = (Tier(D("25"), D("4.00")), Tier(D("50"), D("3.00")), Tier(None, D("2.00")))


@pytest.mark.parametrize(
    ("miles", "graduated", "volume"),
    [
        ("25", 10000, 10000),  # band edge is inclusive
        ("26", 10300, 7800),
        ("50", 17500, 15000),
        ("51", 17700, 10200),
        ("0", 0, 0),
    ],
)
def test_graduated_vs_volume_tiers(miles: str, graduated: int, volume: int) -> None:
    def tier_rule(comp: Computation) -> ScheduleVersion:
        return base(RateRule("b1", "loaded_mile", comp, tiers=TIERS, quantity_key="m"))

    assert price(ctx(m=miles), [tier_rule(Computation.GRADUATED_TIERS)]).total_minor == graduated
    assert price(ctx(m=miles), [tier_rule(Computation.VOLUME_TIER)]).total_minor == volume


def test_bounded_tiers_reject_quantity_beyond_last_band() -> None:
    bounded = (Tier(D("10"), D("1")),)
    for comp in (Computation.GRADUATED_TIERS, Computation.VOLUME_TIER):
        with pytest.raises(ConfigurationError, match="exceeds"):
            price(ctx(m="11"), [base(RateRule("b1", "x", comp, tiers=bounded, quantity_key="m"))])


def test_tier_validation() -> None:
    with pytest.raises(ConfigurationError, match="increasing"):
        RateRule("b", "x", Computation.GRADUATED_TIERS, quantity_key="m",
                 tiers=(Tier(D("50"), D("1")), Tier(D("25"), D("1"))))
    with pytest.raises(ConfigurationError, match="last tier"):
        RateRule("b", "x", Computation.VOLUME_TIER, quantity_key="m",
                 tiers=(Tier(None, D("1")), Tier(D("25"), D("1"))))


@pytest.mark.parametrize("comp", [Computation.GRADUATED_TIERS, Computation.VOLUME_TIER])
def test_tier_rates_accept_four_decimal_places(comp: Computation) -> None:
    rule = RateRule(
        "b1", "loaded_mile", comp, quantity_key="m",
        tiers=(Tier(D("10"), D("3.1234")), Tier(None, D("2.0001"))),
    )
    assert price(ctx(m="11"), [base(rule)]).total_minor == to_minor(
        D("10") * D("3.1234") + D("1") * D("2.0001")
        if comp is Computation.GRADUATED_TIERS else D("11") * D("2.0001")
    )


def test_tier_rates_reject_more_than_four_decimal_places() -> None:
    with pytest.raises(ConfigurationError, match="4 decimal"):
        Tier(D("10"), D("3.12345"))
    with pytest.raises(ConfigurationError, match="4 decimal"):
        Tier(None, D("0.00001"))


# --------------------------------------------------------------- money (§5)


@pytest.mark.parametrize(
    ("rate", "qty", "cents"),
    [
        ("0.3350", "3", 101),  # 1.005 -> 1.01 (half-up, not banker's 1.00)
        ("0.3350", "1.5", 50),  # 0.5025 -> 0.50
        ("0.0050", "1", 1),  # 0.005 -> 0.01
        ("0.0049", "1", 0),
        ("1000000000.0000", "1", 100000000000),  # large values stay exact
    ],
)
def test_per_line_half_up_rounding(rate: str, qty: str, cents: int) -> None:
    assert price(ctx(q=qty), [base(per_unit("b1", "x", rate, "q"))]).total_minor == cents


def test_percentage_rounds_half_up_on_rounded_targets() -> None:
    sched = base(
        flat("b1", "hookup", "0.10"),
        RateRule("b2", "fuel", Computation.PERCENTAGE, basis_points=2500, targets=("hookup",)),
    )
    assert amounts(price(ctx(), [sched]))["fuel"] == 3  # 25% of $0.10 = 0.025 -> 0.03


def test_floats_are_rejected_everywhere() -> None:
    with pytest.raises(FloatNotAllowed):
        RateRule("b1", "hookup", Computation.FLAT, amount=95.0)  # type: ignore[arg-type]
    with pytest.raises(FloatNotAllowed):
        Measurement(18.4, "odometer")  # type: ignore[arg-type]
    with pytest.raises(FloatNotAllowed):
        QuantityRule(QtyRounding.UP, 0.25)  # type: ignore[arg-type]
    with pytest.raises(InvalidContext):
        Adjustment("disc", -1.5, "goodwill")  # type: ignore[arg-type]


def test_rate_precision_and_sign_validation() -> None:
    with pytest.raises(ConfigurationError, match="4 decimal"):
        per_unit("b1", "x", "1.00001", "q")
    with pytest.raises(ConfigurationError, match="negative"):
        flat("b1", "x", "-1")


# --------------------------------------------------------------- percentage / min / max


def test_percentage_targets_only_listed_codes_and_excluded_targets_count_zero() -> None:
    sched = base(
        flat("b1", "hookup", "100"),
        flat("b2", "dolly", "40"),
        RateRule("b3", "after_hours", Computation.PERCENTAGE, basis_points=1000,
                 targets=("hookup", "winch_hour")),  # winch not charged -> 0
    )
    assert amounts(price(ctx(), [sched]))["after_hours"] == 1000


def test_percentage_cannot_target_percentage() -> None:
    sched = base(
        flat("b1", "hookup", "100"),
        RateRule("b2", "p1", Computation.PERCENTAGE, basis_points=1000, targets=("hookup",)),
        RateRule("b3", "p2", Computation.PERCENTAGE, basis_points=1000, targets=("p1",)),
    )
    with pytest.raises(ConfigurationError, match="cannot reference"):
        price(ctx(), [sched])


def test_minimum_charge_tops_up_only_when_below_floor() -> None:
    def sched(hookup: str) -> ScheduleVersion:
        return base(
            flat("b1", "hookup", hookup),
            RateRule("b2", "minimum", Computation.MINIMUM_CHARGE, amount=D("150"),
                     targets=("hookup",)),
        )

    low = price(ctx(), [sched("95")])
    assert amounts(low) == {"hookup": 9500, "minimum": 5500} and low.total_minor == 15000
    assert amounts(price(ctx(), [sched("200")])) == {"hookup": 20000}


def test_maximum_charge_caps_targets() -> None:
    sched = base(
        per_unit("b1", "storage_day", "50", "days"),
        RateRule("b2", "storage_cap", Computation.MAXIMUM_CHARGE, amount=D("300"),
                 targets=("storage_day",)),
    )
    r = price(ctx(days="10"), [sched])
    assert amounts(r) == {"storage_day": 50000, "storage_cap": -20000} and r.total_minor == 30000


# --------------------------------------------------------------- adjustments (§9)


def test_adjustments_apply_after_lines_and_are_traced() -> None:
    r = price(
        ctx(), [base(flat("b1", "hookup", "95"))],
        [Adjustment("goodwill", -1500, "customer_goodwill", "slow ETA")],
    )
    assert (r.subtotal_minor, r.adjustments_minor, r.total_minor) == (9500, -1500, 8000)
    assert any("customer_goodwill" in t for t in r.trace)


def test_adjustment_cannot_make_total_negative() -> None:
    with pytest.raises(InvalidContext, match="below zero"):
        price(ctx(), [base(flat("b1", "hookup", "95"))], [Adjustment("x", -9501, "reason")])


def test_adjustment_requires_reason() -> None:
    with pytest.raises(InvalidContext, match="reason"):
        Adjustment("x", -100, "   ")


# --------------------------------------------------------------- context validation


def test_context_requires_aware_time_and_known_timezone() -> None:
    with pytest.raises(InvalidContext, match="timezone-aware"):
        PricingContext("tow", datetime(2027, 1, 1, 12), NY, "USD")
    bad_tz = PricingContext("tow", datetime(2027, 1, 1, tzinfo=UTC), "Mars/Base", "USD")
    with pytest.raises(InvalidContext, match="Unknown timezone"):
        price(bad_tz, [base(flat("b1", "x", "1"))])


# ------------------------------------------------------------------ optional add-ons (0.2.0)


def _gate(*names: str) -> AppliesWhen:
    return AppliesWhen(measurements=frozenset(names))


def test_rule_gated_on_a_measurement_applies_only_when_recorded_and_positive() -> None:
    schedule = base(
        flat("hook", "hookup", "125.00"),
        flat("winch", "winch", "185.00", applies_when=_gate("winch_feet")),
    )
    assert "winch" not in amounts(price(ctx(), [schedule]))  # not recorded: not charged
    assert "winch" not in amounts(price(ctx(winch_feet="0"), [schedule]))  # zero: not charged
    assert amounts(price(ctx(winch_feet="0.5"), [schedule]))["winch"] == 18500


def test_gate_requires_every_named_measurement() -> None:
    both = flat("x", "x", "10", applies_when=_gate("a", "b"))
    assert "x" not in amounts(price(ctx(a="1"), [base(both)]))
    assert amounts(price(ctx(a="1", b="2"), [base(both)]))["x"] == 1000


def test_ungated_quantity_rule_still_requires_its_measurement() -> None:
    miles = per_unit("m", "mileage", "2.00", "deadhead_miles")
    with pytest.raises(InvalidContext, match="never defaulted to zero"):
        price(ctx(), [base(miles)])


def test_engine_version_marks_the_new_semantics() -> None:
    from app.pricing import ENGINE_VERSION

    assert ENGINE_VERSION == "0.2.0"

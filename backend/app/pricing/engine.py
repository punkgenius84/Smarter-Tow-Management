"""Pure pricing engine: no database, network, or clock access. See docs/PRICING_ENGINE.md §6.

``price()`` resolves rules per charge code across schedule layers (account over company
base), computes lines in a fixed order, applies minimum/maximum charges, then authorized
adjustments, and returns line items, totals, and a human-readable trace.

Not yet implemented (pending owner decisions): regulatory rate ceilings (D4) and tax (D7).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.pricing.model import (
    AGGREGATE_COMPUTATIONS,
    QUANTITY_COMPUTATIONS,
    Adjustment,
    Computation,
    ConfigurationError,
    InvalidContext,
    Layer,
    Line,
    PriceResult,
    PricingContext,
    QtyRounding,
    RateRule,
    RoundingPolicy,
    RuleMode,
    ScheduleVersion,
    TimeWindow,
)
from app.pricing.money import PRICING_CONTEXT, format_usd, minor_to_decimal, to_minor

ENGINE_VERSION = "0.2.0"  # 0.2.0: AppliesWhen.measurements (optional add-ons)

# Most specific first. Exactly one account-level schedule per job (design §3.2, D2).
_LAYER_PRECEDENCE = (Layer.ACCOUNT, Layer.COMPANY_BASE)


def price(
    context: PricingContext,
    schedules: Sequence[ScheduleVersion],
    adjustments: Sequence[Adjustment] = (),
    *,
    rounding: RoundingPolicy = RoundingPolicy.PER_LINE,
) -> PriceResult:
    with localcontext(PRICING_CONTEXT):
        return _price(context, schedules, tuple(adjustments), rounding)


def _price(
    context: PricingContext,
    schedules: Sequence[ScheduleVersion],
    adjustments: tuple[Adjustment, ...],
    rounding: RoundingPolicy,
) -> PriceResult:
    if rounding is not RoundingPolicy.PER_LINE:
        raise ConfigurationError(f"Unsupported rounding policy {rounding!r}.")
    by_layer = _index_layers(schedules, context.currency)
    local_time = _local_time(context)
    trace: list[str] = [
        f"engine {ENGINE_VERSION}; local service time {local_time.isoformat()} "
        f"({context.company_timezone})"
    ]

    resolved = _resolve(context, by_layer, local_time, trace)

    # Fixed computation order (design §6): component lines, then percentage lines (which
    # may target only component lines), then minimum/maximum charges.
    lines: dict[str, Line] = {}
    for code, (sched, rule) in resolved.items():
        if rule.computation not in AGGREGATE_COMPUTATIONS:
            lines[code] = _component_line(context, sched, rule)
    for code, (sched, rule) in resolved.items():
        if rule.computation is Computation.PERCENTAGE:
            lines[code] = _percentage_line(sched, rule, lines, resolved)
    for code, (sched, rule) in resolved.items():
        if rule.computation in (Computation.MINIMUM_CHARGE, Computation.MAXIMUM_CHARGE):
            line = _floor_cap_line(sched, rule, lines, resolved)
            if line is not None:
                lines[code] = line

    ordered = tuple(lines[c] for c in resolved if c in lines)
    for line in ordered:
        trace.append(f"line {line.code}: {format_usd(line.amount_minor)} — {line.explain}")

    subtotal = sum(line.amount_minor for line in ordered)
    adj_total = sum(a.amount_minor for a in adjustments)
    for a in adjustments:
        trace.append(f"adjustment {a.code}: {format_usd(a.amount_minor)} ({a.reason_code})")
    total = subtotal + adj_total
    if total < 0:
        raise InvalidContext("Adjustments cannot take the total below zero.")
    trace.append(
        f"totals: subtotal {format_usd(subtotal)}, adjustments {format_usd(adj_total)}, "
        f"total {format_usd(total)}"
    )
    return PriceResult(
        currency=context.currency,
        lines=ordered,
        adjustments=adjustments,
        subtotal_minor=subtotal,
        adjustments_minor=adj_total,
        total_minor=total,
        trace=tuple(trace),
    )


# ------------------------------------------------------------------ resolution


def _index_layers(
    schedules: Sequence[ScheduleVersion], currency: str
) -> dict[Layer, ScheduleVersion]:
    by_layer: dict[Layer, ScheduleVersion] = {}
    for s in schedules:
        if s.layer in by_layer:
            raise ConfigurationError(f"More than one {s.layer.value} schedule supplied.")
        if s.currency != currency:
            raise ConfigurationError(
                f"Schedule {s.schedule_id} currency {s.currency} != context {currency}."
            )
        by_layer[s.layer] = s
    if Layer.COMPANY_BASE not in by_layer:
        raise ConfigurationError("A company base schedule is required.")
    return by_layer


def _local_time(context: PricingContext) -> datetime:
    try:
        tz = ZoneInfo(context.company_timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidContext(f"Unknown timezone {context.company_timezone!r}.") from exc
    return context.service_time.astimezone(tz)


def _matches(
    rule: RateRule, context: PricingContext, windows: dict[str, TimeWindow], local: datetime
) -> bool:
    aw = rule.applies_when
    checks = (
        (aw.service_types, context.service_type),
        (aw.tow_authorities, context.tow_authority),
        (aw.vehicle_classes, context.vehicle_class),
        (aw.truck_classes, context.truck_class),
        (aw.zones, context.zone),
    )
    for allowed, value in checks:
        if allowed and value not in allowed:
            return False
    if aw.time_windows and not any(windows[n].contains(local) for n in aw.time_windows):
        return False
    for name in aw.measurements:
        recorded = context.measurement(name)
        if recorded is None or recorded.value <= 0:
            return False
    return True


def _resolve(
    context: PricingContext,
    by_layer: dict[Layer, ScheduleVersion],
    local: datetime,
    trace: list[str],
) -> dict[str, tuple[ScheduleVersion, RateRule]]:
    """Per charge code: most specific layer with an applicable rule wins (replace),
    an applicable EXCLUDE removes the code, no applicable rule falls through (inherit)."""
    codes: list[str] = []
    for layer in reversed(_LAYER_PRECEDENCE):  # base codes first for stable line order
        for rule in by_layer.get(layer, _EMPTY).rules:
            if rule.charge_code not in codes:
                codes.append(rule.charge_code)

    resolved: dict[str, tuple[ScheduleVersion, RateRule]] = {}
    for code in codes:
        for layer in _LAYER_PRECEDENCE:
            sched = by_layer.get(layer)
            if sched is None:
                continue
            windows = {w.name: w for w in sched.time_windows}
            hits = [
                r
                for r in sched.rules
                if r.charge_code == code and _matches(r, context, windows, local)
            ]
            if len(hits) > 1:
                raise ConfigurationError(
                    f"Ambiguous rules for {code} in {layer.value} schedule "
                    f"{sched.schedule_id} v{sched.version}: {[r.id for r in hits]}."
                )
            if not hits:
                continue
            rule = hits[0]
            if rule.mode is RuleMode.EXCLUDE:
                trace.append(
                    f"resolve {code}: excluded by {layer.value} v{sched.version} {rule.id}"
                )
            else:
                resolved[code] = (sched, rule)
                trace.append(f"resolve {code}: {layer.value} v{sched.version} {rule.id}")
            break
        else:
            trace.append(f"resolve {code}: no applicable rule; not charged")
    return resolved


class _Empty:
    rules: tuple[RateRule, ...] = ()


_EMPTY = _Empty()


# ------------------------------------------------------------------ computation


def _billable_qty(context: PricingContext, rule: RateRule) -> tuple[Decimal, Decimal, str]:
    m = context.measurement(rule.quantity_key or "")
    if m is None:
        raise InvalidContext(
            f"{rule.charge_code}: measurement {rule.quantity_key!r} is required (never "
            "defaulted to zero)."
        )
    raw = m.value
    if raw < 0:
        raise InvalidContext(f"{rule.charge_code}: {rule.quantity_key} cannot be negative.")
    q, inc = raw, rule.quantity.increment
    mode = {
        QtyRounding.UP: ROUND_CEILING,
        QtyRounding.DOWN: ROUND_FLOOR,
        QtyRounding.NEAREST: ROUND_HALF_UP,
    }.get(rule.quantity.rounding)
    if mode is not None:
        q = (raw / inc).quantize(Decimal(1), rounding=mode) * inc
    notes = [f"{raw} {rule.quantity_key} ({m.source})"]
    if q != raw:
        notes.append(f"rounded {rule.quantity.rounding.value} {inc} → {q}")
    if rule.quantity.minimum is not None and q < rule.quantity.minimum:
        q = rule.quantity.minimum
        notes.append(f"minimum {q}")
    return raw, q, "; ".join(notes)


def _component_line(context: PricingContext, sched: ScheduleVersion, rule: RateRule) -> Line:
    base = dict(
        code=rule.charge_code,
        rule_id=rule.id,
        layer=sched.layer,
        schedule_version_id=sched.version_id,
    )
    c = rule.computation
    if c is Computation.FLAT:
        amount = rule.amount or Decimal(0)
        return Line(**base, amount_minor=to_minor(amount), explain=f"flat {amount}")
    if c not in QUANTITY_COMPUTATIONS:  # pragma: no cover - guarded by caller
        raise ConfigurationError(f"Unexpected computation {c}.")

    raw, q, note = _billable_qty(context, rule)
    if c is Computation.PER_UNIT:
        amount = (rule.rate or Decimal(0)) * q
        explain = f"{note}; {q} × {rule.rate}"
        return Line(
            **base, amount_minor=to_minor(amount), raw_qty=raw, billable_qty=q,
            rate=rule.rate, explain=explain,
        )
    if c is Computation.PER_UNIT_WITH_INCLUDED:
        billable = max(Decimal(0), q - rule.included_qty)
        amount = (rule.rate or Decimal(0)) * billable
        explain = f"{note}; {rule.included_qty} included; {billable} × {rule.rate}"
        return Line(
            **base, amount_minor=to_minor(amount), raw_qty=raw, billable_qty=billable,
            rate=rule.rate, explain=explain,
        )
    if c is Computation.GRADUATED_TIERS:
        amount, parts, prev = Decimal(0), [], Decimal(0)
        for tier in rule.tiers:
            top = q if tier.up_to is None else min(q, tier.up_to)
            if top <= prev:
                break
            amount += (top - prev) * tier.rate
            parts.append(f"{top - prev} × {tier.rate}")
            prev = top
        if q > prev:
            raise ConfigurationError(f"{rule.id}: quantity {q} exceeds the last tier.")
        return Line(
            **base, amount_minor=to_minor(amount), raw_qty=raw, billable_qty=q,
            explain=f"{note}; graduated " + " + ".join(parts or ["0"]),
        )
    # VOLUME_TIER: the band containing q (bounds inclusive) prices every unit.
    for tier in rule.tiers:
        if tier.up_to is None or q <= tier.up_to:
            amount = q * tier.rate
            return Line(
                **base, amount_minor=to_minor(amount), raw_qty=raw, billable_qty=q,
                rate=tier.rate, explain=f"{note}; volume band ≤{tier.up_to}: {q} × {tier.rate}",
            )
    raise ConfigurationError(f"{rule.id}: quantity {q} exceeds the last tier.")


def _target_sum(
    rule: RateRule,
    lines: dict[str, Line],
    resolved: dict[str, tuple[ScheduleVersion, RateRule]],
    allowed: frozenset[Computation],
) -> int:
    total = 0
    for t in rule.targets:
        if t in resolved and resolved[t][1].computation not in allowed:
            raise ConfigurationError(
                f"{rule.id}: target {t} is a {resolved[t][1].computation.value} line, which "
                f"{rule.computation.value} rules cannot reference."
            )
        total += lines[t].amount_minor if t in lines else 0
    return total


def _percentage_line(
    sched: ScheduleVersion,
    rule: RateRule,
    lines: dict[str, Line],
    resolved: dict[str, tuple[ScheduleVersion, RateRule]],
) -> Line:
    allowed = frozenset(Computation) - AGGREGATE_COMPUTATIONS
    basis = _target_sum(rule, lines, resolved, allowed)
    bp = rule.basis_points or 0
    amount = minor_to_decimal(basis) * Decimal(bp) / Decimal(10000)
    return Line(
        code=rule.charge_code, rule_id=rule.id, layer=sched.layer,
        schedule_version_id=sched.version_id, amount_minor=to_minor(amount),
        explain=f"{(Decimal(bp) / 100).normalize():f}% of {list(rule.targets)} "
        f"({format_usd(basis)})",
    )


def _floor_cap_line(
    sched: ScheduleVersion,
    rule: RateRule,
    lines: dict[str, Line],
    resolved: dict[str, tuple[ScheduleVersion, RateRule]],
) -> Line | None:
    allowed = frozenset(Computation) - {Computation.MINIMUM_CHARGE, Computation.MAXIMUM_CHARGE}
    current = _target_sum(rule, lines, resolved, allowed)
    limit = to_minor(rule.amount or Decimal(0))
    if rule.computation is Computation.MINIMUM_CHARGE:
        delta = max(0, limit - current)
        label = "minimum"
    else:
        delta = min(0, limit - current)
        label = "maximum"
    if delta == 0:
        return None
    return Line(
        code=rule.charge_code, rule_id=rule.id, layer=sched.layer,
        schedule_version_id=sched.version_id, amount_minor=delta,
        explain=f"{label} {format_usd(limit)} on {list(rule.targets)} "
        f"(was {format_usd(current)})",
    )

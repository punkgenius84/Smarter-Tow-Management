"""Self-contained, hashed pricing snapshots and replay verification (design §10).

A snapshot copies the full context, every schedule version's rules and windows, the
adjustments, and the result. ``replay()`` re-prices from the snapshot alone and confirms
the recorded lines and totals are reproduced exactly, so historical documents remain
explainable even after schedules change or are archived.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from typing import Any

from app.pricing.engine import ENGINE_VERSION, price
from app.pricing.model import (
    Adjustment,
    AppliesWhen,
    Computation,
    Layer,
    Measurement,
    PriceResult,
    PricingContext,
    PricingError,
    QtyRounding,
    QuantityRule,
    RateRule,
    RuleMode,
    ScheduleVersion,
    Tier,
    TimeWindow,
)

SCHEMA_VERSION = 1


class SnapshotMismatch(PricingError):
    """Replaying a snapshot did not reproduce its recorded result."""


# ------------------------------------------------------------------ encoding


def _encode(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, int | str):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat()
    if isinstance(value, frozenset | set):
        return sorted(_encode(v) for v in value)
    if isinstance(value, tuple | list):
        return [_encode(v) for v in value]
    if is_dataclass(value):
        return {f.name: _encode(getattr(value, f.name)) for f in fields(value)}
    raise TypeError(f"Cannot encode {type(value).__name__} in a pricing snapshot.")


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def payload_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def build_snapshot(
    context: PricingContext,
    schedules: tuple[ScheduleVersion, ...] | list[ScheduleVersion],
    adjustments: tuple[Adjustment, ...] | list[Adjustment],
    result: PriceResult,
) -> dict[str, Any]:
    """Return ``{"payload": ..., "payload_sha256": ...}`` ready to persist (JSONB + hash)."""
    payload = {
        "schema_version": SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "currency": result.currency,
        "context": _encode(context),
        "schedules": [_encode(s) for s in schedules],
        "adjustments": [_encode(a) for a in adjustments],
        "lines": [_encode(line) for line in result.lines],
        "totals": {
            "subtotal_minor": result.subtotal_minor,
            "adjustments_minor": result.adjustments_minor,
            "total_minor": result.total_minor,
        },
        "trace": list(result.trace),
    }
    return {"payload": payload, "payload_sha256": payload_sha256(payload)}


# ------------------------------------------------------------------ decoding


def _d(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _decode_context(d: dict[str, Any]) -> PricingContext:
    return PricingContext(
        service_type=d["service_type"],
        service_time=datetime.fromisoformat(d["service_time"]),
        company_timezone=d["company_timezone"],
        currency=d["currency"],
        tow_authority=d["tow_authority"],
        vehicle_class=d["vehicle_class"],
        truck_class=d["truck_class"],
        zone=d["zone"],
        measurements=tuple(
            (name, Measurement(Decimal(m["value"]), m["source"]))
            for name, m in d["measurements"]
        ),
    )


def _decode_window(d: dict[str, Any]) -> TimeWindow:
    return TimeWindow(
        name=d["name"],
        start=time.fromisoformat(d["start"]) if d["start"] else None,
        end=time.fromisoformat(d["end"]) if d["end"] else None,
        weekdays=frozenset(d["weekdays"]),
        dates=frozenset(date.fromisoformat(x) for x in d["dates"]),
    )


def _decode_rule(d: dict[str, Any]) -> RateRule:
    aw = d["applies_when"]
    q = d["quantity"]
    return RateRule(
        id=d["id"],
        charge_code=d["charge_code"],
        computation=Computation(d["computation"]),
        mode=RuleMode(d["mode"]),
        applies_when=AppliesWhen(**{k: frozenset(v) for k, v in aw.items()}),
        description=d["description"],
        amount=_d(d["amount"]),
        rate=_d(d["rate"]),
        quantity_key=d["quantity_key"],
        quantity=QuantityRule(
            QtyRounding(q["rounding"]), Decimal(q["increment"]), _d(q["minimum"])
        ),
        included_qty=Decimal(d["included_qty"]),
        tiers=tuple(Tier(_d(t["up_to"]), Decimal(t["rate"])) for t in d["tiers"]),
        basis_points=d["basis_points"],
        targets=tuple(d["targets"]),
    )


def _decode_schedule(d: dict[str, Any]) -> ScheduleVersion:
    return ScheduleVersion(
        layer=Layer(d["layer"]),
        schedule_id=d["schedule_id"],
        version_id=d["version_id"],
        version=d["version"],
        currency=d["currency"],
        rules=tuple(_decode_rule(r) for r in d["rules"]),
        time_windows=tuple(_decode_window(w) for w in d["time_windows"]),
    )


def _decode_adjustment(d: dict[str, Any]) -> Adjustment:
    return Adjustment(d["code"], d["amount_minor"], d["reason_code"], d["note"])


_REQUIRED_PAYLOAD_FIELDS: dict[str, type | tuple[type, ...]] = {
    "schema_version": int,
    "engine_version": str,
    "currency": str,
    "context": dict,
    "schedules": list,
    "adjustments": list,
    "lines": list,
    "totals": dict,
    "trace": list,
}
_TOTAL_FIELDS = ("subtotal_minor", "adjustments_minor", "total_minor")


def _validate_structure(snapshot: Any) -> dict[str, Any]:
    """Fail closed on a malformed snapshot instead of raising KeyError/TypeError later."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("payload"), dict):
        raise SnapshotMismatch("Snapshot must be an object with a 'payload' object.")
    if not isinstance(snapshot.get("payload_sha256"), str):
        raise SnapshotMismatch("Snapshot is missing its payload hash.")
    payload = snapshot["payload"]
    for name, expected in _REQUIRED_PAYLOAD_FIELDS.items():
        if name not in payload:
            raise SnapshotMismatch(f"Snapshot payload is missing {name!r}.")
        value = payload[name]
        if isinstance(value, bool) or not isinstance(value, expected):
            raise SnapshotMismatch(f"Snapshot field {name!r} has the wrong type.")
    for name in _TOTAL_FIELDS:
        value = payload["totals"].get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise SnapshotMismatch(f"Snapshot total {name!r} must be integer minor units.")
    return payload


def replay(snapshot: dict[str, Any]) -> PriceResult:
    """Verify structure and hash, re-price from the snapshot alone, require an exact match.

    Fails closed with ``SnapshotMismatch`` for any malformed, tampered, or
    non-reproducible snapshot, including a relabelled currency.
    """
    payload = _validate_structure(snapshot)
    if payload_sha256(payload) != snapshot["payload_sha256"]:
        raise SnapshotMismatch("Snapshot hash does not match its payload (tampered or corrupt).")
    if payload["schema_version"] != SCHEMA_VERSION:
        raise SnapshotMismatch(f"Unsupported snapshot schema {payload['schema_version']}.")
    if payload["engine_version"] != ENGINE_VERSION:
        raise SnapshotMismatch(
            f"Snapshot engine {payload['engine_version']} != current {ENGINE_VERSION}; "
            "replay with the recorded engine version."
        )
    try:
        result = price(
            _decode_context(payload["context"]),
            [_decode_schedule(s) for s in payload["schedules"]],
            [_decode_adjustment(a) for a in payload["adjustments"]],
        )
    except (PricingError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise SnapshotMismatch(f"Snapshot cannot be replayed: {exc}") from exc
    if payload["currency"] != result.currency:
        raise SnapshotMismatch(
            f"Snapshot currency {payload['currency']!r} does not match the replayed "
            f"currency {result.currency!r}."
        )
    replayed_lines = [_encode(line) for line in result.lines]
    replayed_totals = {
        "subtotal_minor": result.subtotal_minor,
        "adjustments_minor": result.adjustments_minor,
        "total_minor": result.total_minor,
    }
    if replayed_lines != payload["lines"] or replayed_totals != payload["totals"]:
        raise SnapshotMismatch("Replaying the snapshot produced different lines or totals.")
    return result


def encode_schedule_definition(schedule: ScheduleVersion) -> dict[str, Any]:
    """The persisted form of a schedule's rules and windows (same encoding as snapshots)."""
    return {
        "rules": [_encode(r) for r in schedule.rules],
        "time_windows": [_encode(w) for w in schedule.time_windows],
    }


def decode_schedule_definition(
    definition: dict[str, Any],
    *,
    schedule_id: str,
    version_id: str,
    version: int,
    currency: str,
    layer: Layer = Layer.COMPANY_BASE,
) -> ScheduleVersion:
    """Rebuild a ``ScheduleVersion``; raises ``PricingError``/``KeyError``/``TypeError``/
    ``ValueError`` for a malformed definition (callers turn that into a domain error)."""
    return ScheduleVersion(
        layer=layer,
        schedule_id=schedule_id,
        version_id=version_id,
        version=version,
        currency=currency,
        rules=tuple(_decode_rule(r) for r in definition["rules"]),
        time_windows=tuple(_decode_window(w) for w in definition.get("time_windows", [])),
    )


def encode_adjustment(adjustment: Adjustment) -> dict[str, Any]:
    """An adjustment in snapshot form (as stored in a payload's ``adjustments``)."""
    return _encode(adjustment)


def decode_inputs(
    payload: dict[str, Any],
) -> tuple[PricingContext, list[ScheduleVersion], list[Adjustment]]:
    """The pricing inputs a snapshot payload was built from (no hash or replay check).

    For deriving a new calculation from a verified snapshot, e.g. a final invoice that
    reuses an accepted quote's rules. Raises ``SnapshotMismatch`` if they don't decode.
    """
    try:
        return (
            _decode_context(payload["context"]),
            [_decode_schedule(s) for s in payload["schedules"]],
            [_decode_adjustment(a) for a in payload["adjustments"]],
        )
    except (PricingError, KeyError, TypeError, ValueError, ArithmeticError) as exc:
        raise SnapshotMismatch(f"Snapshot inputs cannot be decoded: {exc}") from exc


__all__ = [
    "SCHEMA_VERSION",
    "SnapshotMismatch",
    "build_snapshot",
    "canonical_json",
    "decode_inputs",
    "encode_adjustment",
    "decode_schedule_definition",
    "encode_schedule_definition",
    "payload_sha256",
    "replay",
]

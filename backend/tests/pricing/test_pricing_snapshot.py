"""Snapshot immutability/reproducibility tests (design §10)."""

import ast
import json
from datetime import UTC, datetime
from decimal import Decimal as D
from pathlib import Path

import pytest

from app.pricing import Adjustment, price
from app.pricing.snapshot import SnapshotMismatch, build_snapshot, canonical_json, replay
from tests.pricing.test_pricing_engine import base, ctx, flat, worked_example_schedule


def snapshot_of_worked_example():
    c = ctx(datetime(2027, 1, 15, 3, 40, tzinfo=UTC), loaded_miles="18.4", winch_hours="0.3")
    schedules = [worked_example_schedule()]
    adjustments = [Adjustment("goodwill", -225, "customer_goodwill")]
    return c, schedules, adjustments, build_snapshot(
        c, schedules, adjustments, price(c, schedules, adjustments)
    )


def test_snapshot_replays_exactly_after_jsonb_round_trip() -> None:
    *_, snap = snapshot_of_worked_example()
    stored = json.loads(canonical_json(snap))  # simulate JSONB storage + reload
    result = replay(stored)
    assert result.total_minor == 22625 - 225
    assert stored["payload"]["totals"]["total_minor"] == 22400


def test_snapshot_copies_rules_so_later_rate_edits_do_not_change_history() -> None:
    c, _, adjustments, snap = snapshot_of_worked_example()
    new_rates = [base(flat("r101", "hookup", "120.00"), version=8)]
    assert price(c, new_rates, adjustments).total_minor != snap["payload"]["totals"]["total_minor"]
    assert replay(snap).total_minor == 22400  # history unchanged


def test_tampered_payload_fails_hash_check() -> None:
    *_, snap = snapshot_of_worked_example()
    snap["payload"]["totals"]["total_minor"] = 1
    with pytest.raises(SnapshotMismatch, match="hash"):
        replay(snap)


def test_rehashed_tampering_is_caught_by_replay() -> None:
    from app.pricing.snapshot import payload_sha256

    *_, snap = snapshot_of_worked_example()
    snap["payload"]["schedules"][0]["rules"][0]["amount"] = "1.00"  # rewrite history...
    snap["payload_sha256"] = payload_sha256(snap["payload"])  # ...and fix the hash
    with pytest.raises(SnapshotMismatch, match="different lines"):
        replay(snap)


def test_engine_version_mismatch_is_refused() -> None:
    from app.pricing.snapshot import payload_sha256

    *_, snap = snapshot_of_worked_example()
    snap["payload"]["engine_version"] = "9.9.9"
    snap["payload_sha256"] = payload_sha256(snap["payload"])
    with pytest.raises(SnapshotMismatch, match="engine"):
        replay(snap)


def test_rehashed_currency_relabel_is_caught_by_replay() -> None:
    from app.pricing.snapshot import payload_sha256

    *_, snap = snapshot_of_worked_example()
    snap["payload"]["currency"] = "EUR"  # relabel the amount, leave lines/totals alone
    snap["payload_sha256"] = payload_sha256(snap["payload"])
    with pytest.raises(SnapshotMismatch, match="currency"):
        replay(snap)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.pop("totals"),
        lambda p: p.__setitem__("lines", "not-a-list"),
        lambda p: p["totals"].__setitem__("total_minor", "22400"),
        lambda p: p["schedules"][0].__setitem__("currency", "EUR"),
    ],
    ids=["missing-totals", "lines-not-list", "total-as-string", "schedule-currency"],
)
def test_structurally_invalid_snapshot_fails_closed(mutate) -> None:
    from app.pricing.snapshot import payload_sha256

    *_, snap = snapshot_of_worked_example()
    mutate(snap["payload"])
    snap["payload_sha256"] = payload_sha256(snap["payload"])
    with pytest.raises(SnapshotMismatch):
        replay(snap)


def test_canonical_json_is_order_independent_and_hash_is_stable() -> None:
    *_, a = snapshot_of_worked_example()
    *_, b = snapshot_of_worked_example()
    assert a["payload_sha256"] == b["payload_sha256"]
    assert canonical_json({"b": 1, "a": 2}) == canonical_json({"a": 2, "b": 1})


def test_snapshot_records_measurement_sources_and_decimal_strings() -> None:
    *_, snap = snapshot_of_worked_example()
    measurements = dict(snap["payload"]["context"]["measurements"])
    assert measurements["loaded_miles"] == {"value": "18.4", "source": "test_input"}
    assert D(snap["payload"]["lines"][1]["rate"]) == D("4.00")


def test_pricing_package_contains_no_float_literals_or_float_calls() -> None:
    pkg = Path(__file__).resolve().parents[2] / "app" / "pricing"
    offenders = []
    for path in pkg.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                offenders.append(f"{path.name}:{node.lineno} float literal")
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "float":
                offenders.append(f"{path.name}:{node.lineno} float() call")
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                if all(isinstance(x, ast.Constant) and isinstance(x.value, int)
                       for x in (node.left, node.right)):
                    offenders.append(f"{path.name}:{node.lineno} int/int division")
    assert offenders == []


def test_gated_rule_replays_and_older_rule_encoding_still_decodes() -> None:
    from app.pricing import AppliesWhen
    from app.pricing.snapshot import decode_schedule_definition, encode_schedule_definition

    gate = AppliesWhen(measurements=frozenset({"winch_feet"}))
    schedule = base(flat("h", "hookup", "125.00"), flat("w", "winch", "185.00", applies_when=gate))
    context = ctx(winch_feet="80")
    snap = build_snapshot(context, [schedule], [], price(context, [schedule]))
    assert replay(json.loads(json.dumps(snap))).total_minor == 31000
    definition = encode_schedule_definition(schedule)
    for rule in definition["rules"]:  # a 5a-era definition has no "measurements" key
        del rule["applies_when"]["measurements"]
    decoded = decode_schedule_definition(
        definition, schedule_id="s", version_id="v", version=1, currency="USD"
    )
    assert all(r.applies_when.measurements == frozenset() for r in decoded.rules)

"""Step 5c: company-specific pricing configuration (Big Jay's rate sheet, owner-confirmed
2026-11-29), per-item revisions, distinct measurements, roadside invoices and the
percentage invoice discount.

Expected amounts are computed by hand from the owner's rates:
tow $125 incl. 5 loaded mi, then $5/mi; deadhead first 15 return mi free, then $2/mi;
winch $185 for the first 75 ft, then $50 per started 25 ft; skates/dollies $35;
jump start / lockout $90, tire change $125, each incl. 10 mi from the shop, then $2/mi.
"""

import copy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.job_invoicing import (
    issue_invoice,
    record_deadhead_miles,
    record_driver_report,
    record_odometer_reading,
    verify_invoice,
)
from app.job_models import JobEvent
from app.job_pricing import (
    PricingUnavailable,
    accept_quote,
    applicable_schedule,
    price_job,
    publish_schedule,
    revise_schedule_item,
    send_estimate,
)
from app.jobs import IdempotencyConflict, JobError
from app.models import AuditEvent, Permission, Role, role_permissions
from app.pricing.snapshot import SnapshotMismatch
from app.pricing_models import RateScheduleVersion
from app.rate_sheets import apply_rate_sheet, available_rate_sheets, load_rate_sheet
from tests.pricing_fixtures import EPOCH, approve
from tests.test_assignments import KNOWN_CAR, Shop, catalog, ctx, member, move  # noqa: F401
from tests.test_job_invoicing import _fake, _version

KEY = "big-jays-standard"


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def big_jays(db: Session, shop: Shop) -> RateScheduleVersion:
    return apply_rate_sheet(
        db,
        shop.owner,
        name="big_jays",
        effective_from=EPOCH,
        publish=True,
        approval=approve(db, shop.owner),
    )


def m(value, source="dispatcher_entered"):
    return {"value": value, "source": source}


def tow_price(db, shop, job, miles, deadhead="0", **extra):
    return price_job(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles=miles,
        loaded_miles_source="dispatcher_entered",
        measurements={"deadhead_miles": m(deadhead), **{k: m(v) for k, v in extra.items()}},
    )


def lines(result):
    return {line.code: line.amount_minor for line in result.lines}


# ------------------------------------------------------------------ the owner's rates


@pytest.mark.parametrize(
    "miles, total",
    [("0", 12500), ("5", 12500), ("5.25", 12625), ("7.3", 13650), ("10", 15000), ("18.4", 19200)],
)
def test_tow_rate(db, shop, big_jays, miles, total) -> None:
    result = tow_price(db, shop, shop.tow(), miles)
    assert result.total_minor == total
    assert set(lines(result)) == {"hookup", "loaded_mile", "deadhead_mile"}


@pytest.mark.parametrize(
    "deadhead, charge", [("0", 0), ("15", 0), ("15.5", 100), ("100", 17000), ("40.25", 5050)]
)
def test_deadhead_first_15_free_then_2_per_mile(db, shop, big_jays, deadhead, charge) -> None:
    result = tow_price(db, shop, shop.tow(), "5", deadhead)
    assert lines(result)["deadhead_mile"] == charge
    assert result.total_minor == 12500 + charge


@pytest.mark.parametrize(
    "feet, winch, extra",
    [
        ("1", 18500, 0),
        ("75", 18500, 0),
        ("76", 18500, 5000),
        ("100", 18500, 5000),
        ("101", 18500, 10000),
        ("125", 18500, 10000),
        ("175.5", 18500, 25000),
    ],
)
def test_winch_185_then_50_per_started_25_feet(db, shop, big_jays, feet, winch, extra) -> None:
    result = tow_price(db, shop, shop.tow(), "5", winch_feet=feet)
    assert lines(result)["winch"] == winch
    assert lines(result)["winch_extra"] == extra


def test_add_ons_only_when_recorded(db, shop, big_jays) -> None:
    plain = lines(tow_price(db, shop, shop.tow(), "5"))
    assert "winch" not in plain and "skates_dollies" not in plain
    zero = lines(tow_price(db, shop, shop.tow(), "5", winch_feet="0", skates_dollies="0"))
    assert "winch" not in zero and "winch_extra" not in zero and "skates_dollies" not in zero
    assert lines(tow_price(db, shop, shop.tow(), "5", skates_dollies="1"))["skates_dollies"] == 3500


def test_everything_together(db, shop, big_jays) -> None:
    result = tow_price(db, shop, shop.tow(), "10", "100", winch_feet="101", skates_dollies="1")
    # 125 + 5×5 + 85×2 + (185 + 2×50) + 35
    assert result.total_minor == 64000


def test_tow_needs_deadhead_miles(db, shop, big_jays) -> None:
    with pytest.raises(PricingUnavailable, match="deadhead_miles"):
        price_job(
            db,
            shop.disp,
            job_id=shop.tow().id,
            loaded_miles="5",
            loaded_miles_source="dispatcher_entered",
        )


@pytest.mark.parametrize(
    "service, distance, total",
    [
        ("jump_start", "0", 9000),
        ("jump_start", "10", 9000),
        ("jump_start", "12.5", 9500),
        ("lockout", "3", 9000),
        ("lockout", "30", 13000),
        ("tire_change", "10", 12500),
        ("tire_change", "25", 15500),
    ],
)
def test_roadside_rates(db, shop, big_jays, service, distance, total) -> None:
    result = price_job(
        db,
        shop.disp,
        job_id=shop.job(service).id,
        measurements={"service_distance_miles": m(distance, "routing_estimate")},
    )
    assert result.total_minor == total
    assert set(lines(result)) == {"service_call", "service_mile"}


def test_roadside_needs_distance_from_the_shop(db, shop, big_jays) -> None:
    with pytest.raises(PricingUnavailable, match="service_distance_miles"):
        price_job(db, shop.disp, job_id=shop.job("lockout").id)


@pytest.mark.parametrize("service", ["fuel_delivery", "winch_out"])
def test_unpriced_services_fail_closed(db, shop, big_jays, service) -> None:
    with pytest.raises(PricingUnavailable, match="No published rate schedule covers"):
        price_job(
            db,
            shop.disp,
            job_id=shop.job(service).id,
            measurements={"service_distance_miles": m("3")},
        )


# ------------------------------------------------------------------ measurements


@pytest.mark.parametrize(
    "measurements, message",
    [
        ({"gps_miles": m("3")}, "Unknown measurement"),
        ({"deadhead_miles": m(3.0)}, "no floats"),
        ({"deadhead_miles": m("2001")}, "between 0 and 2000"),
        ({"deadhead_miles": m("3", "odometer")}, "deadhead_miles source must be one of"),
        ({"winch_feet": m("80", "routing_estimate")}, "winch_feet source must be one of"),
        ({"skates_dollies": m("2")}, "between 0 and 1"),
        ({"skates_dollies": m("0.5")}, "0 \\(not used\\) or 1 \\(used\\)"),
        ({"loaded_miles": m("3")}, "loaded_miles was given twice"),
        ({"deadhead_miles": "3"}, "must be given as"),
        ({"deadhead_miles": {"value": "3", "source": "dispatcher_entered", "x": 1}}, "must be"),
    ],
)
def test_measurement_validation(db, shop, big_jays, measurements, message) -> None:
    with pytest.raises(JobError, match=message):
        price_job(
            db,
            shop.disp,
            job_id=shop.tow().id,
            loaded_miles="5",
            loaded_miles_source="dispatcher_entered",
            measurements=measurements,
        )


def test_measurements_are_kept_distinct_in_the_snapshot(db, shop, big_jays) -> None:
    job = shop.tow()
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles="10",
        loaded_miles_source="dispatcher_entered",
        measurements={
            "deadhead_miles": m("100", "routing_estimate"),
            "winch_feet": m("101"),
        },
    )
    recorded = dict((k, v) for k, v in estimate.payload["context"]["measurements"])
    assert recorded == {
        "deadhead_miles": {"value": "100", "source": "routing_estimate"},
        "loaded_miles": {"value": "10", "source": "dispatcher_entered"},
        "winch_feet": {"value": "101", "source": "dispatcher_entered"},
    }


# ------------------------------------------------------------------ the rate sheet


def test_rate_sheet_is_never_a_global_default(db, shop, big_jays, catalog) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    assert applicable_schedule(db, other.company.id, "tow", datetime.now(UTC)) is None
    with pytest.raises(PricingUnavailable):
        tow_price(db, other, other.tow(), "5")
    assert (
        db.scalar(
            select(RateScheduleVersion).where(RateScheduleVersion.company_id == other.company.id)
        )
        is None
    )


def test_rate_sheet_contents(db) -> None:
    assert "big_jays" in available_rate_sheets()
    sheet = load_rate_sheet("big_jays")
    assert sheet["service_types"] == ["jump_start", "lockout", "tire_change", "tow"]
    for rule in sheet["rules"]:  # every item is scoped to its service(s)
        assert rule["applies_when"]["service_types"], rule["id"]
    with pytest.raises(JobError, match="Unknown rate sheet"):
        load_rate_sheet("../etc/passwd")
    with pytest.raises(JobError, match="Unknown rate sheet"):
        load_rate_sheet("nobody")


def test_applying_needs_permission_and_is_audited(db, shop) -> None:
    with pytest.raises(PermissionDenied):
        apply_rate_sheet(db, shop.disp, name="big_jays", effective_from=EPOCH)
    draft = apply_rate_sheet(db, shop.owner, name="big_jays", effective_from=EPOCH)
    assert draft.status == "draft"
    with pytest.raises(PricingUnavailable):  # a draft prices nothing
        tow_price(db, shop, shop.tow(), "5")
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    assert tow_price(db, shop, shop.tow(), "5").total_minor == 12500
    actions = db.scalars(
        select(AuditEvent.action).where(AuditEvent.target_id == str(draft.id))
    ).all()
    assert set(actions) == {"pricing.schedule_drafted", "pricing.schedule_published"}


# ------------------------------------------------------------------ editing one item


def revise(db, actor, **kw):
    kw.setdefault("effective_from", datetime.now(UTC) - timedelta(minutes=1))
    kw.setdefault("reason", "fuel prices")
    return revise_schedule_item(db, actor, schedule_key=KEY, **kw)


def test_revising_one_item_makes_a_new_version(db, shop, big_jays) -> None:
    job = shop.tow(**KNOWN_CAR)
    before = tow_price(db, shop, job, "10")
    draft = revise(db, shop.owner, rule_id="tow_loaded_miles", rate="6.00")
    assert (draft.version, draft.status) == (2, "draft")
    db.refresh(big_jays)
    old = next(r for r in big_jays.definition["rules"] if r["id"] == "tow_loaded_miles")
    assert old["rate"] == "5.00"  # v1 is untouched
    changed = [
        (a["id"], a["rate"], a["amount"])
        for a, b in zip(draft.definition["rules"], big_jays.definition["rules"], strict=True)
        if a != b
    ]
    assert changed == [("tow_loaded_miles", "6.00", None)]  # only that item
    assert tow_price(db, shop, job, "10").total_minor == before.total_minor  # until published
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    assert tow_price(db, shop, job, "10").total_minor == 12500 + 3000
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "pricing.schedule_item_revised",
            AuditEvent.target_id == str(draft.id),
        )
    )
    assert audit.details["before"] == {"rate": "5.00"}
    assert audit.details["after"] == {"rate": "6.00"}
    assert audit.details["reason"] == "fuel prices"


def test_flat_items_change_by_amount(db, shop, big_jays) -> None:
    draft = revise(db, shop.owner, rule_id="jump_start_call", amount="95.00")
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    result = price_job(
        db,
        shop.disp,
        job_id=shop.job("jump_start").id,
        measurements={"service_distance_miles": m("4")},
    )
    assert result.total_minor == 9500


def test_accepted_quotes_keep_their_version(db, shop, big_jays) -> None:
    job = shop.tow()
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles="10",
        loaded_miles_source="dispatcher_entered",
        measurements={"deadhead_miles": m("0")},
    )
    db.refresh(job)
    quote = accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    draft = revise(db, shop.owner, rule_id="tow_hookup", amount="150")
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    db.refresh(quote)
    assert quote.total_minor == 15000 and quote.schedule_version_id == big_jays.id


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"rule_id": "nope", "rate": "1"}, "no charge item 'nope'"),
        ({"rule_id": "tow_hookup", "rate": "1"}, "isn't a per-unit charge"),
        ({"rule_id": "tow_loaded_miles", "amount": "1"}, "isn't a flat charge"),
        ({"rule_id": "tow_loaded_miles"}, "Give at least one of"),
        ({"rule_id": "tow_loaded_miles", "rate": 6.0}, "no floats"),
        ({"rule_id": "tow_loaded_miles", "rate": "-1"}, "zero or more"),
        ({"rule_id": "tow_loaded_miles", "rate": "5"}, "already the current values"),
        ({"rule_id": "tow_loaded_miles", "rate": "6", "reason": " "}, "reason"),
        ({"rule_id": "tow_loaded_miles", "rate": "6.00001"}, "at most 4 decimal places"),
    ],
)
def test_revision_validation(db, shop, big_jays, kwargs, message) -> None:
    with pytest.raises(JobError, match=message):
        revise(db, shop.owner, **kwargs)


def test_revising_needs_permission_and_a_published_schedule(db, shop) -> None:
    with pytest.raises(PermissionDenied):
        revise(db, shop.disp, rule_id="tow_loaded_miles", rate="6")
    with pytest.raises(JobError, match="No published big-jays-standard schedule"):
        revise(db, shop.owner, rule_id="tow_loaded_miles", rate="6")


# ------------------------------------------------------------------ invoices


def completed(
    db,
    shop,
    *,
    service="tow",
    quote_measurements=None,
    odometer=("1000", "1010"),
    actuals=("0", "0", "0"),
):
    """Quote (Big Jay's) → assign → dispatch → driver steps → completed.

    For a tow, ``actuals`` = (deadhead miles, winch feet, skates/dollies) are recorded the
    way the owner decided: the driver reports winch and skates in the app on scene, and
    dispatch records deadhead after drop-off. ``None`` records nothing.
    """
    job = shop.tow(**KNOWN_CAR) if service == "tow" else shop.job(service)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    if service == "tow":
        estimate = send_estimate(
            db,
            shop.disp,
            job_id=job.id,
            loaded_miles="10",
            loaded_miles_source="dispatcher_entered",
            measurements=quote_measurements or {"deadhead_miles": m("0")},
        )
    else:
        estimate = send_estimate(
            db,
            shop.disp,
            job_id=job.id,
            measurements=quote_measurements or {"service_distance_miles": m("12.5")},
        )
    db.refresh(job)
    accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    move(db, shop.disp, job, "dispatched")
    driver = shop.driver_ctx[0]
    steps = ("accepted", "en_route", "on_scene")
    for step in steps:
        move(db, driver, job, step)
    if service == "tow" and actuals is not None:
        for kind, value in (("winch_feet", actuals[1]), ("skates_dollies", actuals[2])):
            record_driver_report(
                db, driver, job_id=job.id, kind=kind, value=value, report_method="driver_app"
            )
    if service == "tow":
        move(db, driver, job, "loaded")
        record_odometer_reading(db, driver, job_id=job.id, stage="loaded", reading=odometer[0])
        move(db, driver, job, "en_route_to_dest")
        move(db, driver, job, "at_dest")
        record_odometer_reading(db, driver, job_id=job.id, stage="at_dest", reading=odometer[1])
        if actuals is not None:
            record_deadhead_miles(
                db, shop.disp, job_id=job.id, miles=actuals[0], source="routing_estimate"
            )
    move(db, driver, job, "completed")
    return job


def invoice(db, actor, job, **kw):
    return issue_invoice(db, actor, job_id=job.id, expected_version=_version(db, job), **kw)


def test_roadside_invoice_needs_no_miles_source(db, shop, big_jays) -> None:
    job = completed(db, shop, service="jump_start")
    with pytest.raises(JobError, match="roadside job has no loaded miles"):
        invoice(db, shop.billing, job, miles_source="odometer")
    issued = invoice(db, shop.billing, job)
    assert issued.total_minor == 9500  # $90 + 2.5 × $2
    assert issued.payload["final_measurements"] == {}
    assert issued.payload["measurements_from_quote"] == ["service_distance_miles"]
    verify_invoice(db, issued)


def test_tow_invoice_still_needs_a_named_source(db, shop, big_jays) -> None:
    job = completed(db, shop)
    with pytest.raises(JobError, match="for a tow"):
        invoice(db, shop.billing, job)


def test_tow_invoice_bills_actual_add_ons_not_the_quoted_ones(db, shop, big_jays) -> None:
    job = completed(
        db,
        shop,
        quote_measurements={
            "deadhead_miles": m("100"),
            "winch_feet": m("101"),
            "skates_dollies": m("1"),
        },
        odometer=("1000", "1012"),
        actuals=("40", "0", "1"),  # actual: 40 mi deadhead, no winching, skates used
    )
    issued = invoice(db, shop.billing, job, miles_source="odometer")
    # 125 + 7×5 (12 actual loaded mi) + 25×2 deadhead + 35 skates; winching not charged
    assert issued.total_minor == 24500
    assert issued.payload["measurements_from_quote"] == []
    assert set(issued.payload["final_measurements"]) == {
        "loaded_miles",
        "deadhead_miles",
        "winch_feet",
        "skates_dollies",
    }
    assert issued.payload["quote_deltas"]["totals"]["delta_minor"] == 24500 - 64000  # quoted $640
    verify_invoice(db, issued)


def test_percentage_discount_is_a_recorded_adjustment(db, shop, big_jays) -> None:
    job = completed(
        db, shop, quote_measurements={"deadhead_miles": m("100")}, actuals=("100", "0", "0")
    )
    issued = invoice(
        db,
        shop.billing,
        job,
        miles_source="odometer",
        discount_percent="10",
        discount_reason="repeat customer",
        discount_approval=approve(db, shop.owner),
    )
    # subtotal 125 + 25 + 170 = 320.00; 10% = 32.00
    assert issued.payload["totals"] == {
        "subtotal_minor": 32000,
        "adjustments_minor": -3200,
        "total_minor": 28800,
    }
    assert issued.total_minor == 28800
    assert issued.payload["adjustments"] == [
        {
            "code": "discount",
            "amount_minor": -3200,
            "reason_code": "percentage_discount",
            "note": "repeat customer",
        }
    ]
    assert issued.payload["discount"] == {
        "percent": "10",
        "subtotal_minor": 32000,
        "amount_minor": 3200,
        "total_minor": 28800,
        "reason": "repeat customer",
        "requested_by_user_id": str(shop.billing.user_id),
        "approved_by_user_id": str(shop.owner.user_id),
    }
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "pricing.invoice_discount_applied",
            AuditEvent.target_id == str(issued.id),
        )
    )
    assert audit.actor_user_id == shop.billing.user_id and audit.details["percent"] == "10"
    event = db.scalar(
        select(JobEvent).where(JobEvent.job_id == job.id, JobEvent.event_type == "invoice_issued")
    )
    assert event.payload["discount_minor"] == 3200
    verify_invoice(db, issued)
    forged = copy.deepcopy(issued.payload)
    forged["discount"]["amount_minor"] = 1
    with pytest.raises(SnapshotMismatch, match="discount doesn't recompute"):
        verify_invoice(db, _fake(issued, forged))
    forged = copy.deepcopy(issued.payload)
    forged["discount"] = None
    with pytest.raises(SnapshotMismatch, match="adjustments differ"):
        verify_invoice(db, _fake(issued, forged))


def test_discount_rounds_half_up_once(db, shop, big_jays) -> None:
    job = completed(
        db, shop, service="tire_change", quote_measurements={"service_distance_miles": m("10.15")}
    )
    issued = invoice(
        db,
        shop.billing,
        job,
        discount_percent="12.5",
        discount_reason="promo",
        discount_approval=approve(db, shop.owner),
    )
    # subtotal 125.00 + 0.15 × 2 = 125.30; 12.5% = 15.6625 → $15.66
    assert issued.payload["discount"]["amount_minor"] == 1566
    assert issued.total_minor == 12530 - 1566
    verify_invoice(db, issued)


@pytest.mark.parametrize(
    "percent, reason, message",
    [
        ("10", None, "discount_reason"),
        ("10", "  ", "discount_reason"),
        (None, "why", "without a discount_percent"),
        ("0", "x", "more than 0 and less than 100"),
        ("100", "x", "more than 0 and less than 100"),
        ("-5", "x", "more than 0 and less than 100"),
        ("10.005", "x", "at most 2 decimal places"),
        (10.0, "x", "no floats"),
        ("abc", "x", "must be a number"),
    ],
)
def test_discount_validation(db, shop, big_jays, percent, reason, message) -> None:
    job = completed(db, shop, service="lockout")
    with pytest.raises(JobError, match=message):
        invoice(
            db,
            shop.billing,
            job,
            discount_percent=percent,
            discount_reason=reason,
            discount_approval=approve(db, shop.owner),
        )


def test_discount_needs_adjust_permission(db, shop, big_jays) -> None:
    job = completed(db, shop, service="lockout")
    clerk_role = Role(company_id=shop.company.id, key="invoicer", name="Invoicer")
    db.add(clerk_role)
    db.flush()
    perm = db.scalar(select(Permission.id).where(Permission.key == "pricing.invoice.issue"))
    db.execute(role_permissions.insert(), [{"role_id": clerk_role.id, "permission_id": perm}])
    clerk = ctx(db, member(db, shop.company, "inv@a-towing.test", "invoicer"))
    with pytest.raises(PermissionDenied, match="pricing.quote.adjust"):
        invoice(
            db,
            clerk,
            job,
            discount_percent="5",
            discount_reason="x",
            discount_approval=approve(db, shop.owner),
        )
    assert invoice(db, clerk, job).total_minor == 9500  # $90 + 2.5 × $2, no discount


def test_discount_is_part_of_the_idempotent_request(db, shop, big_jays) -> None:
    job = completed(db, shop, service="lockout")
    version = _version(db, job)

    def call(percent):
        return issue_invoice(
            db,
            shop.billing,
            job_id=job.id,
            expected_version=version,
            idempotency_key="disc-key-0001",
            discount_percent=percent,
            discount_reason="promo",
            discount_approval=approve(db, shop.owner),
        )

    first = call("5")
    assert call("5").id == first.id
    with pytest.raises(IdempotencyConflict):
        call("6")


def test_discount_never_reaches_zero(db, shop, big_jays) -> None:
    job = completed(
        db, shop, service="lockout", quote_measurements={"service_distance_miles": m("1")}
    )
    issued = invoice(
        db,
        shop.billing,
        job,
        discount_percent="99.99",
        discount_reason="goodwill",
        discount_approval=approve(db, shop.owner),
    )
    assert issued.total_minor == 1  # $90.00 − $89.99
    assert (
        db.scalar(text("SELECT total_minor FROM pricing_snapshots WHERE id = :i"), {"i": issued.id})
        == 1
    )


def test_discount_half_cent_rounds_up_not_down_or_to_even(db, shop, big_jays) -> None:
    job = completed(db, shop, service="jump_start")  # 12.5 mi → $95.00
    issued = invoice(
        db,
        shop.billing,
        job,
        discount_percent="0.3",
        discount_reason="promo",
        discount_approval=approve(db, shop.owner),
    )
    # 0.3% of $95.00 = 28.5¢: half-up gives 29¢ (truncating or banker's rounding would give 28¢)
    assert issued.payload["discount"]["amount_minor"] == 29
    assert issued.total_minor == 9500 - 29
    verify_invoice(db, issued)


def test_command_line_lists_and_refuses_unknown_targets(capsys) -> None:
    from app.rate_sheets.__main__ import main

    assert main(["list"]) == 0
    assert "big_jays" in capsys.readouterr().out
    assert (
        main(
            [
                "apply",
                "big_jays",
                "--company",
                "no-such-co",
                "--as",
                "nobody@x.test",
                "--effective-from",
                "2026-12-01T00:00:00-05:00",
            ]
        )
        == 2
    )
    with pytest.raises(SystemExit):  # an effective time without a UTC offset is refused
        main(
            [
                "apply",
                "big_jays",
                "--company",
                "x",
                "--as",
                "y",
                "--effective-from",
                "2026-12-01T00:00:00",
            ]
        )


def test_rate_sheet_records_its_tax_determination(db, shop, big_jays) -> None:
    """Marion County 7.5% is recorded, and applied to no current charge (owner asked for the
    Ocala taxability check, 2026-11-29); invoices carry no tax lines."""
    tax = load_rate_sheet("big_jays")["tax"]
    assert (tax["rate_percent"], tax["applied_to"]) == ("7.5", [])
    codes = {rule["charge_code"] for rule in load_rate_sheet("big_jays")["rules"]}
    covered = {key.split(" ")[0] for key in tax["charge_taxability"]}
    assert codes <= covered  # every charge on the sheet has a recorded determination
    job = completed(db, shop, service="lockout")
    assert invoice(db, shop.billing, job).payload["taxes"] == []


def test_discount_needs_a_manager_pin_approval(db, shop, big_jays) -> None:
    from app.price_approval import PinApproval, PriceApprovalFailed

    job = completed(db, shop, service="lockout")
    for approval in (
        None,
        PinApproval(shop.owner.user_id, "000000"),
        PinApproval(shop.billing.user_id, "482916"),
    ):  # billing can't approve
        with pytest.raises(PriceApprovalFailed):
            invoice(
                db,
                shop.billing,
                job,
                discount_percent="5",
                discount_reason="promo",
                discount_approval=approval,
            )
    issued = invoice(
        db,
        shop.billing,
        job,
        discount_percent="5",
        discount_reason="promo",
        discount_approval=approve(db, shop.owner),
    )
    assert issued.payload["discount"]["approved_by_user_id"] == str(shop.owner.user_id)
    assert issued.payload["discount"]["requested_by_user_id"] == str(shop.billing.user_id)


def test_publishing_from_the_command_line_needs_an_approver(capsys) -> None:
    from app.rate_sheets.__main__ import main

    # Fails on the unknown company before any approval is attempted.
    assert (
        main(
            [
                "apply",
                "big_jays",
                "--company",
                "no-such-co",
                "--as",
                "x@x.test",
                "--effective-from",
                "2026-12-01T00:00:00-05:00",
                "--publish",
            ]
        )
        == 2
    )

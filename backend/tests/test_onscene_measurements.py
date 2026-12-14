"""Checkpoint 2: on-scene measurements (owner decision 2026-11-29).

The driver reports winch footage and skates/dollies (driver app, or dispatch relaying with
both people recorded); dispatch records deadhead; the invoice requires every one the
quote's rates use (explicit 0 included) and never bills quoted estimates as actuals.
"""

import copy

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.job_invoicing import (
    addon_requirements,
    record_deadhead_miles,
    record_driver_report,
    verify_invoice,
)
from app.job_pricing import PricingUnavailable
from app.jobs import JobConflict, JobError, JobNotFound
from app.pricing.snapshot import SnapshotMismatch
from app.pricing_models import JobMeasurement
from app.rate_sheets import apply_rate_sheet
from tests.pricing_fixtures import EPOCH, approve
from tests.test_assignments import Shop, catalog, move  # noqa: F401 - fixture
from tests.test_company_pricing import completed, invoice, m
from tests.test_job_invoicing import _fake


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def big_jays(db: Session, shop: Shop):
    return apply_rate_sheet(
        db,
        shop.owner,
        name="big_jays",
        effective_from=EPOCH,
        publish=True,
        approval=approve(db, shop.owner),
    )


def report(db, actor, job, kind, value, method="driver_app", **kw):
    return record_driver_report(
        db, actor, job_id=job.id, kind=kind, value=value, report_method=method, **kw
    )


def on_scene(db, shop):
    """A Big Jay's tow at the scene with nothing recorded yet."""
    from app.assignments import assign_job
    from app.job_pricing import accept_quote, send_estimate
    from tests.test_assignments import KNOWN_CAR

    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles="10",
        loaded_miles_source="dispatcher_entered",
        measurements={"deadhead_miles": m("0")},
    )
    db.refresh(job)
    accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    move(db, shop.disp, job, "dispatched")
    for step in ("accepted", "en_route", "on_scene"):
        move(db, shop.driver_ctx[0], job, step)
    return job


# ------------------------------------------------------------------ who reports what


def test_driver_reports_in_the_app(db, shop, big_jays) -> None:
    job = on_scene(db, shop)
    driver = shop.driver_ctx[0]
    row = report(db, driver, job, "winch_feet", "90")
    assert (row.recorded_by_user_id, row.reported_by_user_id, row.report_method) == (
        driver.user_id,
        driver.user_id,
        "driver_app",
    )
    with pytest.raises(JobError, match="reports for themselves"):
        report(db, driver, job, "skates_dollies", "1", reported_by_user_id=shop.disp.user_id)
    with pytest.raises(JobNotFound):  # not their job: not even visible
        report(db, shop.driver_ctx[1], job, "skates_dollies", "1")
    with pytest.raises(PermissionDenied, match="active driver"):
        report(db, shop.disp, job, "skates_dollies", "1")  # dispatch can't pose as the app


def test_dispatch_relays_the_driver_with_both_people_recorded(db, shop, big_jays) -> None:
    job = on_scene(db, shop)
    driver = shop.driver_ctx[0]
    row = report(
        db,
        shop.disp,
        job,
        "skates_dollies",
        "1",
        method="phone",
        reported_by_user_id=driver.user_id,
    )
    assert row.recorded_by_user_id == shop.disp.user_id  # never attributed to the driver
    assert (row.reported_by_user_id, row.report_method) == (driver.user_id, "phone")
    with pytest.raises(JobError, match="must be this job's driver"):
        report(
            db,
            shop.disp,
            job,
            "winch_feet",
            "0",
            method="radio",
            reported_by_user_id=shop.driver_ctx[1].user_id,
        )
    # Left out, the reporter defaults to the job's driver (the only valid value anyway).
    defaulted = report(db, shop.disp, job, "winch_feet", "0", method="radio")
    assert (defaulted.reported_by_user_id, defaulted.recorded_by_user_id) == (
        driver.user_id,
        shop.disp.user_id,
    )
    with pytest.raises(PermissionDenied, match="jobs.dispatch"):
        report(
            db, driver, job, "winch_feet", "0", method="phone", reported_by_user_id=driver.user_id
        )


def test_reports_follow_the_job_stage(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    with pytest.raises(JobNotFound):  # the driver's assignment ended at completion
        report(db, shop.driver_ctx[0], job, "winch_feet", "0")
    row = report(
        db,
        shop.disp,
        job,
        "winch_feet",
        "0",
        method="in_person",
        reported_by_user_id=shop.driver_ctx[0].user_id,
    )  # dispatch, after the fact
    assert row.report_method == "in_person"


@pytest.mark.parametrize(
    "kind, value, method, message",
    [
        ("skates_dollies", "2", "driver_app", "between 0 and 1"),
        ("skates_dollies", "0.5", "driver_app", "0 \\(not used\\) or 1 \\(used\\)"),
        ("winch_feet", "5000.5", "driver_app", "between 0 and 5000"),
        ("winch_feet", 90.0, "driver_app", "no floats"),
        ("deadhead_miles", "3", "driver_app", "kind must be"),
        ("winch_feet", "3", "email", "report_method must be one of"),
    ],
)
def test_report_validation(db, shop, big_jays, kind, value, method, message) -> None:
    job = on_scene(db, shop)
    with pytest.raises(JobError, match=message):
        report(db, shop.driver_ctx[0], job, kind, value, method=method)


def test_one_report_per_kind(db, shop, big_jays) -> None:
    job = on_scene(db, shop)
    first = report(db, shop.driver_ctx[0], job, "winch_feet", "90")
    assert report(db, shop.driver_ctx[0], job, "winch_feet", "90.000").id == first.id  # retry
    with pytest.raises(JobConflict, match="Corrections of this measurement aren't supported"):
        report(db, shop.driver_ctx[0], job, "winch_feet", "95")


# ------------------------------------------------------------------ deadhead


def test_deadhead_waits_for_drop_off(db, shop, big_jays) -> None:
    job = on_scene(db, shop)
    with pytest.raises(JobError, match="after drop-off"):
        record_deadhead_miles(db, shop.disp, job_id=job.id, miles="40", source="dispatcher_entered")


def test_deadhead_is_dispatchs(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    with pytest.raises(PermissionDenied):
        record_deadhead_miles(
            db, shop.driver_ctx[0], job_id=job.id, miles="40", source="dispatcher_entered"
        )
    for miles, source, message in (
        ("40", "odometer", "source must be one of"),
        ("2001", "routing_estimate", "between 0 and 2000"),
        (40.0, "routing_estimate", "no floats"),
    ):
        with pytest.raises(JobError, match=message):
            record_deadhead_miles(db, shop.disp, job_id=job.id, miles=miles, source=source)
    row = record_deadhead_miles(
        db, shop.disp, job_id=job.id, miles="40.5", source="routing_estimate"
    )
    assert (row.kind, row.source, row.recorded_by_user_id) == (
        "deadhead_miles",
        "routing_estimate",
        shop.disp.user_id,
    )


# ------------------------------------------------------------------ the invoice


def test_rates_decide_what_is_required(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    from app.job_pricing import current_quote

    quote = current_quote(db, job)
    assert addon_requirements(quote.payload, "tow") == [
        "deadhead_miles",
        "skates_dollies",
        "winch_feet",
    ]
    assert addon_requirements(quote.payload, "jump_start") == []


def test_invoice_requires_every_actual_add_on(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    with pytest.raises(
        PricingUnavailable, match="deadhead_miles, skates_dollies, winch_feet before invoicing"
    ):
        invoice(db, shop.billing, job, miles_source="odometer")
    report(
        db,
        shop.disp,
        job,
        "winch_feet",
        "0",
        method="phone",
        reported_by_user_id=shop.driver_ctx[0].user_id,
    )
    report(
        db,
        shop.disp,
        job,
        "skates_dollies",
        "0",
        method="phone",
        reported_by_user_id=shop.driver_ctx[0].user_id,
    )
    with pytest.raises(PricingUnavailable, match="deadhead_miles before invoicing"):
        invoice(db, shop.billing, job, miles_source="odometer")
    record_deadhead_miles(db, shop.disp, job_id=job.id, miles="15", source="dispatcher_entered")
    issued = invoice(db, shop.billing, job, miles_source="odometer")
    assert issued.total_minor == 15000  # $125 + 5×$5; 15 deadhead free; no winch or skates
    assert {line["code"] for line in issued.payload["lines"]} == {
        "hookup",
        "loaded_mile",
        "deadhead_mile",
    }
    verify_invoice(db, issued)


def test_invoice_records_who_reported_and_who_entered(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    driver = shop.driver_ctx[0]
    report(
        db, shop.disp, job, "winch_feet", "101", method="radio", reported_by_user_id=driver.user_id
    )
    report(
        db,
        shop.disp,
        job,
        "skates_dollies",
        "1",
        method="radio",
        reported_by_user_id=driver.user_id,
    )
    record_deadhead_miles(db, shop.disp, job_id=job.id, miles="100", source="routing_estimate")
    issued = invoice(db, shop.billing, job, miles_source="odometer")
    assert issued.total_minor == 64000  # 125 + 25 + 170 + 285 + 35
    winch = issued.payload["final_measurements"]["winch_feet"]
    assert winch["value"] == "101" and winch["source"] == "driver_reported"
    assert winch["recorded_by_user_id"] == str(shop.disp.user_id)
    assert winch["reported_by_user_id"] == str(driver.user_id)
    assert winch["report_method"] == "radio"
    deadhead = issued.payload["final_measurements"]["deadhead_miles"]
    assert deadhead["source"] == "routing_estimate"
    verify_invoice(db, issued)

    def forged(change):
        payload = copy.deepcopy(issued.payload)
        change(payload)
        with pytest.raises(SnapshotMismatch):
            verify_invoice(db, _fake(issued, payload))

    forged(
        lambda p: p["final_measurements"]["winch_feet"].update(
            reported_by_user_id=str(shop.disp.user_id)
        )
    )  # attribute it to someone else
    forged(lambda p: p["final_measurements"]["winch_feet"].update(value="75"))
    forged(lambda p: p["final_measurements"].pop("skates_dollies"))


def test_add_ons_freeze_once_invoiced(db, shop, big_jays) -> None:
    job = completed(db, shop)
    invoice(db, shop.billing, job, miles_source="odometer")
    with pytest.raises(JobConflict, match="already invoiced"):
        record_deadhead_miles(db, shop.disp, job_id=job.id, miles="3", source="dispatcher_entered")


def test_other_companies_cannot_record(db, shop, big_jays, catalog) -> None:  # noqa: F811
    job = completed(db, shop, actuals=None)
    other = Shop(db, "b-towing")
    with pytest.raises(JobError, match="not found"):
        record_deadhead_miles(db, other.disp, job_id=job.id, miles="3", source="dispatcher_entered")


# ------------------------------------------------------------------ the database


def test_db_measurement_provenance_checks(db, shop, big_jays) -> None:
    job = completed(db, shop, actuals=None)
    driver = shop.driver_ctx[0].user_id
    cases = (
        ("winch_feet", "10", None, None, None, "ck_measurement_driver_report"),
        ("winch_feet", "10", None, driver, "email", "ck_measurement_report_method"),
        ("skates_dollies", "2", None, driver, "phone", "ck_measurement_addon_values"),
        ("deadhead_miles", "10", None, None, None, "ck_measurement_source"),
        ("deadhead_miles", "10", "odometer", None, None, "ck_measurement_source_values"),
        ("deadhead_miles", "2001", "routing_estimate", None, None, "ck_measurement_addon_values"),
        ("odometer_loaded", "10", "routing_estimate", None, None, "ck_measurement_source"),
    )
    for kind, value, source, reporter, method, constraint in cases:
        with pytest.raises(IntegrityError, match=constraint):
            with db.begin_nested():
                db.execute(
                    text(
                        "INSERT INTO job_measurements (id, company_id, job_id, kind, value, "
                        "source, reported_by_user_id, report_method) VALUES "
                        "(gen_random_uuid(), :c, :j, :k, CAST(:v AS numeric), :s, :r, :m)"
                    ),
                    {
                        "c": shop.company.id,
                        "j": job.id,
                        "k": kind,
                        "v": value,
                        "s": source,
                        "r": reporter,
                        "m": method,
                    },
                )
    row = report(db, shop.disp, job, "winch_feet", "10", method="phone", reported_by_user_id=driver)
    with pytest.raises(IntegrityError, match="ck_measurement_correction_odometer_only"):
        with db.begin_nested():
            db.execute(
                text(
                    "INSERT INTO job_measurements (id, company_id, job_id, kind, value, "
                    "reported_by_user_id, report_method, supersedes_id, correction_reason) "
                    "VALUES (gen_random_uuid(), :c, :j, 'winch_feet', 12, :r, 'phone', :s, "
                    "'fix')"
                ),
                {"c": shop.company.id, "j": job.id, "r": driver, "s": row.id},
            )
    assert db.scalar(select(JobMeasurement.id).where(JobMeasurement.id == row.id))


def test_driver_reports_only_once_on_scene(db, shop, big_jays) -> None:
    from app.assignments import assign_job
    from app.job_pricing import accept_quote, send_estimate
    from tests.test_assignments import KNOWN_CAR

    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles="10",
        loaded_miles_source="dispatcher_entered",
        measurements={"deadhead_miles": m("0")},
    )
    db.refresh(job)
    accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    move(db, shop.disp, job, "dispatched")
    for step in ("accepted", "en_route"):
        move(db, shop.driver_ctx[0], job, step)
    with pytest.raises(JobError, match="reports this on scene"):
        report(db, shop.driver_ctx[0], job, "winch_feet", "50")


def test_a_missing_add_on_record_is_caught_even_when_values_match(db, shop, big_jays) -> None:
    # Deadhead quoted and recorded identically (0 mi, routing estimate): only the
    # "every required add-on has a record" check can notice the record is gone.
    quoted = {"deadhead_miles": m("0", "routing_estimate")}
    job = completed(db, shop, quote_measurements=quoted, actuals=("0", "0", "0"))
    issued = invoice(db, shop.billing, job, miles_source="odometer")
    payload = copy.deepcopy(issued.payload)
    payload["final_measurements"].pop("deadhead_miles")
    with pytest.raises(SnapshotMismatch, match="recorded add-ons don't match"):
        verify_invoice(db, _fake(issued, payload))

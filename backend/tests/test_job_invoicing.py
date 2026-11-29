"""Dispatch step 5b: final measurements and issued invoices (DISPATCH.md §6).

The tow schedule ($125 incl. 5 loaded miles, then $7.00/mi) is the first company's
**test data only** (``tests/pricing_fixtures.py``); nothing seeds it.
"""

import copy
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.job_invoicing import (
    current_invoice,
    issue_invoice,
    record_odometer_reading,
    record_routing_estimate,
    verify_invoice,
)
from app.job_models import JobEvent
from app.job_pricing import (
    PricingUnavailable,
    create_schedule_draft,
    job_pricing_history,
    publish_schedule,
)
from app.jobs import IdempotencyConflict, JobConflict, JobError, job_history
from app.pricing.snapshot import SnapshotMismatch, payload_sha256
from app.pricing_models import JobMeasurement, JobPriceLink, PricingSnapshot
from tests.pricing_fixtures import OWNER_TOW_RULES, approve, publish_owner_tow_schedule, quote_job
from tests.test_assignments import KNOWN_CAR, Shop, catalog, move  # noqa: F401 - fixture

LOADED_AT = "100198.0"


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def tow_schedule(db: Session, shop: Shop):
    return publish_owner_tow_schedule(db, shop.owner)


def _version(db, job) -> int:
    return db.scalar(text("SELECT version FROM jobs WHERE id = :j"), {"j": job.id})


def drive_to(db, shop, job, last):
    """Advance an assigned, quoted tow through the driver's steps up to ``last``."""
    move(db, shop.disp, job, "dispatched")
    driver = shop.driver_ctx[0]
    for step in ("accepted", "en_route", "on_scene", "loaded", "en_route_to_dest", "at_dest"):
        move(db, driver, job, step)
        if step == last:
            return


def quoted_tow(db, shop, *, quoted="7.30"):
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    _, quote = quote_job(db, shop.disp, job, miles=quoted)
    return job, quote


def odometer(db, shop, job, stage, reading, **kw):
    actor = kw.pop("actor", shop.driver_ctx[0])
    return record_odometer_reading(db, actor, job_id=job.id, stage=stage, reading=reading, **kw)


def completed_tow(db, shop, *, quoted="7.30", loaded=LOADED_AT, at_dest="100205.3"):
    """Quote → dispatch → the driver records both odometer readings → completed."""
    job, quote = quoted_tow(db, shop, quoted=quoted)
    drive_to(db, shop, job, "loaded")
    if loaded is not None:
        odometer(db, shop, job, "loaded", loaded)
    move(db, shop.driver_ctx[0], job, "en_route_to_dest")
    move(db, shop.driver_ctx[0], job, "at_dest")
    if at_dest is not None:
        odometer(db, shop, job, "at_dest", at_dest)
    move(db, shop.driver_ctx[0], job, "completed")
    return job, quote


def issue(db, actor, job, source="odometer", **kw):
    return issue_invoice(
        db, actor, job_id=job.id, expected_version=_version(db, job), miles_source=source, **kw
    )


def line(invoice, code):
    return next(
        entry for entry in invoice.payload["quote_deltas"]["lines"] if entry["code"] == code
    )


# ------------------------------------------------------------------ the invoice itself


def test_no_mileage_change_invoice_matches_the_quote(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)  # quoted 7.30; odometer 100198.0 → 100205.3
    version = _version(db, job)
    invoice = issue(db, shop.billing, job)
    assert invoice.document_type == "invoice_issued"
    assert invoice.total_minor == 14110 == quote.total_minor  # $125 + 2.3 × $7.00
    assert invoice.source_snapshot_id == quote.id
    assert invoice.schedule_version_id == quote.schedule_version_id == tow_schedule.id
    deltas = invoice.payload["quote_deltas"]
    assert deltas["totals"] == {
        "quoted_total_minor": 14110,
        "final_total_minor": 14110,
        "delta_minor": 0,
    }
    assert {entry["status"] for entry in deltas["lines"]} == {"unchanged"}
    assert deltas["measurements"]["loaded_miles"]["final"] == {
        "value": "7.3",
        "source": "odometer",
    }
    assert deltas["measurements"]["loaded_miles"]["quoted"]["source"] == "dispatcher_entered"
    assert invoice.payload["taxes"] == []
    assert invoice.payload["ceiling_evaluation"]["status"] == "not_evaluated"
    provenance = invoice.payload["final_measurements"]["loaded_miles"]
    assert provenance["source"] == "odometer"
    assert provenance["odometer"]["loaded"]["value"] == LOADED_AT
    assert provenance["odometer"]["at_dest"]["value"] == "100205.3"
    verify_invoice(db, invoice)
    # Atomic side effects: link, event, version bump; the quote is untouched.
    assert _version(db, job) == version + 1
    link = db.scalar(select(JobPriceLink).where(JobPriceLink.snapshot_id == invoice.id))
    assert link.role == "invoice"
    assert job_history(db, shop.disp, job_id=job.id)[-1].event_type == "invoice_issued"
    assert [s.document_type for s in job_pricing_history(db, shop.owner, job_id=job.id)] == [
        "estimate_sent",
        "quote_accepted",
        "invoice_issued",
    ]
    db.refresh(quote)
    assert quote.total_minor == 14110 and current_invoice(db, job).id == invoice.id


def test_changed_mileage_shows_line_and_total_deltas(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, at_dest="100208.0")  # 10.0 actual vs 7.30 quoted
    invoice = issue(db, shop.billing, job)
    assert invoice.total_minor == 16000  # $125 + 5.0 × $7.00
    mileage = line(invoice, "loaded_mile")
    assert mileage["status"] == "changed"
    assert (mileage["quoted_amount_minor"], mileage["final_amount_minor"]) == (1610, 3500)
    assert mileage["delta_minor"] == 1890
    assert line(invoice, "hookup")["status"] == "unchanged"
    deltas = invoice.payload["quote_deltas"]
    assert deltas["totals"]["delta_minor"] == 1890
    assert deltas["measurements"]["loaded_miles"]["delta"] == "2.70"
    verify_invoice(db, invoice)


def test_fewer_miles_can_lower_the_bill(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, quoted="10.00", at_dest="100201.0")  # 3.0 actual
    invoice = issue(db, shop.billing, job)
    assert invoice.total_minor == 12500
    assert invoice.payload["quote_deltas"]["totals"]["delta_minor"] == -3500
    verify_invoice(db, invoice)


@pytest.mark.parametrize(
    "miles, total", [("5.25", 12675), ("18.4", 21880), ("12.345", 17642), ("0", 12500)]
)
def test_owner_examples_from_a_routing_estimate(db, shop, tow_schedule, miles, total) -> None:
    job, _ = completed_tow(db, shop, loaded=None, at_dest=None)
    record_routing_estimate(db, shop.disp, job_id=job.id, loaded_miles=miles, provider="RouteTool")
    invoice = issue(db, shop.billing, job, "routing_estimate")
    assert invoice.total_minor == total
    provenance = invoice.payload["final_measurements"]["loaded_miles"]
    assert provenance["source"] == "routing_estimate"
    assert provenance["routing_estimate"]["provider"] == "RouteTool"
    verify_invoice(db, invoice)


def test_invoice_uses_the_quotes_schedule_not_the_newest(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)
    raised = copy.deepcopy(OWNER_TOW_RULES)
    raised[0]["amount"] = "150.00"
    v2 = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="standard-tow",
        service_types=["tow"],
        effective_from=datetime.now(UTC) - timedelta(minutes=1),
        rules=raised,
    )
    publish_schedule(db, shop.owner, version_id=v2.id, approval=approve(db, shop.owner))
    invoice = issue(db, shop.billing, job)
    assert invoice.total_minor == 14110  # still $125, not $150
    assert invoice.schedule_version_id == tow_schedule.id != v2.id
    assert invoice.payload["schedules"] == quote.payload["schedules"]
    verify_invoice(db, invoice)


# ------------------------------------------------------------------ sources fail closed


def test_miles_source_must_be_named_and_known(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    for bad in ("dispatcher_entered", "", None, "gps"):
        with pytest.raises(JobError, match="miles_source must be one of"):
            issue(db, shop.billing, job, bad)


def test_missing_odometer_reading_never_falls_back(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, at_dest=None)
    record_routing_estimate(db, shop.disp, job_id=job.id, loaded_miles="7", provider="RouteTool")
    with pytest.raises(PricingUnavailable, match=r"Odometer reading missing \(at_dest\)"):
        issue(db, shop.billing, job, "odometer")
    assert current_invoice(db, job) is None


def test_missing_routing_estimate_never_falls_back(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)  # full odometer readings exist
    with pytest.raises(PricingUnavailable, match="No routing estimate"):
        issue(db, shop.billing, job, "routing_estimate")
    assert current_invoice(db, job) is None


@pytest.mark.parametrize(
    "reading, message",
    [
        (100198.5, "no floats"),
        (True, "no floats"),
        (None, "no floats"),
        ("abc", "must be a number"),
        ("-1", "between 0"),
        ("10000000", "between 0"),
        ("100198.0001", "at most 3 decimal places"),
        ("NaN", "between 0"),
    ],
)
def test_odometer_values_are_exact(db, shop, tow_schedule, reading, message) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    with pytest.raises(JobError, match=message):
        odometer(db, shop, job, "loaded", reading)


def test_trailing_zeros_are_not_rounding(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    row = odometer(db, shop, job, "loaded", "100198.5000")
    assert str(row.value) == "100198.500"


def test_odometer_cannot_run_backwards_or_too_far(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "at_dest")
    odometer(db, shop, job, "loaded", LOADED_AT)
    with pytest.raises(JobError, match="lower than the loaded reading"):
        odometer(db, shop, job, "at_dest", "100100.0")
    with pytest.raises(JobError, match="over 2000"):
        odometer(db, shop, job, "at_dest", "102198.1")


def test_readings_follow_the_job_stage(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "on_scene")
    with pytest.raises(JobError, match="can't be recorded while the job is on_scene"):
        odometer(db, shop, job, "loaded", LOADED_AT)
    move(db, shop.driver_ctx[0], job, "loaded")
    with pytest.raises(JobError, match="can't be recorded while the job is loaded"):
        odometer(db, shop, job, "at_dest", "100205.3")
    with pytest.raises(JobError, match="stage must be"):
        odometer(db, shop, job, "pickup", LOADED_AT)


def test_roadside_jobs_have_no_loaded_miles(db, shop, tow_schedule) -> None:
    lockout = shop.job("lockout")
    with pytest.raises(JobError, match="only for towing services"):
        record_routing_estimate(
            db, shop.disp, job_id=lockout.id, loaded_miles="3", provider="RouteTool"
        )


def test_routing_estimate_validation(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    for kwargs, message in (
        ({"loaded_miles": "7", "provider": "  "}, "provider"),
        ({"loaded_miles": "2000.5", "provider": "RouteTool"}, "between 0"),
        ({"loaded_miles": 7.0, "provider": "RouteTool"}, "no floats"),
    ):
        with pytest.raises(JobError, match=message):
            record_routing_estimate(db, shop.disp, job_id=job.id, **kwargs)


# ------------------------------------------------------------------ who records what


def test_only_the_active_driver_or_staff_with_a_reason(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    with pytest.raises(PermissionDenied, match="active driver"):
        odometer(db, shop, job, "loaded", LOADED_AT, actor=shop.driver_ctx[1])  # not theirs
    with pytest.raises(JobError, match="A reason is required"):
        odometer(db, shop, job, "loaded", LOADED_AT, actor=shop.disp)
    row = odometer(
        db, shop, job, "loaded", LOADED_AT, actor=shop.disp, reason="driver radioed it in"
    )
    assert row.on_behalf_reason == "driver radioed it in"
    assert row.recorded_by_user_id == shop.disp.user_id
    with pytest.raises(PermissionDenied):
        odometer(db, shop, job, "loaded", LOADED_AT, actor=shop.billing)


def test_driver_reading_has_no_on_behalf_reason(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    row = odometer(db, shop, job, "loaded", LOADED_AT, reported_at=datetime.now(UTC))
    assert row.on_behalf_reason is None and row.reported_at is not None
    assert job_history(db, shop.disp, job_id=job.id)[-1].event_type == "measurement_recorded"


def test_late_reading_after_completion_is_staff_only_with_reason(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, at_dest=None)
    with pytest.raises(PermissionDenied):  # the driver's assignment ended at completion
        odometer(db, shop, job, "at_dest", "100205.3")
    with pytest.raises(JobError, match="A reason is required"):
        odometer(db, shop, job, "at_dest", "100205.3", actor=shop.disp)
    odometer(db, shop, job, "at_dest", "100205.3", actor=shop.disp, reason="paper log")
    assert issue(db, shop.billing, job).total_minor == 14110


def test_routing_estimates_are_staff_only(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    with pytest.raises(PermissionDenied):
        record_routing_estimate(
            db, shop.driver_ctx[0], job_id=job.id, loaded_miles="7", provider="RouteTool"
        )
    row = record_routing_estimate(
        db, shop.billing, job_id=job.id, loaded_miles="7", provider="RouteTool"
    )
    assert row.kind == "routing_estimate" and row.provider == "RouteTool"


def test_one_reading_per_stage_retries_are_idempotent(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    first = odometer(db, shop, job, "loaded", LOADED_AT)
    assert odometer(db, shop, job, "loaded", "100198.000").id == first.id  # same value
    with pytest.raises(JobConflict, match="never overwritten"):
        odometer(db, shop, job, "loaded", "100199.0")
    assert (
        db.scalar(
            select(text("count(*)"))
            .select_from(JobMeasurement)
            .where(JobMeasurement.job_id == job.id)
        )
        == 1
    )


def test_measurements_freeze_once_invoiced(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    issue(db, shop.billing, job)
    with pytest.raises(JobConflict, match="already invoiced"):
        record_routing_estimate(
            db, shop.disp, job_id=job.id, loaded_miles="7", provider="RouteTool"
        )


# ------------------------------------------------------------------ issuing guards


def test_only_completed_jobs_are_invoiced(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "at_dest")
    with pytest.raises(JobError, match="Only completed jobs"):
        issue(db, shop.billing, job)


def test_stale_quote_cannot_be_invoiced(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    shop.company.timezone = "America/Chicago"
    db.flush()
    with pytest.raises(PricingUnavailable, match="no longer matches the job"):
        issue(db, shop.billing, job)


def test_missing_quote_cannot_be_invoiced(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    db.execute(delete(JobPriceLink).where(JobPriceLink.job_id == job.id))
    with pytest.raises(PricingUnavailable, match="no accepted quote"):
        issue(db, shop.billing, job)


def test_quote_that_does_not_replay_cannot_be_invoiced(db, shop, tow_schedule, monkeypatch) -> None:
    job, _ = completed_tow(db, shop)

    def broken(snapshot):
        raise SnapshotMismatch("tampered")

    monkeypatch.setattr("app.job_invoicing.verify_snapshot", broken)
    with pytest.raises(PricingUnavailable, match="doesn't replay exactly"):
        issue(db, shop.billing, job)


def test_stale_version_and_duplicate_issuance(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    with pytest.raises(JobConflict, match="changed since you loaded it"):
        issue_invoice(
            db,
            shop.billing,
            job_id=job.id,
            expected_version=_version(db, job) - 1,
            miles_source="odometer",
        )
    first = issue(db, shop.billing, job)
    with pytest.raises(JobConflict, match="already invoiced"):
        issue(db, shop.billing, job)
    count = db.scalar(
        select(text("count(*)"))
        .select_from(PricingSnapshot)
        .where(PricingSnapshot.job_id == job.id, PricingSnapshot.document_type == "invoice_issued")
    )
    assert count == 1 and current_invoice(db, job).id == first.id


def test_idempotent_retry_returns_the_original_invoice(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    version = _version(db, job)

    def call(source="odometer"):
        return issue_invoice(
            db,
            shop.billing,
            job_id=job.id,
            expected_version=version,
            miles_source=source,
            idempotency_key="inv-retry-0001",
        )

    first = call()
    assert call().id == first.id  # same key, same request: original result, nothing new
    events = db.scalars(
        select(JobEvent).where(JobEvent.job_id == job.id, JobEvent.event_type == "invoice_issued")
    ).all()
    assert len(events) == 1
    with pytest.raises(IdempotencyConflict):
        call("routing_estimate")  # same key, different request


def test_invoice_permissions(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    for actor in (shop.disp, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            issue(db, actor, job)
    assert issue(db, shop.owner, job).total_minor == 14110


def test_tenant_isolation(db, shop, tow_schedule, catalog) -> None:  # noqa: F811
    job, _ = completed_tow(db, shop)
    other = Shop(db, "b-towing")
    with pytest.raises(JobError, match="not found"):
        issue(db, other.billing, job)
    with pytest.raises(JobError, match="not found"):
        record_routing_estimate(
            db, other.disp, job_id=job.id, loaded_miles="7", provider="RouteTool"
        )
    with pytest.raises(JobError, match="not found"):
        odometer(db, shop, job, "at_dest", "1", actor=other.disp, reason="x")


# ------------------------------------------------------------------ integrity


def _fake(invoice, payload):
    return SimpleNamespace(
        document_type=invoice.document_type,
        company_id=invoice.company_id,
        job_id=invoice.job_id,
        source_snapshot_id=invoice.source_snapshot_id,
        payload=payload,
        payload_sha256=payload_sha256(payload),
    )


def test_verify_invoice_detects_tampering(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, at_dest="100208.0")
    invoice = issue(db, shop.billing, job)
    verify_invoice(db, invoice)

    def tampered(change, message):
        payload = copy.deepcopy(invoice.payload)
        change(payload)
        with pytest.raises(SnapshotMismatch, match=message):
            verify_invoice(db, _fake(invoice, payload))

    tampered(lambda p: p["quote_deltas"]["totals"].update(delta_minor=0), "deltas don't recompute")
    tampered(
        lambda p: p["final_measurements"]["loaded_miles"].update(value="7.3"),
        "don't match its provenance",
    )
    tampered(
        lambda p: p["final_measurements"]["loaded_miles"]["odometer"]["loaded"].update(
            value="100199.0"
        ),
        "doesn't match the recorded row",
    )
    tampered(lambda p: p["pricing_basis"].update(tow_authority="police"), "pricing_basis differ")
    tampered(lambda p: p["source_quote"].update(payload_sha256="0" * 64), "source-quote")
    tampered(lambda p: p["context"].update(company_timezone="UTC"), "(?i)replay|context differs")
    tampered(lambda p: p["totals"].update(total_minor=1), "(?i)replay")
    # A stored hash that doesn't match its payload.
    with pytest.raises(SnapshotMismatch, match="hash"):
        verify_invoice(
            db,
            SimpleNamespace(
                **{**_fake(invoice, invoice.payload).__dict__, "payload_sha256": "0" * 64}
            ),
        )


def test_invoice_rows_are_append_only(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    invoice = issue(db, shop.billing, job)
    reading = db.scalar(select(JobMeasurement).where(JobMeasurement.job_id == job.id))
    for sql, ident in (
        ("UPDATE pricing_snapshots SET total_minor = 1 WHERE id = :i", invoice.id),
        ("DELETE FROM pricing_snapshots WHERE id = :i", invoice.id),
        ("UPDATE job_measurements SET value = 1 WHERE id = :i", reading.id),
        ("DELETE FROM job_measurements WHERE id = :i", reading.id),
    ):
        with pytest.raises(DBAPIError, match="append-only|permission denied"):
            with db.begin_nested():
                db.execute(text(sql), {"i": ident})


@pytest.mark.skipif(not os.getenv("STM_EXPECT_APP_ROLE"), reason="runtime-role CI only")
def test_runtime_role_cannot_modify_measurements(db: Session) -> None:
    for privilege, allowed in (
        ("SELECT", True),
        ("INSERT", True),
        ("UPDATE", False),
        ("DELETE", False),
        ("TRUNCATE", False),
    ):
        assert (
            db.scalar(
                text("SELECT has_table_privilege(current_user, 'job_measurements', :p)"),
                {"p": privilege},
            )
            is allowed
        ), privilege


@pytest.mark.skipif(not os.getenv("STM_DB_ADMIN_URL"), reason="STM_DB_ADMIN_URL required")
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE job_measurements SET value = 1",
        "DELETE FROM job_measurements",
        "TRUNCATE job_measurements",
    ],
)
def test_measurement_trigger_blocks_admins_too(sql: str) -> None:
    """Trigger layer, independent of privileges. Own rows, always rolled back."""
    engine = create_engine(os.environ["STM_DB_ADMIN_URL"])
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(
                text("""
                WITH c AS (INSERT INTO companies (id, name, slug)
                           VALUES (gen_random_uuid(), 'Trig', 'trig-' || gen_random_uuid())
                           RETURNING id),
                     j AS (INSERT INTO jobs (id, company_id, number, source, service_type,
                                             tow_authority, pickup_address)
                           SELECT gen_random_uuid(), id, 1, 'phone', 'tow', 'consent', 'x'
                             FROM c RETURNING id, company_id)
                INSERT INTO job_measurements (id, company_id, job_id, kind, value)
                SELECT gen_random_uuid(), company_id, id, 'odometer_loaded', 10 FROM j
            """)
            )
            with pytest.raises(DBAPIError, match="job_measurements is append-only"):
                conn.execute(text(sql))
    finally:
        engine.dispose()


# ------------------------------------------------------------------ lineage in the database

_INVOICE_SQL = (
    "INSERT INTO pricing_snapshots (id, company_id, job_id, schedule_version_id, "
    "source_snapshot_id, document_type, schema_version, engine_version, payload, "
    "payload_sha256, total_minor, currency) VALUES (gen_random_uuid(), :c, :j, :sv, :src, "
    "'invoice_issued', 1, '0.1.0', '{}', repeat('a', 64), 100, 'USD')"
)


def _insert_invoice(db, shop, job, schedule_id, source_id):
    with db.begin_nested():
        db.execute(
            text(_INVOICE_SQL),
            {"c": shop.company.id, "j": job.id, "sv": schedule_id, "src": source_id},
        )


def test_db_rejects_an_invoice_without_a_source(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    with pytest.raises(IntegrityError, match="ck_snapshot_quote_has_source"):
        _insert_invoice(db, shop, job, tow_schedule.id, None)


def test_db_rejects_an_invoice_from_an_estimate(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)
    with pytest.raises(DBAPIError, match="must come from an accepted quote"):
        _insert_invoice(db, shop, job, tow_schedule.id, quote.source_snapshot_id)


def test_db_rejects_an_invoice_on_another_schedule(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)
    other = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="other-tow",
        service_types=["tow"],
        effective_from=datetime.now(UTC),
        rules=OWNER_TOW_RULES,
    )
    with pytest.raises(DBAPIError, match="quote's schedule version"):
        _insert_invoice(db, shop, job, other.id, quote.id)


def test_db_rejects_an_invoice_from_another_jobs_quote(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    _, other_quote = quoted_tow(db, shop)
    with pytest.raises(IntegrityError, match="fk_snapshot_source_same_job"):
        _insert_invoice(db, shop, job, tow_schedule.id, other_quote.id)


def test_db_allows_only_one_invoice_per_job(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)
    issue(db, shop.billing, job)
    with pytest.raises(IntegrityError, match="uq_snapshot_one_invoice_per_job"):
        _insert_invoice(db, shop, job, tow_schedule.id, quote.id)


def test_db_rejects_an_invoice_link_to_a_quote(db, shop, tow_schedule) -> None:
    job, quote = completed_tow(db, shop)
    db.execute(delete(JobPriceLink).where(JobPriceLink.snapshot_id == quote.id))
    with pytest.raises(DBAPIError, match="role invoice does not match snapshot type"):
        with db.begin_nested():
            db.add(
                JobPriceLink(
                    company_id=shop.company.id, job_id=job.id, snapshot_id=quote.id, role="invoice"
                )
            )
            db.flush()


def test_db_measurement_checks(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    cases = (
        ("odometer_loaded", "1.0001", None, "ck_measurement_value"),
        ("odometer_loaded", "-1", None, "ck_measurement_value"),
        ("routing_estimate", "7", None, "ck_measurement_provider"),
        ("odometer_loaded", "7", "RouteTool", "ck_measurement_provider"),
        ("routing_estimate", "2001", "RouteTool", "ck_measurement_routing_miles"),
        ("gps", "7", None, "ck_measurement_kind"),
    )
    for kind, value, provider, constraint in cases:
        with pytest.raises(IntegrityError, match=constraint):
            with db.begin_nested():
                db.execute(
                    text(
                        "INSERT INTO job_measurements (id, company_id, job_id, kind, value, "
                        "provider) VALUES (gen_random_uuid(), :c, :j, :k, CAST(:v AS numeric), :p)"
                    ),
                    {"c": shop.company.id, "j": job.id, "k": kind, "v": value, "p": provider},
                )

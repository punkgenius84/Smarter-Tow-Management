"""Dispatch step 5a: rate schedules, estimates, accepted quotes (against migrated PostgreSQL).

The first company's standard tow schedule is used as **test data only**. No roadside
rates exist anywhere; roadside jobs must fail closed (owner direction, 2026-11-29).
"""

import copy
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.job_pricing import (
    PricingUnavailable,
    accept_quote,
    applicable_schedule,
    create_schedule_draft,
    current_quote,
    has_priced_estimate,
    job_pricing_history,
    price_job,
    publish_schedule,
    quote_is_current,
    send_estimate,
    verify_snapshot,
)
from app.jobs import (
    JobConflict,
    JobError,
    StatusChangeRejected,
    change_job_status,
    get_job,
    job_history,
    update_job_details,
)
from app.pricing.snapshot import SnapshotMismatch
from app.pricing_models import JobPriceLink, PricingSnapshot
from tests.pricing_fixtures import (
    EPOCH,
    OWNER_TOW_RULES,
    approve,
    day_night_tow_rules,
    publish_owner_tow_schedule,
    quote_job,
)
from tests.test_assignments import KNOWN_CAR, Shop, catalog  # noqa: F401 - fixture


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def tow_schedule(db: Session, shop: Shop):
    return publish_owner_tow_schedule(db, shop.owner)


def miles(db, shop, job, value):
    return price_job(
        db, shop.disp, job_id=job.id, loaded_miles=value, loaded_miles_source="dispatcher_entered"
    )


# ------------------------------------------------------------------ the owner's tow schedule


@pytest.mark.parametrize(
    "loaded, total",
    [
        ("0", 12500),
        ("5.00", 12500),
        ("5.25", 12675),
        ("7.30", 14110),
        ("10.00", 16000),
        ("18.4", 21880),
    ],
)
def test_owner_tow_schedule_examples(db: Session, shop: Shop, tow_schedule, loaded, total) -> None:
    """D8: $125 incl. 5 mi + $7.00 per mile beyond, exact decimals, half-up cents per line."""
    result = miles(db, shop, shop.tow(), loaded)
    assert result.total_minor == total
    assert [line.code for line in result.lines] == ["hookup", "loaded_mile"]


def test_decimal_miles_only_no_floats(db: Session, shop: Shop, tow_schedule) -> None:
    with pytest.raises(JobError, match="no floats"):
        miles(db, shop, shop.tow(), 7.3)
    with pytest.raises(JobError, match="source"):
        price_job(
            db, shop.disp, job_id=shop.tow().id, loaded_miles="7.3", loaded_miles_source="guess"
        )


# ------------------------------------------------------------------ fail closed


def test_roadside_jobs_have_no_price_and_never_borrow_the_tow_schedule(db, shop, tow_schedule):
    for service in ("jump_start", "lockout", "tire_change", "fuel_delivery", "winch_out"):
        job = shop.job(service)
        with pytest.raises(
            PricingUnavailable, match=f"No published rate schedule covers {service}"
        ):
            price_job(db, shop.disp, job_id=job.id)
        with pytest.raises(PricingUnavailable):
            send_estimate(db, shop.disp, job_id=job.id)
    assert (
        db.scalar(select(PricingSnapshot.id).where(PricingSnapshot.company_id == shop.company.id))
        is None
    )


def test_no_published_schedule_means_no_price(db: Session, shop: Shop) -> None:
    create_schedule_draft(
        db,
        shop.owner,
        schedule_key="draft-only",
        service_types=["tow"],
        effective_from=EPOCH,
        rules=OWNER_TOW_RULES,
    )
    with pytest.raises(PricingUnavailable, match="No published rate schedule"):
        miles(db, shop, shop.tow(), "7")


def test_missing_miles_is_an_error_not_zero(db: Session, shop: Shop, tow_schedule) -> None:
    with pytest.raises(PricingUnavailable, match="never defaulted to zero"):
        price_job(db, shop.disp, job_id=shop.tow().id)


def test_zero_total_is_never_a_quote(db: Session, shop: Shop) -> None:
    free = copy.deepcopy(OWNER_TOW_RULES[:1])
    free[0]["amount"] = "0.00"
    draft = create_schedule_draft(
        db, shop.owner, schedule_key="free", service_types=["tow"], effective_from=EPOCH, rules=free
    )
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    with pytest.raises(PricingUnavailable, match=r"\$0 quote is never issued"):
        miles(db, shop, shop.tow(), "7")


def test_rules_that_match_nothing_are_not_a_price(db: Session, shop: Shop) -> None:
    heavy_only = copy.deepcopy(OWNER_TOW_RULES)
    for rule in heavy_only:
        rule["applies_when"]["vehicle_classes"] = ["heavy"]
    draft = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="heavy",
        service_types=["tow"],
        effective_from=EPOCH,
        rules=heavy_only,
    )
    publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))
    with pytest.raises(PricingUnavailable, match="no charge"):
        miles(db, shop, shop.tow(**KNOWN_CAR), "7")


# ------------------------------------------------------------------ schedules


def test_published_schedules_are_immutable(db: Session, shop: Shop, tow_schedule) -> None:
    with pytest.raises(JobConflict, match="already published"):
        publish_schedule(
            db, shop.owner, version_id=tow_schedule.id, approval=approve(db, shop.owner)
        )
    for sql in (
        "UPDATE rate_schedule_versions SET definition = '{}' WHERE id = :v",
        "DELETE FROM rate_schedule_versions WHERE id = :v",
    ):
        with pytest.raises(DBAPIError, match="immutable|permission denied"):
            with db.begin_nested():
                db.execute(text(sql), {"v": tow_schedule.id})


def test_drafts_can_only_be_published_not_edited(db: Session, shop: Shop) -> None:
    draft = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="standard-tow",
        service_types=["tow"],
        effective_from=EPOCH,
        rules=OWNER_TOW_RULES,
    )
    with pytest.raises(DBAPIError, match="only be published"):
        with db.begin_nested():
            db.execute(
                text("UPDATE rate_schedule_versions SET definition = '{}' WHERE id = :v"),
                {"v": draft.id},
            )


def test_new_versions_and_effective_dates(db: Session, shop: Shop, tow_schedule) -> None:
    raise_rate = copy.deepcopy(OWNER_TOW_RULES)
    raise_rate[0]["amount"] = "150.00"
    later = EPOCH + timedelta(days=400)
    v2 = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="standard-tow",
        service_types=["tow"],
        effective_from=later,
        rules=raise_rate,
    )
    assert v2.version == 2
    publish_schedule(db, shop.owner, version_id=v2.id, approval=approve(db, shop.owner))
    company = shop.company.id
    assert applicable_schedule(db, company, "tow", later - timedelta(seconds=1)).version == 1
    assert applicable_schedule(db, company, "tow", later).version == 2
    job = shop.tow()
    assert (
        price_job(
            db,
            shop.disp,
            job_id=job.id,
            loaded_miles="5",
            loaded_miles_source="dispatcher_entered",
            priced_at=later,
        ).total_minor
        == 15000
    )


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"service_types": []}, "must name the service types"),
        ({"service_types": ["airlift"]}, "Unknown service type"),
        ({"rules": []}, "at least one rule"),
        ({"rules": [{"id": "x"}]}, "invalid"),
        ({"effective_from": datetime(2026, 1, 1)}, "timezone-aware"),
    ],
)
def test_schedule_validation(db: Session, shop: Shop, kwargs, message) -> None:
    params = dict(
        schedule_key="k", service_types=["tow"], effective_from=EPOCH, rules=OWNER_TOW_RULES
    )
    params.update(kwargs)
    with pytest.raises(JobError, match=message):
        create_schedule_draft(db, shop.owner, **params)


def test_schedule_permissions(db: Session, shop: Shop) -> None:
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            create_schedule_draft(
                db,
                actor,
                schedule_key="k",
                service_types=["tow"],
                effective_from=EPOCH,
                rules=OWNER_TOW_RULES,
            )


# ------------------------------------------------------------------ estimates and snapshots


def test_estimate_snapshot_is_self_contained_and_replays(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    estimate = send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7.30", loaded_miles_source="routing_estimate"
    )
    assert (estimate.document_type, estimate.total_minor) == ("estimate_sent", 14110)
    p = estimate.payload
    assert p["ceiling_evaluation"]["status"] == "not_evaluated"
    assert p["taxes"] == []
    assert p["context"]["measurements"] == [
        ["loaded_miles", {"value": "7.30", "source": "routing_estimate"}]
    ]
    assert p["schedules"][0]["rules"][0]["amount"] == "125.00"  # rules copied in full
    assert verify_snapshot(estimate).total_minor == 14110
    assert job_history(db, shop.disp, job_id=job.id)[-1].event_type == "estimate_sent"


def test_tampered_snapshot_fails_verification(db, shop: Shop, tow_schedule) -> None:
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=shop.tow().id,
        loaded_miles="7.30",
        loaded_miles_source="dispatcher_entered",
    )
    forged = copy.deepcopy(estimate.payload)
    forged["totals"]["total_minor"] = 1
    db.expunge(estimate)
    estimate.payload = forged
    with pytest.raises(SnapshotMismatch):
        verify_snapshot(estimate)


def test_snapshots_are_append_only(db: Session, shop: Shop, tow_schedule) -> None:
    estimate = send_estimate(
        db,
        shop.disp,
        job_id=shop.tow().id,
        loaded_miles="7",
        loaded_miles_source="dispatcher_entered",
    )
    for sql in (
        "UPDATE pricing_snapshots SET total_minor = 1 WHERE id = :s",
        "DELETE FROM pricing_snapshots WHERE id = :s",
    ):
        with pytest.raises(DBAPIError, match="append-only|permission denied"):
            with db.begin_nested():
                db.execute(text(sql), {"s": estimate.id})


@pytest.mark.skipif(not os.getenv("STM_EXPECT_APP_ROLE"), reason="runtime-role CI only")
def test_runtime_role_cannot_modify_snapshots(db: Session) -> None:
    for privilege, allowed in (
        ("SELECT", True),
        ("INSERT", True),
        ("UPDATE", False),
        ("DELETE", False),
        ("TRUNCATE", False),
    ):
        assert (
            db.scalar(
                text("SELECT has_table_privilege(current_user, 'pricing_snapshots', :p)"),
                {"p": privilege},
            )
            is allowed
        ), privilege


@pytest.mark.skipif(not os.getenv("STM_DB_ADMIN_URL"), reason="STM_DB_ADMIN_URL required")
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE pricing_snapshots SET total_minor = 1",
        "DELETE FROM pricing_snapshots",
        "TRUNCATE pricing_snapshots CASCADE",
    ],
)
def test_snapshot_trigger_blocks_admins_too(sql: str) -> None:
    """Trigger layer, independent of privileges. Own rows, always rolled back."""
    engine = create_engine(os.environ["STM_DB_ADMIN_URL"])
    try:
        with engine.connect() as conn, conn.begin():
            ids = conn.execute(
                text("""
                WITH c AS (INSERT INTO companies (id, name, slug)
                           VALUES (gen_random_uuid(), 'Trig', 'trig-' || gen_random_uuid())
                           RETURNING id),
                     j AS (INSERT INTO jobs (id, company_id, number, source, service_type,
                                             pickup_address)
                           SELECT gen_random_uuid(), id, 1, 'phone', 'lockout', 'x' FROM c
                           RETURNING id, company_id),
                     s AS (INSERT INTO rate_schedule_versions
                              (id, company_id, schedule_key, version, service_types,
                               effective_from, status, definition, content_sha256,
                               published_at)
                           SELECT gen_random_uuid(), company_id, 'k', 1, '["tow"]',
                                  now(), 'published', '{}', repeat('a', 64), now() FROM j
                           RETURNING id, company_id)
                INSERT INTO pricing_snapshots (id, company_id, job_id, schedule_version_id,
                    document_type, schema_version, engine_version, payload, payload_sha256,
                    total_minor, currency)
                SELECT gen_random_uuid(), s.company_id, j.id, s.id, 'estimate_sent', 1,
                       '0.1.0', '{}', repeat('b', 64), 100, 'USD' FROM s, j
                RETURNING id
            """)
            ).scalar_one()
            assert ids
            with pytest.raises(DBAPIError, match="pricing_snapshots is append-only"):
                conn.execute(text(sql))
    finally:
        engine.dispose()


# ------------------------------------------------------------------ accepted quotes


def test_accepting_a_quote_moves_a_new_job_to_quoted(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    assert not has_priced_estimate(db, job)
    estimate, quote = quote_job(db, shop.disp, job)
    assert (quote.document_type, quote.source_snapshot_id, quote.total_minor) == (
        "quote_accepted",
        estimate.id,
        14110,
    )
    assert quote.payload_sha256 == estimate.payload_sha256
    assert get_job(db, shop.disp, job_id=job.id).status == "quoted"
    assert has_priced_estimate(db, job)
    types = [e.event_type for e in job_history(db, shop.disp, job_id=job.id)]
    assert types[-3:] == ["estimate_sent", "quote_accepted", "status_changed"]


def test_requote_supersedes_without_deleting(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow()
    _, first = quote_job(db, shop.disp, job, miles="7.30")
    _, second = quote_job(db, shop.disp, job, miles="10.00")
    assert current_quote(db, job).id == second.id
    links = db.scalars(
        select(JobPriceLink).where(
            JobPriceLink.job_id == job.id, JobPriceLink.role == "accepted_quote"
        )
    ).all()
    assert len(links) == 2 and sum(link.superseded_at is None for link in links) == 1
    assert {s.id for s in job_pricing_history(db, shop.disp, job_id=job.id)} >= {
        first.id,
        second.id,
    }


def test_quote_must_match_the_job(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    estimate = send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
    )
    db.refresh(job)
    update_job_details(
        db,
        shop.disp,
        job_id=job.id,
        expected_version=job.version,
        changes={"tow_authority": "law_enforcement"},
    )
    db.refresh(job)
    with pytest.raises(PricingUnavailable, match="no longer prices the job"):
        accept_quote(
            db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
        )


def test_stale_quote_blocks_dispatch(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    quote_job(db, shop.disp, job)
    update_job_details(
        db,
        shop.disp,
        job_id=job.id,
        expected_version=job.version,
        changes={"tow_authority": "private_property_nonconsent"},
    )
    db.refresh(job)
    assert not has_priced_estimate(db, job)
    with pytest.raises(StatusChangeRejected) as exc:
        change_job_status(
            db, shop.disp, job_id=job.id, expected_version=job.version, to_status="dispatched"
        )
    assert exc.value.code == "quote_required"


def test_quote_end_to_end_dispatch(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    quote_job(db, shop.disp, job)
    done = change_job_status(
        db, shop.disp, job_id=job.id, expected_version=job.version, to_status="dispatched"
    )
    assert done.status == "dispatched"
    with pytest.raises(JobError, match="Only new or quoted"):
        send_estimate(
            db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
        )


def test_accept_quote_guards(db, shop: Shop, tow_schedule) -> None:
    job, other = shop.tow(), shop.tow()
    estimate = send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
    )
    db.refresh(job)
    with pytest.raises(JobConflict):
        accept_quote(
            db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version - 1
        )
    db.refresh(other)
    with pytest.raises(JobError, match="Estimate not found"):
        accept_quote(
            db, shop.disp, job_id=other.id, estimate_id=estimate.id, expected_version=other.version
        )
    quoted_job = shop.tow()
    _, quote = quote_job(db, shop.disp, quoted_job)
    with pytest.raises(JobError, match="Estimate not found"):  # a quote isn't an estimate
        accept_quote(
            db,
            shop.disp,
            job_id=quoted_job.id,
            estimate_id=quote.id,
            expected_version=quoted_job.version,
        )


def test_quote_permissions_and_tenancy(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow()
    for actor in (shop.driver_ctx[0], shop.billing):
        with pytest.raises(PermissionDenied):
            send_estimate(
                db, actor, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
            )
    other = Shop(db, "b-towing")
    publish_owner_tow_schedule(db, other.owner)
    with pytest.raises(JobError, match="not found"):
        send_estimate(
            db,
            other.disp,
            job_id=job.id,
            loaded_miles="7",
            loaded_miles_source="dispatcher_entered",
        )
    # Company B's schedule is invisible to company A.
    assert applicable_schedule(db, shop.company.id, "tow", datetime.now(UTC)).company_id == (
        shop.company.id
    )


def test_pricing_uses_company_timezone_and_decimal(db, shop: Shop, tow_schedule) -> None:
    result = miles(db, shop, shop.tow(), Decimal("12.345"))
    assert result.total_minor == 12500 + 5142  # 7.345 × $7.00 = $51.415 → $51.42 half-up


# ------------------------------------------------------------------ pricing basis (review)


def _windowed_schedule(db, shop):
    rules, windows = day_night_tow_rules()
    draft = create_schedule_draft(
        db,
        shop.owner,
        schedule_key="day-night-tow",
        service_types=["tow"],
        effective_from=EPOCH,
        rules=rules,
        time_windows=windows,
    )
    return publish_schedule(db, shop.owner, version_id=draft.id, approval=approve(db, shop.owner))


def test_quote_stops_counting_when_requested_time_moves_to_another_rate_window(db, shop: Shop):
    _windowed_schedule(db, shop)
    # 10:00 Eastern = day rate; 22:00 Eastern = night rate (company timezone America/New_York)
    day = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
    night = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)
    job = shop.tow(**KNOWN_CAR)
    db.refresh(job)
    update_job_details(
        db, shop.disp, job_id=job.id, expected_version=job.version, changes={"requested_for": day}
    )
    db.refresh(job)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    _, quote = quote_job(db, shop.disp, job, miles="5")
    assert quote.total_minor == 12500  # day hookup
    update_job_details(
        db, shop.disp, job_id=job.id, expected_version=job.version, changes={"requested_for": night}
    )
    db.refresh(job)
    assert not has_priced_estimate(db, job)
    with pytest.raises(StatusChangeRejected) as exc:
        change_job_status(
            db, shop.disp, job_id=job.id, expected_version=job.version, to_status="dispatched"
        )
    assert exc.value.code == "quote_required"
    _, requote = quote_job(db, shop.disp, job, miles="5")
    assert requote.total_minor == 17500  # night hookup
    assert (
        change_job_status(
            db, shop.disp, job_id=job.id, expected_version=job.version, to_status="dispatched"
        ).status
        == "dispatched"
    )


def test_company_timezone_change_invalidates_the_quote(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow()
    quote_job(db, shop.disp, job)
    assert has_priced_estimate(db, job)
    shop.company.timezone = "America/Chicago"
    db.flush()
    assert not has_priced_estimate(db, job)


def test_estimate_records_its_pricing_basis(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow(**KNOWN_CAR)
    estimate = send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
    )
    assert estimate.payload["pricing_basis"] == {
        "service_type": "tow",
        "tow_authority": "consent",
        "vehicle_class": "light",
        "requested_for": None,
        "service_time_basis": "time_of_estimate",
        "company_timezone": "America/New_York",
    }


# ------------------------------------------------- effective service time (review finding 3)

# 10:00 and 22:00 Eastern: the fictitious day ($125) and night ($175) windows.
DAY = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)
NIGHT = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)


def _clock(monkeypatch, at):
    monkeypatch.setattr("app.job_pricing._now", lambda: at)


def test_asap_estimate_sent_by_day_cannot_be_accepted_at_night(db, shop, monkeypatch) -> None:
    _windowed_schedule(db, shop)
    job = shop.tow()
    assert job.requested_for is None
    _clock(monkeypatch, DAY)
    estimate = _estimate(db, shop, job)
    assert estimate.total_minor == 12500
    assert estimate.payload["context"]["service_time"] == DAY.isoformat()
    _clock(monkeypatch, NIGHT)
    db.refresh(job)
    with pytest.raises(PricingUnavailable, match="different rate window"):
        accept_quote(
            db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
        )
    assert current_quote(db, job) is None
    # A fresh estimate at night prices the night window and can be accepted.
    night_estimate = _estimate(db, shop, job)
    assert night_estimate.total_minor == 17500
    db.refresh(job)
    quote = accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=night_estimate.id, expected_version=job.version
    )
    assert quote.total_minor == 17500


def test_asap_estimate_stays_valid_within_its_rate_window(db, shop, monkeypatch) -> None:
    _windowed_schedule(db, shop)
    job = shop.tow()
    _clock(monkeypatch, DAY)
    estimate = _estimate(db, shop, job)
    _clock(monkeypatch, DAY + timedelta(hours=3))  # 13:00 Eastern, still day
    db.refresh(job)
    quote = accept_quote(
        db, shop.disp, job_id=job.id, estimate_id=estimate.id, expected_version=job.version
    )
    assert quote.total_minor == 12500
    assert has_priced_estimate(db, job)


def test_asap_quote_stops_counting_when_the_clock_crosses_windows(db, shop, monkeypatch) -> None:
    _windowed_schedule(db, shop)
    job = shop.tow(**KNOWN_CAR)
    _clock(monkeypatch, DAY)
    db.refresh(job)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    quote_job(db, shop.disp, job, miles="5")
    assert has_priced_estimate(db, job)
    _clock(monkeypatch, NIGHT)
    assert not has_priced_estimate(db, job)
    with pytest.raises(StatusChangeRejected) as exc:
        change_job_status(
            db, shop.disp, job_id=job.id, expected_version=job.version, to_status="dispatched"
        )
    assert exc.value.code == "quote_required"


def test_requested_for_quote_ignores_the_clock(db, shop, monkeypatch) -> None:
    _windowed_schedule(db, shop)
    job = shop.tow()
    update_job_details(
        db, shop.disp, job_id=job.id, expected_version=job.version, changes={"requested_for": DAY}
    )
    db.refresh(job)
    _clock(monkeypatch, NIGHT)  # sent at night for a daytime tow: the day rate applies
    _, quote = quote_job(db, shop.disp, job, miles="5")
    assert quote.total_minor == 12500
    assert quote.payload["context"]["service_time"] == DAY.isoformat()
    assert quote.payload["pricing_basis"]["service_time_basis"] == "requested_for"
    _clock(monkeypatch, DAY + timedelta(days=30))
    assert has_priced_estimate(db, job)


def test_send_estimate_refuses_a_priced_at_override(db, shop: Shop, tow_schedule) -> None:
    job = shop.tow()
    with pytest.raises(JobError, match="previews only"):
        send_estimate(
            db,
            shop.disp,
            job_id=job.id,
            loaded_miles="7",
            loaded_miles_source="dispatcher_entered",
            priced_at=NIGHT,
        )
    assert db.scalar(select(PricingSnapshot).where(PricingSnapshot.job_id == job.id)) is None


def test_price_job_preview_at_another_time_stores_nothing(db, shop, monkeypatch) -> None:
    _windowed_schedule(db, shop)
    job = shop.tow()
    _clock(monkeypatch, DAY)
    preview = price_job(
        db,
        shop.disp,
        job_id=job.id,
        loaded_miles="5",
        loaded_miles_source="dispatcher_entered",
        priced_at=NIGHT,
    )
    assert preview.total_minor == 17500
    assert db.scalar(select(PricingSnapshot).where(PricingSnapshot.job_id == job.id)) is None
    with pytest.raises(JobError, match="timezone-aware"):
        price_job(
            db,
            shop.disp,
            job_id=job.id,
            loaded_miles="5",
            loaded_miles_source="dispatcher_entered",
            priced_at=NIGHT.replace(tzinfo=None),
        )


def test_asap_snapshot_is_current_only_in_its_own_window(db, shop, monkeypatch) -> None:
    """quote_is_current re-prices the snapshot's own stored rules at the current time."""
    _windowed_schedule(db, shop)
    job = shop.tow()
    _clock(monkeypatch, DAY)
    estimate = _estimate(db, shop, job)
    assert quote_is_current(db, job, estimate)
    # Same stored rules, clock in the other window: replay at "now" disagrees.
    _clock(monkeypatch, NIGHT)
    assert not quote_is_current(db, job, estimate)


# ------------------------------------------------------------- lineage in the database (review)

_SNAPSHOT_SQL = (
    "INSERT INTO pricing_snapshots (id, company_id, job_id, schedule_version_id, "
    "source_snapshot_id, document_type, schema_version, engine_version, payload, "
    "payload_sha256, total_minor, currency) VALUES (gen_random_uuid(), :c, :j, :sv, :src, "
    ":doc, 1, '0.1.0', '{}', repeat('a', 64), 100, 'USD')"
)


def _estimate(db, shop, job):
    return send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
    )


def test_db_rejects_a_quote_sourced_from_another_jobs_estimate(db, shop, tow_schedule) -> None:
    a, b = shop.tow(), shop.tow()
    est_a = _estimate(db, shop, a)
    with pytest.raises(IntegrityError, match="fk_snapshot_source_same_job"):
        with db.begin_nested():
            db.execute(
                text(_SNAPSHOT_SQL),
                {
                    "c": shop.company.id,
                    "j": b.id,
                    "sv": tow_schedule.id,
                    "src": est_a.id,
                    "doc": "quote_accepted",
                },
            )


def test_db_rejects_a_quote_sourced_from_another_quote(db, shop, tow_schedule) -> None:
    job = shop.tow()
    _, quote = quote_job(db, shop.disp, job)
    with pytest.raises(DBAPIError, match="must come from a sent estimate"):
        with db.begin_nested():
            db.execute(
                text(_SNAPSHOT_SQL),
                {
                    "c": shop.company.id,
                    "j": job.id,
                    "sv": tow_schedule.id,
                    "src": quote.id,
                    "doc": "quote_accepted",
                },
            )


def test_db_rejects_a_quote_without_a_source(db, shop, tow_schedule) -> None:
    job = shop.tow()
    with pytest.raises(IntegrityError, match="ck_snapshot_quote_has_source"):
        with db.begin_nested():
            db.execute(
                text(_SNAPSHOT_SQL),
                {
                    "c": shop.company.id,
                    "j": job.id,
                    "sv": tow_schedule.id,
                    "src": None,
                    "doc": "quote_accepted",
                },
            )


def test_db_rejects_a_link_to_another_jobs_snapshot(db, shop, tow_schedule) -> None:
    a, b = shop.tow(), shop.tow()
    est_a = _estimate(db, shop, a)
    # Free the snapshot's one link slot so only the same-job rule is under test.
    db.execute(text("DELETE FROM job_price_links WHERE snapshot_id = :s"), {"s": est_a.id})
    with pytest.raises(IntegrityError, match="fk_price_link_snapshot_same_job"):
        with db.begin_nested():
            db.add(
                JobPriceLink(
                    company_id=shop.company.id, job_id=b.id, snapshot_id=est_a.id, role="estimate"
                )
            )
            db.flush()


def test_db_rejects_a_link_whose_role_doesnt_match_the_snapshot(db, shop, tow_schedule) -> None:
    job = shop.tow()
    est = send_estimate(
        db, shop.disp, job_id=job.id, loaded_miles="7", loaded_miles_source="dispatcher_entered"
    )
    db.execute(text("DELETE FROM job_price_links WHERE snapshot_id = :s"), {"s": est.id})
    with pytest.raises(DBAPIError, match="does not match snapshot type"):
        with db.begin_nested():
            db.add(
                JobPriceLink(
                    company_id=shop.company.id,
                    job_id=job.id,
                    snapshot_id=est.id,
                    role="accepted_quote",
                )
            )
            db.flush()


def test_snapshot_priced_at_a_time_other_than_requested_for_never_counts(db, shop) -> None:
    """Backstop: basis says requested_for X, but the context was priced at Y → not current."""
    _windowed_schedule(db, shop)
    job = shop.tow()
    update_job_details(
        db, shop.disp, job_id=job.id, expected_version=job.version, changes={"requested_for": DAY}
    )
    db.refresh(job)
    estimate = _estimate(db, shop, job)
    assert quote_is_current(db, job, estimate)
    forged = copy.deepcopy(estimate.payload)
    forged["context"]["service_time"] = NIGHT.isoformat()
    lookalike = SimpleNamespace(total_minor=estimate.total_minor, payload=forged)
    assert not quote_is_current(db, job, lookalike)

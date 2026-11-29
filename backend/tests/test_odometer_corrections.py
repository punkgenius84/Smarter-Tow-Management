"""Odometer corrections (step 5b follow-up; owner decision 2026-11-29).

A wrong reading is never overwritten: a supervisor or owner adds a correction row that
supersedes it, with a reason, the user and the time; it's audited, and invoices use the
latest reading and show the history.
"""

import copy

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.job_invoicing import (
    correct_odometer_reading,
    issue_invoice,
    record_routing_estimate,
    verify_invoice,
)
from app.jobs import JobConflict, JobError, job_history
from app.models import AuditEvent, Permission, Role, role_permissions
from app.pricing.snapshot import SnapshotMismatch
from app.pricing_models import JobMeasurement
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.test_assignments import Shop, catalog, ctx, member  # noqa: F401 - fixture
from tests.test_job_invoicing import (
    _fake,
    _version,
    completed_tow,
    drive_to,
    issue,
    odometer,
    quoted_tow,
)


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def tow_schedule(db: Session, shop: Shop):
    return publish_owner_tow_schedule(db, shop.owner)


def reading(db, job, kind):
    """The current reading of a kind (the one no correction supersedes)."""
    rows = db.scalars(
        select(JobMeasurement).where(JobMeasurement.job_id == job.id, JobMeasurement.kind == kind)
    ).all()
    superseded = {r.supersedes_id for r in rows}
    (current,) = [r for r in rows if r.id not in superseded]
    return current


def correct(db, actor, job, stage, value, *, corrects=None, reason="misread the dial"):
    kind = f"odometer_{stage}"
    target = corrects or reading(db, job, kind).id
    return correct_odometer_reading(
        db, actor, job_id=job.id, stage=stage, corrects_id=target, reading=value, reason=reason
    )


def test_correction_preserves_the_original(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)  # 100198.0 → 100205.3
    original = reading(db, job, "odometer_at_dest")
    fix = correct(db, shop.owner, job, "at_dest", "100208.0")
    assert (fix.supersedes_id, fix.correction_reason) == (original.id, "misread the dial")
    assert fix.recorded_by_user_id == shop.owner.user_id and fix.recorded_at is not None
    db.refresh(original)
    assert str(original.value) == "100205.3"  # untouched
    assert reading(db, job, "odometer_at_dest").id == fix.id
    event = job_history(db, shop.disp, job_id=job.id)[-1]
    assert event.event_type == "measurement_corrected"
    assert event.payload["old_value"] == "100205.3" and event.payload["new_value"] == "100208.0"
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "jobs.measurement_corrected",
            AuditEvent.target_id == str(fix.id),
        )
    )
    assert audit.actor_user_id == shop.owner.user_id
    assert audit.details["reason"] == "misread the dial"
    assert audit.details["corrects_id"] == str(original.id)


def test_invoice_uses_the_correction_and_shows_the_history(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    original = reading(db, job, "odometer_at_dest")
    correct(db, shop.owner, job, "at_dest", "100207.0", reason="first fix")
    second = correct(db, shop.owner, job, "at_dest", "100208.0", reason="second fix")
    invoice = issue(db, shop.billing, job)
    assert invoice.total_minor == 16000  # 10.0 loaded miles from the corrected reading
    entry = invoice.payload["final_measurements"]["loaded_miles"]["odometer"]["at_dest"]
    assert entry["measurement_id"] == str(second.id)
    assert entry["correction_reason"] == "second fix"
    assert [h["value"] for h in entry["history"]] == ["100205.3", "100207.0"]  # oldest first
    assert entry["history"][0]["measurement_id"] == str(original.id)
    assert (
        invoice.payload["final_measurements"]["loaded_miles"]["odometer"]["loaded"]["history"] == []
    )
    verify_invoice(db, invoice)
    forged = copy.deepcopy(invoice.payload)
    forged["final_measurements"]["loaded_miles"]["odometer"]["at_dest"]["history"] = []
    with pytest.raises(SnapshotMismatch, match="correction history"):
        verify_invoice(db, _fake(invoice, forged))


def test_only_supervisors_or_owners_correct(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied, match="jobs.measurements.correct"):
            correct(db, actor, job, "at_dest", "100208.0")
    # A company can grant it to a supervisor-style role.
    supervisor = Role(company_id=shop.company.id, key="supervisor", name="Supervisor")
    db.add(supervisor)
    db.flush()
    perm = db.scalar(select(Permission.id).where(Permission.key == "jobs.measurements.correct"))
    db.execute(role_permissions.insert(), [{"role_id": supervisor.id, "permission_id": perm}])
    boss = ctx(db, member(db, shop.company, "boss@a-towing.test", "supervisor"))
    assert correct(db, boss, job, "at_dest", "100208.0").recorded_by_user_id == boss.user_id


@pytest.mark.parametrize("reason", [None, "", "   "])
def test_a_reason_is_required(db, shop, tow_schedule, reason) -> None:
    job, _ = completed_tow(db, shop)
    with pytest.raises(JobError, match="reason"):
        correct(db, shop.owner, job, "at_dest", "100208.0", reason=reason)


def test_stale_correction_is_a_conflict_not_a_stack(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    original = reading(db, job, "odometer_at_dest")
    correct(db, shop.owner, job, "at_dest", "100208.0")
    with pytest.raises(JobConflict, match="already been corrected"):
        correct(db, shop.owner, job, "at_dest", "100209.0", corrects=original.id)
    loaded = reading(db, job, "odometer_loaded")
    with pytest.raises(JobConflict, match="isn't this stage's reading"):
        correct(db, shop.owner, job, "at_dest", "100209.0", corrects=loaded.id)


def test_correction_guards(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    with pytest.raises(JobError, match="same as the current one"):
        correct(db, shop.owner, job, "at_dest", "100205.300")
    with pytest.raises(JobError, match="lower than the loaded reading"):
        correct(db, shop.owner, job, "at_dest", "100100.0")
    with pytest.raises(JobError, match="lower than the loaded reading"):
        correct(db, shop.owner, job, "loaded", "100300.0")
    with pytest.raises(JobError, match="at most 3 decimal places"):
        correct(db, shop.owner, job, "at_dest", "100208.0001")
    with pytest.raises(JobError, match="stage must be"):
        correct(
            db, shop.owner, job, "routing", "7", corrects=reading(db, job, "odometer_loaded").id
        )


def test_nothing_to_correct(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop, at_dest=None)
    with pytest.raises(JobError, match="no at_dest odometer reading to correct"):
        correct_odometer_reading(
            db,
            shop.owner,
            job_id=job.id,
            stage="at_dest",
            corrects_id=reading(db, job, "odometer_loaded").id,
            reading="100208.0",
            reason="x",
        )


def test_corrections_freeze_once_invoiced(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    invoice = issue(db, shop.billing, job)
    with pytest.raises(JobConflict, match="already invoiced"):
        correct(db, shop.owner, job, "at_dest", "100208.0")
    verify_invoice(db, invoice)


def test_correction_before_completion(db, shop, tow_schedule) -> None:
    job, _ = quoted_tow(db, shop)
    drive_to(db, shop, job, "loaded")
    odometer(db, shop, job, "loaded", "100198.0")
    fix = correct(db, shop.owner, job, "loaded", "100197.5")
    assert reading(db, job, "odometer_loaded").id == fix.id


def test_recording_again_points_to_a_correction(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    with pytest.raises(JobConflict, match="supervisor or owner can correct it"):
        odometer(db, shop, job, "at_dest", "100208.0", actor=shop.disp, reason="re-read")


def test_other_companies_cannot_correct(db, shop, tow_schedule, catalog) -> None:  # noqa: F811
    job, _ = completed_tow(db, shop)
    other = Shop(db, "b-towing")
    with pytest.raises(JobError, match="not found"):
        correct(db, other.owner, job, "at_dest", "100208.0")


def test_routing_estimate_flow_unchanged(db, shop, tow_schedule) -> None:
    """Owner decisions 3 and 4 keep their behaviour; corrections don't touch routing."""
    job, _ = completed_tow(db, shop)
    record_routing_estimate(db, shop.disp, job_id=job.id, loaded_miles="9", provider="RouteTool")
    invoice = issue_invoice(
        db,
        shop.billing,
        job_id=job.id,
        expected_version=_version(db, job),
        miles_source="routing_estimate",
    )
    assert invoice.total_minor == 15300


# ------------------------------------------------------------------ the database


_ROW_SQL = (
    "INSERT INTO job_measurements (id, company_id, job_id, kind, value, provider, "
    "supersedes_id, correction_reason) VALUES (gen_random_uuid(), :c, :j, :k, "
    "CAST(:v AS numeric), :p, :s, :r)"
)


def _row(db, shop, job, kind, value="1", provider=None, supersedes=None, reason=None):
    with db.begin_nested():
        db.execute(
            text(_ROW_SQL),
            {
                "c": shop.company.id,
                "j": job.id,
                "k": kind,
                "v": value,
                "p": provider,
                "s": supersedes,
                "r": reason,
            },
        )


def test_db_correction_rules(db: Session, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    loaded = reading(db, job, "odometer_loaded")
    at_dest = reading(db, job, "odometer_at_dest")
    other_job, _ = quoted_tow(db, shop)
    cases = (
        # A second original of the same kind.
        ({"kind": "odometer_loaded"}, "uq_measurement_original_per_kind"),
        # A correction without a reason / a reason without a correction.
        ({"kind": "odometer_loaded", "supersedes": loaded.id}, "ck_measurement_correction_reason"),
        ({"kind": "odometer_loaded", "reason": "x"}, "ck_measurement_correction_reason"),
        # A correction of another kind's reading.
        (
            {"kind": "odometer_at_dest", "supersedes": loaded.id, "reason": "x"},
            "fk_measurement_supersedes_same_kind",
        ),
    )
    for kwargs, constraint in cases:
        with pytest.raises(IntegrityError, match=constraint):
            _row(db, shop, job, **kwargs)
    # A correction pointing at another job's reading.
    with pytest.raises(IntegrityError, match="fk_measurement_supersedes_same_kind"):
        _row(db, shop, other_job, "odometer_at_dest", supersedes=at_dest.id, reason="x")
    # Routing estimates aren't corrected.
    record_routing_estimate(db, shop.disp, job_id=job.id, loaded_miles="9", provider="RouteTool")
    routing = reading(db, job, "routing_estimate")
    with pytest.raises(IntegrityError, match="ck_measurement_correction_odometer_only"):
        _row(db, shop, job, "routing_estimate", "8", "RouteTool", routing.id, "x")
    # A reading is superseded at most once: no forks.
    _row(db, shop, job, "odometer_at_dest", "100208.0", supersedes=at_dest.id, reason="fix")
    with pytest.raises(IntegrityError, match="uq_measurement_superseded_once"):
        _row(db, shop, job, "odometer_at_dest", "100209.0", supersedes=at_dest.id, reason="fork")


def test_corrections_are_append_only(db, shop, tow_schedule) -> None:
    job, _ = completed_tow(db, shop)
    fix = correct(db, shop.owner, job, "at_dest", "100208.0")
    for sql in (
        "UPDATE job_measurements SET correction_reason = 'edited' WHERE id = :i",
        "UPDATE job_measurements SET supersedes_id = NULL, correction_reason = NULL WHERE id = :i",
        "DELETE FROM job_measurements WHERE id = :i",
    ):
        with pytest.raises(DBAPIError, match="append-only|permission denied"):
            with db.begin_nested():
                db.execute(text(sql), {"i": fix.id})

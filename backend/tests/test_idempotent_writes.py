"""Idempotency keys on customer create, job notes and sent estimates (issue #52).

Same contract as job create, status change, assignment and invoice issue (ADR-0008):
keys are unique per company and bound to a canonical request hash. A matching retry
returns the original record with no second side effect; the same key with a different
payload, or from a different user, is ``IdempotencyConflict`` (HTTP 409). Requests
without a key behave exactly as before.
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.job_models import Customer, CustomerContact, JobEvent
from app.job_pricing import send_estimate
from app.jobs import IdempotencyConflict, JobError, add_job_note, create_customer, create_job
from app.models import AuditEvent
from app.pricing_models import JobPriceLink, PricingSnapshot
from tests.pricing_fixtures import publish_owner_tow_schedule
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture

PHONE = {"kind": "phone", "value": "(352) 555-0100", "label": "Primary", "sms_consent": True}


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


@pytest.fixture
def other(db: Session, shop: Shop) -> Shop:
    """A second company, for tenant isolation."""
    return Shop(db, slug="b-towing")


def count(db, model, **where) -> int:
    statement = select(func.count()).select_from(model)
    for column, value in where.items():
        statement = statement.where(getattr(model, column) == value)
    return db.scalar(statement)


def tow(db, actor, address="100 Main St, Ocala, FL"):
    return create_job(
        db,
        actor,
        source="phone",
        service_type="tow",
        tow_authority="consent",
        pickup_address=address,
    )


# ------------------------------------------------------------------ customers


def new_customer(db, actor, key, name="Jane Doe", contacts=(PHONE,)):
    return create_customer(
        db,
        actor,
        customer_type="individual",
        display_name=name,
        contacts=[dict(c) for c in contacts],
        idempotency_key=key,
    )


def test_customer_retry_returns_the_original_with_no_second_record(db: Session, shop) -> None:
    first = new_customer(db, shop.disp, "intake-call-0001")
    again = new_customer(db, shop.disp, "intake-call-0001")
    assert again.id == first.id
    assert count(db, Customer, company_id=shop.company.id) == 1
    assert count(db, CustomerContact, customer_id=first.id) == 1
    audits = count(db, AuditEvent, action="customer.created", target_id=str(first.id))
    assert audits == 1


def test_customer_key_reuse_with_a_different_payload_conflicts(db: Session, shop) -> None:
    new_customer(db, shop.disp, "intake-call-0002")
    for changed in (
        {"name": "Jane Doe Jr"},
        {"contacts": ({**PHONE, "value": "(352) 555-0199"},)},
        {"contacts": ()},
    ):
        with pytest.raises(IdempotencyConflict):
            new_customer(db, shop.disp, "intake-call-0002", **changed)
    assert count(db, Customer, company_id=shop.company.id) == 1


def test_customer_key_reused_by_another_user_conflicts(db: Session, shop) -> None:
    new_customer(db, shop.disp, "intake-call-0003")
    with pytest.raises(IdempotencyConflict):
        new_customer(db, shop.owner, "intake-call-0003")


def test_customer_keys_are_per_company(db: Session, shop, other) -> None:
    mine = new_customer(db, shop.disp, "intake-call-0004")
    theirs = new_customer(db, other.disp, "intake-call-0004", name="Someone Else")
    assert theirs.id != mine.id
    assert theirs.company_id == other.company.id
    assert new_customer(db, shop.disp, "intake-call-0004").id == mine.id


def test_customer_without_a_key_is_unchanged(db: Session, shop) -> None:
    a = new_customer(db, shop.disp, None)
    b = new_customer(db, shop.disp, None)
    assert a.id != b.id
    assert a.idempotency_key is None and a.request_hash is None


def test_customer_rejected_request_records_nothing_under_the_key(db: Session, shop) -> None:
    with pytest.raises(JobError):
        new_customer(db, shop.disp, "intake-call-0005", contacts=({**PHONE, "value": "12"},))
    assert count(db, Customer, company_id=shop.company.id) == 0
    assert new_customer(db, shop.disp, "intake-call-0005").display_name == "Jane Doe"


@pytest.mark.parametrize("bad", ["short", "has space key", "x" * 81, "semi;colon-key", ""])
def test_invalid_keys_are_rejected(db: Session, shop, bad) -> None:
    job = tow(db, shop.disp)
    with pytest.raises(JobError, match="idempotency_key"):
        new_customer(db, shop.disp, bad)
    with pytest.raises(JobError, match="idempotency_key"):
        add_job_note(db, shop.disp, job_id=job.id, note="hi", idempotency_key=bad)


# ------------------------------------------------------------------ job notes


def note_events(db, job) -> int:
    return count(db, JobEvent, job_id=job.id, event_type="note_added")


def test_note_retry_returns_the_original_event_once(db: Session, shop) -> None:
    job = tow(db, shop.disp)
    first = add_job_note(
        db, shop.disp, job_id=job.id, note="Gate code 1234", idempotency_key="note-abc-0001"
    )
    again = add_job_note(
        db, shop.disp, job_id=job.id, note="  Gate code 1234 ", idempotency_key="note-abc-0001"
    )
    assert again.id == first.id
    assert note_events(db, job) == 1


def test_note_key_reuse_with_a_different_note_or_job_conflicts(db: Session, shop) -> None:
    job, other_job = tow(db, shop.disp), tow(db, shop.disp, address="2 Elm St")
    add_job_note(db, shop.disp, job_id=job.id, note="Gate code 1234", idempotency_key="note-0002")
    with pytest.raises(IdempotencyConflict):
        add_job_note(db, shop.disp, job_id=job.id, note="Gate 9999", idempotency_key="note-0002")
    with pytest.raises(IdempotencyConflict):
        add_job_note(
            db, shop.disp, job_id=other_job.id, note="Gate code 1234", idempotency_key="note-0002"
        )
    with pytest.raises(IdempotencyConflict):
        add_job_note(
            db, shop.owner, job_id=job.id, note="Gate code 1234", idempotency_key="note-0002"
        )
    assert note_events(db, job) == 1 and note_events(db, other_job) == 0


def test_note_key_cannot_replay_a_different_kind_of_keyed_event(db: Session, shop) -> None:
    # Keys share job_events' per-company namespace with job create, status, etc.
    job = create_job(
        db,
        shop.disp,
        source="phone",
        service_type="lockout",
        pickup_address="3 Oak St",
        idempotency_key="shared-key-0003",
    )
    with pytest.raises(IdempotencyConflict):
        add_job_note(db, shop.disp, job_id=job.id, note="hi", idempotency_key="shared-key-0003")


def test_note_keys_are_per_company(db: Session, shop, other) -> None:
    mine, theirs = tow(db, shop.disp), tow(db, other.disp)
    a = add_job_note(db, shop.disp, job_id=mine.id, note="Ours", idempotency_key="note-key-0004")
    b = add_job_note(
        db, other.disp, job_id=theirs.id, note="Theirs", idempotency_key="note-key-0004"
    )
    assert a.id != b.id and b.company_id == other.company.id


def test_note_key_never_reaches_another_companys_job(db: Session, shop, other) -> None:
    theirs = tow(db, other.disp)
    with pytest.raises(JobError, match="not found"):
        add_job_note(db, shop.disp, job_id=theirs.id, note="hi", idempotency_key="note-key-0005")
    assert note_events(db, theirs) == 0


def test_note_without_a_key_still_appends_every_time(db: Session, shop) -> None:
    job = tow(db, shop.disp)
    add_job_note(db, shop.disp, job_id=job.id, note="Same")
    add_job_note(db, shop.disp, job_id=job.id, note="Same")
    assert note_events(db, job) == 2


# ------------------------------------------------------------------ sent estimates


@pytest.fixture
def priced(db: Session, shop):
    publish_owner_tow_schedule(db, shop.owner)
    return shop


def estimate(db, actor, job, key, miles="7.30"):
    return send_estimate(
        db,
        actor,
        job_id=job.id,
        loaded_miles=miles,
        loaded_miles_source="dispatcher_entered",
        idempotency_key=key,
    )


def estimates(db, job) -> int:
    return count(db, PricingSnapshot, job_id=job.id, document_type="estimate_sent")


def test_estimate_retry_returns_the_original_snapshot_once(db: Session, priced) -> None:
    job = tow(db, priced.disp)
    first = estimate(db, priced.disp, job, "estimate-0001")
    db.refresh(job)
    again = estimate(db, priced.disp, job, "estimate-0001")
    assert again.id == first.id and again.total_minor == first.total_minor
    assert estimates(db, job) == 1
    assert count(db, JobPriceLink, job_id=job.id, role="estimate") == 1
    assert count(db, JobEvent, job_id=job.id, event_type="estimate_sent") == 1


def test_estimate_replay_returns_the_stored_estimate_even_after_the_job_changed(
    db: Session, priced
) -> None:
    job = tow(db, priced.disp)
    first = estimate(db, priced.disp, job, "estimate-0002")
    add_job_note(db, priced.disp, job_id=job.id, note="later activity")
    assert estimate(db, priced.disp, job, "estimate-0002").id == first.id


def test_estimate_key_reuse_with_different_inputs_conflicts(db: Session, priced) -> None:
    job, other_job = tow(db, priced.disp), tow(db, priced.disp, address="2 Elm St")
    estimate(db, priced.disp, job, "estimate-0003")
    with pytest.raises(IdempotencyConflict):
        estimate(db, priced.disp, job, "estimate-0003", miles="10.00")
    with pytest.raises(IdempotencyConflict):
        estimate(db, priced.disp, other_job, "estimate-0003")
    with pytest.raises(IdempotencyConflict):
        estimate(db, priced.owner, job, "estimate-0003")
    assert estimates(db, job) == 1 and estimates(db, other_job) == 0


def test_estimate_keys_are_per_company(db: Session, priced, other) -> None:
    publish_owner_tow_schedule(db, other.owner)
    mine, theirs = tow(db, priced.disp), tow(db, other.disp)
    a = estimate(db, priced.disp, mine, "estimate-0004")
    b = estimate(db, other.disp, theirs, "estimate-0004")
    assert a.id != b.id and b.company_id == other.company.id


def test_estimate_without_a_key_still_creates_a_new_estimate(db: Session, priced) -> None:
    job = tow(db, priced.disp)
    estimate(db, priced.disp, job, None)
    db.refresh(job)
    estimate(db, priced.disp, job, None)
    assert estimates(db, job) == 2


def test_failed_estimate_leaves_the_key_unused(db: Session, priced) -> None:
    job = tow(db, priced.disp)
    with pytest.raises(JobError):
        estimate(db, priced.disp, job, "estimate-0005", miles="-1")
    assert estimates(db, job) == 0
    assert estimate(db, priced.disp, job, "estimate-0005").job_id == job.id

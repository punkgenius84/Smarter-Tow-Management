# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Notice and letter records (Milestone 6 groundwork). Records only."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.authz import PermissionDenied
from app.fleet_upkeep import company_today
from app.impound import add_party, change_party, withdraw_party
from app.jobs import IdempotencyConflict, JobError
from app.models import AuditEvent
from app.notice_models import NoticeEvent, NoticeRecord
from app.notices import (
    NoticeConflict,
    NoticeError,
    NoticeNotFound,
    job_notices,
    prepare_notice,
    record_notice_event,
)
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_impound import OWNER_PARTY, towed

_keys = iter(range(1, 100_000))


def key() -> str:
    return f"notice-key-{next(_keys):06d}"


def party(shop: Shop, job, **change):
    return add_party(shop.db, shop.disp, job_id=job.id, **{**OWNER_PARTY, **change})


def prepare(shop: Shop, job, who, **kw):
    return prepare_notice(
        shop.db, kw.pop("actor", shop.disp), job_id=job.id, party_id=who.id,
        kind=kw.pop("kind", "notice"), method=kw.pop("method", "certified_mail"),
        subject=kw.pop("subject", "Vehicle towed and stored"),
        idempotency_key=kw.pop("idempotency_key", key()), **kw,
    )


def event(shop: Shop, notice, kind, **kw):
    return record_notice_event(
        shop.db, kw.pop("actor", shop.disp), notice_id=notice.id, kind=kind,
        idempotency_key=kw.pop("idempotency_key", key()), **kw,
    )


def today(shop: Shop):
    return company_today(shop.db, shop.company.id)


# ------------------------------------------------------------------ prepare


def test_prepare_copies_the_party_address_and_later_changes_dont_rewrite_it(db, shop) -> None:
    job = towed(shop)
    owner = party(shop, job)
    notice = prepare(shop, job, owner, reference="Template A, v1")
    change_party(db, shop.disp, party_id=owner.id, change_reason="Moved",
                 **{**OWNER_PARTY, "address_line1": "40 Bay St"})
    view = job_notices(db, shop.billing, job_id=job.id)
    (only,) = view["notices"]
    assert only["id"] == notice.id and only["status"] == "prepared"
    assert only["recipient"]["address_line1"] == "12 Palm Ave"
    assert (only["recipient"]["state"], only["recipient"]["postal_code"]) == ("FL", "33601")
    assert only["reference"] == "Template A, v1" and only["prepared_by"]
    assert view["can_manage"] is False  # billing can see, not record
    assert job_notices(db, shop.disp, job_id=job.id)["can_manage"] is True


def test_only_current_parties_with_an_address_on_this_job(db, shop) -> None:
    job = towed(shop)
    no_address = party(shop, job, address_line1=None, city=None, state=None, postal_code=None)
    with pytest.raises(NoticeConflict, match="no mailing address"):
        prepare(shop, job, no_address)
    old = party(shop, job)
    change_party(db, shop.disp, party_id=old.id, change_reason="Typo",
                 **{**OWNER_PARTY, "name": "Pat Rivera Jr"})
    with pytest.raises(NoticeConflict, match="changed or removed"):
        prepare(shop, job, old)
    gone = party(shop, job, role="lienholder", name="Gulf Credit Union", source="Title")
    withdraw_party(db, shop.disp, party_id=gone.id, reason="Paid off")
    with pytest.raises(NoticeConflict, match="changed or removed"):
        prepare(shop, job, gone)
    other_job = towed(shop)
    elsewhere = party(shop, other_job)
    with pytest.raises(NoticeNotFound, match="on this job"):
        prepare(shop, job, elsewhere)


@pytest.mark.parametrize(
    ("change", "error", "message"),
    [
        ({"kind": "summons"}, NoticeError, "kind"),
        ({"method": "carrier_pigeon"}, NoticeError, "method"),
        ({"subject": "  "}, NoticeError, "Subject is required"),
        ({"subject": "x" * 161}, NoticeError, "at most 160"),
        ({"reference": "r" * 81}, NoticeError, "at most 80"),
        ({"idempotency_key": "short"}, JobError, "idempotency_key"),
    ],
)
def test_prepare_checks_its_fields(db, shop, change, error, message) -> None:
    job = towed(shop)
    owner = party(shop, job)
    with pytest.raises(error, match=message):
        prepare(shop, job, owner, **change)
    assert db.scalar(select(NoticeRecord.id)) is None


def test_prepare_is_idempotent(db, shop) -> None:
    job = towed(shop)
    owner = party(shop, job)
    first = prepare(shop, job, owner, idempotency_key="same-key-001")
    again = prepare(shop, job, owner, idempotency_key="same-key-001")
    assert again.id == first.id
    with pytest.raises(IdempotencyConflict):
        prepare(shop, job, owner, idempotency_key="same-key-001", subject="Something else")
    with pytest.raises(IdempotencyConflict):
        prepare(shop, job, owner, idempotency_key="same-key-001", actor=shop.owner)
    assert len(job_notices(db, shop.disp, job_id=job.id)["notices"]) == 1


# ------------------------------------------------------------------ events


def test_mailed_then_delivered(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    day = today(shop)
    event(shop, notice, "mailed", happened_on=day - timedelta(days=2),
          tracking_number="9407 1000 0000 0000 0000 00")
    event(shop, notice, "note", note="Called the owner too")
    event(shop, notice, "delivered", happened_on=day, note="Green card signed")
    (only,) = job_notices(db, shop.disp, job_id=job.id)["notices"]
    assert only["status"] == "delivered"
    assert only["mailed_on"] == day - timedelta(days=2)
    assert only["tracking_number"] == "9407 1000 0000 0000 0000 00"
    assert [e["kind"] for e in only["events"]] == ["mailed", "note", "delivered"]
    actions = list(db.scalars(select(AuditEvent.action).where(
        AuditEvent.company_id == shop.company.id, AuditEvent.action.like("notice.%"),
    ).order_by(AuditEvent.created_at)))
    assert actions == ["notice.prepared", "notice.mailed", "notice.note", "notice.delivered"]


def test_returned_needs_a_reason_and_ends_the_notice(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    event(shop, notice, "mailed", happened_on=today(shop))
    with pytest.raises(NoticeError, match="Note is required"):
        event(shop, notice, "returned", happened_on=today(shop))
    event(shop, notice, "returned", happened_on=today(shop), note="Not deliverable as addressed")
    with pytest.raises(NoticeConflict, match="already returned"):
        event(shop, notice, "delivered", happened_on=today(shop))
    event(shop, notice, "note", note="Will look for a newer address")
    assert job_notices(db, shop.disp, job_id=job.id)["notices"][0]["status"] == "returned"


def test_event_order_rules(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    day = today(shop)
    with pytest.raises(NoticeConflict, match="mailed first"):
        event(shop, notice, "delivered", happened_on=day)
    with pytest.raises(NoticeError, match="in the future"):
        event(shop, notice, "mailed", happened_on=day + timedelta(days=1))
    with pytest.raises(NoticeError, match="Mailed on is required"):
        event(shop, notice, "mailed")
    with pytest.raises(NoticeError, match="goes with the mailed"):
        event(shop, notice, "note", note="x", tracking_number="ABC12345")
    with pytest.raises(NoticeError, match="only letters"):
        event(shop, notice, "mailed", happened_on=day, tracking_number="<script>")
    with pytest.raises(NoticeError, match="take a date"):
        event(shop, notice, "note", note="x", happened_on=day)
    event(shop, notice, "mailed", happened_on=day)
    with pytest.raises(NoticeConflict, match="already marked mailed"):
        event(shop, notice, "mailed", happened_on=day)
    with pytest.raises(NoticeError, match="before the day it was mailed"):
        event(shop, notice, "delivered", happened_on=day - timedelta(days=1))
    with pytest.raises(NoticeConflict, match="already mailed"):
        event(shop, notice, "cancelled", note="Changed our mind")


def test_cancel_before_mailing(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    event(shop, notice, "cancelled", note="Owner picked the car up")
    with pytest.raises(NoticeConflict, match="already cancelled"):
        event(shop, notice, "mailed", happened_on=today(shop))
    assert job_notices(db, shop.disp, job_id=job.id)["notices"][0]["status"] == "cancelled"


def test_event_retry_replays(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    first = event(shop, notice, "mailed", happened_on=today(shop), idempotency_key="mail-key-01")
    again = event(shop, notice, "mailed", happened_on=today(shop), idempotency_key="mail-key-01")
    assert again.id == first.id
    with pytest.raises(IdempotencyConflict):
        event(shop, notice, "note", note="different", idempotency_key="mail-key-01")


def test_database_allows_one_mailed_and_one_ending(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    event(shop, notice, "mailed", happened_on=today(shop))
    event(shop, notice, "delivered", happened_on=today(shop))
    base = {"company_id": shop.company.id, "notice_id": notice.id,
            "request_hash": "0" * 64, "actor_user_id": shop.disp.user_id}
    for i, extra in enumerate((
        {"kind": "mailed", "happened_on": today(shop)},
        {"kind": "returned", "happened_on": today(shop), "note": "x"},
        {"kind": "cancelled", "note": "x"},
    )):
        with pytest.raises(DBAPIError):
            with db.begin_nested():
                db.add(NoticeEvent(**base, **extra, idempotency_key=f"raw-key-{i:04d}"))
                db.flush()


def test_tables_are_append_only(db, shop) -> None:
    job = towed(shop)
    notice = prepare(shop, job, party(shop, job))
    event(shop, notice, "note", note="x")
    for table in ("notice_records", "notice_events"):
        for statement in (f"DELETE FROM {table}", f"UPDATE {table} SET note = note"
                          if table == "notice_events" else f"UPDATE {table} SET subject = 'x'"):
            with pytest.raises(DBAPIError, match="append-only|permission denied"):
                with db.begin_nested():
                    db.execute(text(statement))


# ------------------------------------------------------------------ access


def test_permissions_and_tenants(db, shop) -> None:
    job = towed(shop)
    owner = party(shop, job)
    with pytest.raises(PermissionDenied):
        prepare(shop, job, owner, actor=shop.billing)
    with pytest.raises(PermissionDenied):
        job_notices(db, shop.driver_ctx[0], job_id=job.id)
    notice = prepare(shop, job, owner)
    with pytest.raises(PermissionDenied):
        event(shop, notice, "note", note="x", actor=shop.billing)
    other = Shop(db, "b-towing")
    with pytest.raises(NoticeNotFound):
        event(shop, notice, "note", note="x", actor=other.disp)
    with pytest.raises(Exception, match="not found"):
        job_notices(db, other.disp, job_id=job.id)
    other_job = towed(other)
    with pytest.raises(NoticeNotFound):
        prepare(other, other_job, owner)


# ------------------------------------------------------------------ HTTP


def test_http_flow(http, db, shop) -> None:
    job = towed(shop)
    owner = party(shop, job)
    disp = sign_in(db, shop.disp)
    assert disp.get(f"/jobs/{job.id}/notices").json()["notices"] == []
    created = disp.post(f"/jobs/{job.id}/notices", {
        "party_id": str(owner.id), "kind": "letter", "method": "first_class_mail",
        "subject": "Vehicle at our lot", "idempotency_key": key(),
    })
    assert created.status_code == 201, created.text
    notice_id = created.json()["notices"][0]["id"]
    mailed = disp.post(f"/notices/{notice_id}/events", {
        "kind": "mailed", "happened_on": today(shop).isoformat(),
        "tracking_number": "9400100000000000000000", "idempotency_key": key(),
    })
    assert mailed.status_code == 201, mailed.text
    assert mailed.json()["notices"][0]["status"] == "mailed"
    early = disp.post(f"/notices/{notice_id}/events", {
        "kind": "mailed", "happened_on": today(shop).isoformat(), "idempotency_key": key(),
    })
    assert early.status_code == 409
    bad = disp.post(f"/jobs/{job.id}/notices", {
        "party_id": str(owner.id), "kind": "letter", "method": "fax",
        "subject": "x", "idempotency_key": key(),
    })
    assert bad.status_code == 422
    extra = disp.post(f"/jobs/{job.id}/notices", {
        "party_id": str(owner.id), "kind": "letter", "method": "first_class_mail",
        "subject": "x", "idempotency_key": key(), "deadline": "2027-01-01",
    })
    assert extra.status_code == 422  # unknown fields are refused, nothing is computed

    billing = sign_in(db, shop.billing)
    assert billing.get(f"/jobs/{job.id}/notices").status_code == 200
    assert billing.post(f"/notices/{notice_id}/events", {
        "kind": "note", "note": "x", "idempotency_key": key(),
    }).status_code == 403
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get(f"/jobs/{job.id}/notices").status_code == 403

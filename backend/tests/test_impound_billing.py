# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Impound release checks the tow bill: an unpaid or uninvoiced bill needs acknowledging."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.impound import ImpoundConflict, impound_detail, release_vehicle, take_into_impound
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog, ctx, member  # noqa: F401
from tests.test_job_invoicing import completed_tow, issue, shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL, pay


def impounded(db, shop, *, invoiced=True):
    job, _ = completed_tow(db, shop)
    db.execute(
        text("UPDATE job_vehicles SET plate = 'ABC123', plate_state = 'FL' WHERE job_id = :j"),
        {"j": job.id},
    )
    if invoiced:
        issue(db, shop.owner, job)
    record = take_into_impound(db, shop.disp, job_id=job.id, location="Row A")
    return job, record


def release(db, shop, record, **kw):
    return release_vehicle(db, shop.owner, impound_id=record.id, released_to_name="Pat Rivera",
                           released_to_role="owner", id_checked=True, **kw)


def test_a_paid_bill_releases_without_a_question(db, shop, tow_schedule) -> None:
    job, record = impounded(db, shop)
    pay(db, shop.billing, job, "141.10")
    detail = impound_detail(db, shop.owner, impound_id=record.id)
    assert (detail["bill_status"], detail["bill_balance_minor"]) == ("paid", 0)
    event = release(db, shop, record)
    assert "bill_at_release" not in event.details


def test_an_unpaid_balance_needs_acknowledging_and_is_kept_on_the_release(
    db, shop, tow_schedule
) -> None:
    job, record = impounded(db, shop)
    pay(db, shop.billing, job, "41.10")
    detail = impound_detail(db, shop.owner, impound_id=record.id)
    assert (detail["bill_status"], detail["bill_balance_minor"]) == ("partial", TOTAL - 4110)
    with pytest.raises(ImpoundConflict, match=r"still has \$100\.00 owed"):
        release(db, shop, record)
    for not_true in (None, "yes", 1):
        with pytest.raises(ImpoundConflict):
            release(db, shop, record, unpaid_acknowledged=not_true)
    event = release(db, shop, record, unpaid_acknowledged=True)
    assert event.details["bill_at_release"] == {"status": "partial", "balance_minor": 10000}


def test_an_uninvoiced_tow_needs_acknowledging(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop, invoiced=False)
    assert impound_detail(db, shop.owner, impound_id=record.id)["bill_status"] == "not_invoiced"
    with pytest.raises(ImpoundConflict, match="isn't invoiced yet"):
        release(db, shop, record)
    event = release(db, shop, record, unpaid_acknowledged=True)
    assert event.details["bill_at_release"]["status"] == "not_invoiced"


def test_the_amount_is_shown_only_with_payments_view(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    # Dispatchers have payments.view by default; a role without it sees only the status.
    db.execute(text(
        "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles WHERE company_id = :c "
        "AND key = 'dispatcher') AND permission_id IN (SELECT id FROM permissions WHERE key = "
        "'payments.view')"), {"c": shop.company.id})
    detail = impound_detail(db, shop.disp, impound_id=record.id)
    assert (detail["bill_status"], detail["bill_balance_minor"]) == ("unpaid", None)


def test_what_was_owed_at_release_is_hidden_without_payments_view(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    release(db, shop, record, unpaid_acknowledged=True)
    with_money = impound_detail(db, shop.disp, impound_id=record.id)
    assert with_money["released"]["bill_at_release"]["balance_minor"] == TOTAL
    db.execute(text(
        "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles WHERE company_id = :c "
        "AND key = 'dispatcher') AND permission_id IN (SELECT id FROM permissions WHERE key = "
        "'payments.view')"), {"c": shop.company.id})
    detail = impound_detail(db, shop.disp, impound_id=record.id)
    assert "bill_at_release" not in detail["released"]
    assert detail["released"]["released_to_name"] == "Pat Rivera"  # the rest of the release stays
    (released_event,) = [e for e in detail["events"] if e["kind"] == "released"]
    assert "bill_at_release" not in released_event["details"]
    assert released_event["details"]["id_checked"] is True


def test_the_refusal_names_the_amount_only_with_payments_view(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    yard = ctx(db, member(db, shop.company, "yard@a-towing.test", "impound_release"))
    with pytest.raises(ImpoundConflict) as refused:
        release_vehicle(db, yard, impound_id=record.id, released_to_name="Pat Rivera",
                        released_to_role="owner", id_checked=True)
    assert "isn't paid in full" in str(refused.value)
    assert "$" not in str(refused.value)
    with pytest.raises(ImpoundConflict, match=r"still has \$141\.10 owed"):
        release(db, shop, record)


def test_http_release_with_a_balance(http, db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    owner = sign_in(db, shop.owner)
    assert owner.get(f"/impounds/{record.id}").json()["bill_status"] == "unpaid"
    body = {"released_to_name": "Pat Rivera", "released_to_role": "owner", "id_checked": True}
    refused = owner.post(f"/impounds/{record.id}/release", body)
    assert refused.status_code == 409 and "$141.10 owed" in refused.text
    done = owner.post(f"/impounds/{record.id}/release", {**body, "unpaid_acknowledged": True})
    assert done.status_code == 200, done.text
    assert done.json()["released"]["bill_at_release"]["balance_minor"] == TOTAL

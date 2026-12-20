# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""The owner's daily storage rate, shown on the impound release screen (never invoiced)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app import impound
from app.authz import PermissionDenied
from app.company_profile import CompanyProfileError, get_storage_rate, set_storage_rate
from app.impound import impound_detail
from app.models import AuditEvent
from tests.test_api import http, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401
from tests.test_impound_billing import impounded, release
from tests.test_job_invoicing import completed_tow, issue, shop, tow_schedule  # noqa: F401
from tests.test_payments import TOTAL


def stored_for(monkeypatch, days: int) -> None:
    """Make "today" fall ``days`` calendar days after the intake (records are append-only)."""
    real = impound.company_today

    def later(db, company_id, now=None):
        today = real(db, company_id, now)
        return today + timedelta(days=days) if now is None else today

    monkeypatch.setattr(impound, "company_today", later)


def test_owner_sets_and_clears_the_rate_with_audit(db, shop) -> None:
    assert get_storage_rate(db, shop.owner) == {"daily_rate_minor": None}
    set_storage_rate(db, shop.owner, daily_rate=" 35.50 ")
    assert get_storage_rate(db, shop.owner) == {"daily_rate_minor": 3550}
    set_storage_rate(db, shop.owner, daily_rate="35.50")  # no change, no audit row
    set_storage_rate(db, shop.owner, daily_rate="")
    assert get_storage_rate(db, shop.owner) == {"daily_rate_minor": None}
    # Both rows share the transaction's timestamp, so compare them without an order.
    rows = list(
        db.scalars(select(AuditEvent).where(AuditEvent.action == "company.storage_rate_changed"))
    )
    changes = [r.details["daily_rate_minor"] for r in rows]
    assert len(changes) == 2
    assert {"old": None, "new": 3550} in changes and {"old": 3550, "new": None} in changes
    assert all(r.company_id == shop.company.id for r in rows)


@pytest.mark.parametrize("bad", ["-5", "0", "abc", "1.234", "10000.01", "1e3", 35])
def test_bad_rates_refused(db, shop, bad) -> None:
    with pytest.raises(CompanyProfileError):
        set_storage_rate(db, shop.owner, daily_rate=bad)


def test_only_the_owner_sets_or_reads_the_setting(db, shop) -> None:
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            set_storage_rate(db, actor, daily_rate="35")
        with pytest.raises(PermissionDenied):
            get_storage_rate(db, actor)


def test_the_database_refuses_an_out_of_range_rate(db, shop) -> None:
    with pytest.raises(IntegrityError):
        db.execute(
            text("UPDATE companies SET impound_daily_rate_minor = 0 WHERE id = :c"),
            {"c": shop.company.id},
        )
        db.flush()


def test_release_screen_shows_rate_days_and_total(db, shop, tow_schedule, monkeypatch) -> None:
    _, record = impounded(db, shop)
    assert impound_detail(db, shop.owner, impound_id=record.id)["storage"] is None  # no rate
    set_storage_rate(db, shop.owner, daily_rate="35")
    stored_for(monkeypatch, 4)
    detail = impound_detail(db, shop.owner, impound_id=record.id)
    assert detail["days_held"] == 4
    assert detail["storage"] == {"daily_rate_minor": 3500, "days": 4, "total_minor": 14000}
    # Shown only: the tow bill is unchanged.
    assert detail["bill_balance_minor"] == TOTAL


def test_the_release_keeps_the_storage_figure(db, shop, tow_schedule, monkeypatch) -> None:
    _, record = impounded(db, shop)
    set_storage_rate(db, shop.owner, daily_rate="25")
    stored_for(monkeypatch, 3)
    event = release(db, shop, record, unpaid_acknowledged=True)
    expected = {"daily_rate_minor": 2500, "days": 3, "total_minor": 7500}
    assert event.details["storage_at_release"] == expected
    set_storage_rate(db, shop.owner, daily_rate="99")  # a later change doesn't rewrite it
    assert impound_detail(db, shop.owner, impound_id=record.id)["storage"] == expected


def test_a_release_before_any_rate_shows_no_storage(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    event = release(db, shop, record, unpaid_acknowledged=True)
    assert "storage_at_release" not in event.details
    set_storage_rate(db, shop.owner, daily_rate="25")
    assert impound_detail(db, shop.owner, impound_id=record.id)["storage"] is None


def test_storage_is_hidden_without_payments_view(db, shop, tow_schedule) -> None:
    _, record = impounded(db, shop)
    set_storage_rate(db, shop.owner, daily_rate="35")
    db.execute(
        text(
            "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles "
            "WHERE company_id = :c AND key = 'dispatcher') AND permission_id IN "
            "(SELECT id FROM permissions WHERE key = 'payments.view')"
        ),
        {"c": shop.company.id},
    )
    assert impound_detail(db, shop.disp, impound_id=record.id)["storage"] is None


def test_release_snapshots_are_hidden_without_payments_view(
    db, shop, tow_schedule, monkeypatch
) -> None:
    _, record = impounded(db, shop)
    set_storage_rate(db, shop.owner, daily_rate="25")
    stored_for(monkeypatch, 3)
    release(db, shop, record, unpaid_acknowledged=True)
    seen = impound_detail(db, shop.disp, impound_id=record.id)
    assert seen["released"]["storage_at_release"]["total_minor"] == 7500
    db.execute(
        text(
            "DELETE FROM role_permissions WHERE role_id IN (SELECT id FROM roles "
            "WHERE company_id = :c AND key = 'dispatcher') AND permission_id IN "
            "(SELECT id FROM permissions WHERE key = 'payments.view')"
        ),
        {"c": shop.company.id},
    )
    detail = impound_detail(db, shop.disp, impound_id=record.id)
    assert detail["storage"] is None
    for details in (detail["released"], *(e["details"] for e in detail["events"])):
        assert "storage_at_release" not in details
        assert "bill_at_release" not in details
    assert detail["released"]["released_to_name"] == "Pat Rivera"


def test_one_companys_rate_never_reaches_another(db, shop, tow_schedule) -> None:
    other = Shop(db, "b-towing")
    set_storage_rate(db, other.owner, daily_rate="80")
    _, record = impounded(db, shop)
    assert impound_detail(db, shop.owner, impound_id=record.id)["storage"] is None
    assert get_storage_rate(db, shop.owner) == {"daily_rate_minor": None}


def test_http_storage_rate(http, db, shop, tow_schedule, monkeypatch) -> None:
    other = Shop(db, "b-towing")
    owner = sign_in(db, shop.owner)
    assert owner.get("/storage-rate").json() == {"daily_rate_minor": None}
    saved = owner.put("/storage-rate", {"daily_rate": "40.00"})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"daily_rate_minor": 4000}
    assert owner.put("/storage-rate", {"daily_rate": "-1"}).status_code == 422
    assert owner.put("/storage-rate", {"daily_rate": "1", "extra": 1}).status_code == 422
    assert owner.put("/storage-rate", {"daily_rate": "1"}, csrf=False).status_code == 403
    # The company id in the path can't reach another company's setting.
    assert owner.other_company(other.company.id).put(
        "/storage-rate", {"daily_rate": "1"}
    ).status_code in (403, 404)
    assert sign_in(db, shop.disp).put("/storage-rate", {"daily_rate": "1"}).status_code == 403
    _, record = impounded(db, shop)
    stored_for(monkeypatch, 2)
    assert owner.get(f"/impounds/{record.id}").json()["storage"] == {
        "daily_rate_minor": 4000,
        "days": 2,
        "total_minor": 8000,
    }
    cleared = owner.put("/storage-rate", {"daily_rate": None})
    assert cleared.json() == {"daily_rate_minor": None}

# ruff: noqa: F811 - pytest fixtures are imported from tests.test_api
"""Member directory and public rate-sheet starting points over HTTP (real sessions)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from app.models import AuditEvent
from app.pricing_models import RateScheduleVersion
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture

EFFECTIVE = datetime(2026, 12, 8, 5, 0, tzinfo=UTC).isoformat()


# ------------------------------------------------------------------ members


def test_owner_lists_company_members_with_roles_and_driver_profiles(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.get("/members")
    assert response.status_code == 200, response.text
    rows = {row["email"]: row for row in response.json()}
    assert set(rows) == {
        "owner@a-towing.test", "disp@a-towing.test", "bill@a-towing.test",
        "dee@a-towing.test", "eli@a-towing.test",
    }
    assert rows["owner@a-towing.test"]["roles"] == ["owner"]
    assert rows["owner@a-towing.test"]["driver_id"] is None
    assert rows["dee@a-towing.test"]["driver_id"] == str(shop.drivers[0].id)
    assert all(row["status"] == "active" for row in rows.values())


def test_members_are_scoped_to_the_company(http, db, shop) -> None:
    other = Shop(db, "b-towing")
    owner = sign_in(db, shop.owner)
    emails = {row["email"] for row in owner.get("/members").json()}
    assert not any(email.endswith("@b-towing.test") for email in emails)
    # Asking for another company's members is refused, not answered.
    assert owner.other_company(other.company.id).get("/members").status_code in (403, 404)


def test_driver_cannot_list_members(http, db, shop) -> None:
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get("/members").status_code == 403


# ------------------------------------------------------------------ rate sheets


def test_rate_sheets_lists_only_public_starting_points(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.get("/rate-sheets")
    assert response.status_code == 200, response.text
    names = [row["name"] for row in response.json()]
    assert names == ["sample_starter"]  # big_jays is one company's own prices


def test_owner_drafts_first_schedule_from_public_sheet(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.post(
        "/rate-schedules/from-sheet", {"name": "sample_starter", "effective_from": EFFECTIVE}
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "draft" and body["schedule_key"] == "sample-starter"
    row = db.get(RateScheduleVersion, body["id"])
    assert row.company_id == shop.company.id
    drafted = db.scalars(
        select(AuditEvent).where(
            AuditEvent.company_id == shop.company.id,
            AuditEvent.action == "pricing.schedule_drafted",
        )
    ).all()
    assert len(drafted) == 1 and drafted[0].actor_user_id == shop.owner.user_id


def test_company_sheet_cannot_be_drafted_by_name(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.post(
        "/rate-schedules/from-sheet", {"name": "big_jays", "effective_from": EFFECTIVE}
    )
    assert response.status_code in (400, 422), response.text
    assert "not available" in response.json()["detail"]


def test_driver_cannot_draft_from_sheet(http, db, shop) -> None:
    driver = sign_in(db, shop.driver_ctx[0])
    response = driver.post(
        "/rate-schedules/from-sheet", {"name": "sample_starter", "effective_from": EFFECTIVE}
    )
    assert response.status_code == 403


def test_from_sheet_needs_csrf(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    response = owner.post(
        "/rate-schedules/from-sheet",
        {"name": "sample_starter", "effective_from": EFFECTIVE},
        csrf=False,
    )
    assert response.status_code == 403

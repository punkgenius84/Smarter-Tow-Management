"""Renaming the company (owner only, audited, tenant-scoped)."""

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.company_profile import CompanyProfileError, rename_company
from app.models import AuditEvent, Company
from tests.test_api import http, sign_in  # noqa: F401 - fixture
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def test_owner_renames_with_audit(db: Session, shop) -> None:
    old = shop.company.name
    rename_company(db, shop.owner, name="  Big Jay's   Towing and Auto ")
    db.refresh(shop.company)
    assert shop.company.name == "Big Jay's Towing and Auto"
    (row,) = db.scalars(select(AuditEvent).where(AuditEvent.action == "company.renamed"))
    assert row.details == {"old": old, "new": "Big Jay's Towing and Auto"}
    assert row.company_id == shop.company.id and row.actor_user_id == shop.owner.user_id
    rename_company(db, shop.owner, name="Big Jay's Towing and Auto")  # no change, no audit
    renamed = select(AuditEvent).where(AuditEvent.action == "company.renamed")
    assert len(list(db.scalars(renamed))) == 1


@pytest.mark.parametrize("name", ["", "   ", "x" * 161, "Visit https://evil.test", "Bad\x07name"])
def test_bad_names_refused(db: Session, shop, name) -> None:
    with pytest.raises(CompanyProfileError):
        rename_company(db, shop.owner, name=name)


def test_only_owner_can_rename(db: Session, shop) -> None:
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            rename_company(db, actor, name="Nope")


def test_route_renames_only_own_company(db: Session, shop, http) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    api = sign_in(db, shop.owner)
    response = api.patch("/profile", {"name": "Big Jay's Towing and Auto"})
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Big Jay's Towing and Auto"
    assert api.patch("/profile", {"name": "x"}, csrf=False).status_code == 403
    assert api.patch("/profile", {"name": ""}).status_code == 422
    cross = api.other_company(other.company.id).patch("/profile", {"name": "Hijacked"})
    assert cross.status_code in (403, 404)
    db.refresh(other.company)
    assert db.scalar(select(Company.name).where(Company.id == other.company.id)) != "Hijacked"
    names = api.client.get("/api/v1/auth/companies").json()
    assert any(c["name"] == "Big Jay's Towing and Auto" for c in names)

"""Renaming the company and its document branding (owner only, audited, tenant-scoped)."""

import base64
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import PermissionDenied
from app.company_profile import (
    CompanyProfileError,
    get_branding,
    logo_bytes,
    remove_logo,
    rename_company,
    set_logo,
    update_branding,
)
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


# ------------------------------------------------------------------ branding (issue #69)

def _image(fmt="PNG", size=(1200, 400), **save) -> str:
    out = BytesIO()
    mode, color = ("RGBA", (200, 160, 0, 255)) if fmt == "PNG" else ("RGB", (200, 160, 0))
    Image.new(mode, size, color).save(out, format=fmt, **save)
    return base64.b64encode(out.getvalue()).decode()


def test_owner_sets_contact_lines_with_audit(db: Session, shop) -> None:
    company = update_branding(db, shop.owner, changes={
        "phone": "(352) 555-0142", "email": " Dispatch@BigJays.example ",
        "address": " 9 Depot Rd \n\n Ocala, FL 34470 ", "website": "https://bigjays.example/",
    })
    assert company.brand_phone == "+13525550142"
    assert company.brand_email == "dispatch@bigjays.example"
    assert company.brand_address == "9 Depot Rd\nOcala, FL 34470"
    assert company.brand_website == "bigjays.example"
    (row,) = db.scalars(select(AuditEvent).where(AuditEvent.action == "company.branding_changed"))
    assert row.details["changes"]["brand_phone"] == {"old": None, "new": "+13525550142"}
    update_branding(db, shop.owner, changes={"phone": "352-555-0142"})  # same value: no audit
    assert len(list(db.scalars(select(AuditEvent).where(
        AuditEvent.action == "company.branding_changed")))) == 1
    cleared = update_branding(db, shop.owner, changes={"website": "", "email": None})
    assert cleared.brand_website is None and cleared.brand_email is None
    assert cleared.brand_phone == "+13525550142"  # untouched


@pytest.mark.parametrize("changes", [
    {"phone": "call us"}, {"email": "nope"}, {"website": "javascript:alert(1)"},
    {"website": "<b>x.com"}, {"address": "x" * 301}, {"fax": "1"}, {"phone": 5},
])
def test_bad_branding_refused(db: Session, shop, changes) -> None:
    with pytest.raises(CompanyProfileError):
        update_branding(db, shop.owner, changes=changes)


def test_only_owner_changes_branding_but_everyone_reads_it(db: Session, shop) -> None:
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied):
            update_branding(db, actor, changes={"phone": "3525550142"})
        with pytest.raises(PermissionDenied):
            set_logo(db, actor, data_base64=_image(), content_type="image/png")
        assert get_branding(db, actor)["name"] == shop.company.name


def test_logo_is_re_encoded_small_and_without_metadata(db: Session, shop) -> None:
    exif = Image.Exif()
    exif[0x010F] = "SecretCam"
    company = set_logo(db, shop.owner, data_base64=_image("JPEG", (3000, 1000), exif=exif),
                       content_type="image/jpeg")
    stored = Image.open(BytesIO(company.logo_png))
    assert stored.format == "PNG" and max(stored.size) == 600 and not stored.getexif()
    assert b"SecretCam" not in company.logo_png
    assert len(company.logo_sha256) == 64
    assert get_branding(db, shop.owner)["logo_sha256"] == company.logo_sha256
    remove_logo(db, shop.owner)
    assert logo_bytes(db, shop.owner) is None
    actions = [r.action for r in db.scalars(select(AuditEvent).where(
        AuditEvent.action.like("company.logo%")))]
    assert actions == ["company.logo_changed", "company.logo_removed"]


@pytest.mark.parametrize(("data", "kind"), [
    (base64.b64encode(b"<svg onload=alert(1)>").decode(), "image/svg+xml"),
    (base64.b64encode(b"GIF89a....").decode(), "image/png"),
    ("not base64!", "image/png"),
    (None, "image/png"),
])
def test_bad_logos_refused(db: Session, shop, data, kind) -> None:
    with pytest.raises(CompanyProfileError):
        set_logo(db, shop.owner, data_base64=data, content_type=kind)


def test_a_mislabelled_or_tiny_logo_is_refused(db: Session, shop) -> None:
    with pytest.raises(CompanyProfileError, match="claims"):
        set_logo(db, shop.owner, data_base64=_image("PNG"), content_type="image/jpeg")
    with pytest.raises(CompanyProfileError, match="16 pixels"):
        set_logo(db, shop.owner, data_base64=_image("PNG", (8, 8)), content_type="image/png")


def test_branding_never_crosses_companies(db: Session, shop, http) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    update_branding(db, other.owner, changes={"phone": "3525550199"})
    set_logo(db, other.owner, data_base64=_image(), content_type="image/png")
    api = sign_in(db, shop.owner)
    mine = api.get("/branding").json()
    assert mine["phone"] is None and mine["logo_sha256"] is None
    assert api.get("/branding/logo").status_code == 404
    assert api.other_company(other.company.id).get("/branding").status_code in (403, 404)
    assert api.other_company(other.company.id).get("/branding/logo").status_code in (403, 404)
    cross = api.other_company(other.company.id).patch("/branding", {"changes": {"phone": None}})
    assert cross.status_code in (403, 404)
    assert get_branding(db, other.owner)["phone"] == "+13525550199"


def test_branding_routes(db: Session, shop, http) -> None:  # noqa: F811
    api = sign_in(db, shop.owner)
    changed = api.patch("/branding", {"changes": {"phone": "352 555 0142"}})
    assert changed.status_code == 200, changed.text
    assert changed.json()["phone"] == "+13525550142"
    assert api.patch("/branding", {"changes": {"phone": "x"}}).status_code == 422
    assert api.patch("/branding", {"changes": {}}, csrf=False).status_code == 403
    put = api.put("/branding/logo", {"content_type": "image/png", "data_base64": _image()})
    assert put.status_code == 200, put.text
    served = api.get("/branding/logo")
    assert served.status_code == 200 and served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in served.headers["content-security-policy"]
    driver = sign_in(db, shop.driver_ctx[0])
    assert driver.get("/branding/logo").status_code == 200  # printed on their paperwork too
    removed = api.client.delete(api.base + "/branding/logo", headers=api._headers(True))
    assert removed.status_code == 200 and removed.json()["logo_sha256"] is None

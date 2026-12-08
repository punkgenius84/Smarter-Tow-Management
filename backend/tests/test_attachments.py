# ruff: noqa: F811 - pytest fixtures are imported from tests.test_api
"""Job photos and signatures: who may add/read, content validation, append-only, HTTP."""

from __future__ import annotations

import base64
import hashlib
from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.assignments import assign_job
from app.attachments import (
    AttachmentNotFound,
    add_attachment,
    decode_image,
    get_attachment,
    list_attachments,
    sanitize_image,
)
from app.authz import PermissionDenied
from app.field_models import JobAttachment
from app.jobs import JobError, JobNotFound
from app.models import AuditEvent
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import KNOWN_CAR, Shop, catalog  # noqa: F401 - fixture


def _image(fmt: str, size=(32, 24), **save) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, format=fmt, **save)
    return out.getvalue()


def _jpeg_with_gps() -> bytes:
    exif = Image.Exif()
    exif[0x010F] = "SecretPhoneMaker"  # Make
    exif[0x8825] = {1: "N", 2: (29.0, 11.0, 13.2), 3: "W", 4: (82.0, 8.0, 24.0)}  # GPS IFD
    return _image("JPEG", exif=exif.tobytes())


JPEG = _image("JPEG")
PNG = _image("PNG")
WEBP = _image("WEBP")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def assigned_tow(db, shop):
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    return job


def photo(db, actor, job, data=JPEG, content_type="image/jpeg", **kw):
    return add_attachment(db, actor, job_id=job.id, kind="photo", content_type=content_type,
                          data_base64=b64(data), **kw)


# ------------------------------------------------------------------ validation


@pytest.mark.parametrize("data, content_type", [(JPEG, "image/jpeg"), (PNG, "image/png"),
                                                (WEBP, "image/webp")])
def test_accepts_real_image_signatures(data, content_type) -> None:
    assert decode_image(b64(data), content_type) == data


@pytest.mark.parametrize(
    "data, content_type, message",
    [
        (JPEG, "image/png", "isn't the image type"),
        (b"<svg onload=alert(1)>", "image/svg+xml", "Only JPEG"),
        (b"<html>", "image/jpeg", "isn't the image type"),
        (b"", "image/jpeg", "at most"),
    ],
)
def test_rejects_wrong_or_dangerous_content(data, content_type, message) -> None:
    with pytest.raises(JobError, match=message):
        decode_image(b64(data), content_type)


def test_rejects_bad_base64_and_oversize() -> None:
    with pytest.raises(JobError, match="base64"):
        decode_image("not base64!!", "image/jpeg")
    with pytest.raises(JobError, match="at most"):
        decode_image("A" * (12 * 1024 * 1024), "image/jpeg")


# ------------------------------------------------------------------ who may add and read


def test_assigned_driver_adds_photo_and_signature_with_audit(db, shop) -> None:
    job = assigned_tow(db, shop)
    driver = shop.driver_ctx[0]
    row = photo(db, driver, job, caption=" front bumper scratch ")
    assert row.caption == "front bumper scratch" and row.job_status == job.status
    stored = get_attachment(db, driver, job_id=job.id, attachment_id=row.id).data
    assert row.sha256 == hashlib.sha256(stored).hexdigest() and row.byte_size == len(stored)
    assert row.content_type == "image/jpeg"
    sig = add_attachment(db, driver, job_id=job.id, kind="signature", content_type="image/png",
                         data_base64=b64(PNG), signer_name="Jordan Demo")
    assert sig.signer_name == "Jordan Demo"
    audit = db.scalars(select(AuditEvent.action).where(AuditEvent.target_id == str(job.id))).all()
    assert {"job.photo_added", "job.signature_added"} <= set(audit)
    assert [a.id for a in list_attachments(db, shop.disp, job_id=job.id)] == [row.id, sig.id]


def test_signature_needs_a_signer_name(db, shop) -> None:
    job = assigned_tow(db, shop)
    with pytest.raises(JobError, match="Signer name"):
        add_attachment(db, shop.driver_ctx[0], job_id=job.id, kind="signature",
                       content_type="image/png", data_base64=b64(PNG))


def test_other_driver_cannot_add_or_read(db, shop) -> None:
    job = assigned_tow(db, shop)
    other = shop.driver_ctx[1]
    with pytest.raises(JobNotFound):
        photo(db, other, job)
    row = photo(db, shop.driver_ctx[0], job)
    with pytest.raises(JobNotFound):
        get_attachment(db, other, job_id=job.id, attachment_id=row.id)


def test_billing_cannot_add_but_dispatcher_can(db, shop) -> None:
    job = assigned_tow(db, shop)
    with pytest.raises(PermissionDenied):
        photo(db, shop.billing, job)
    assert photo(db, shop.disp, job).uploaded_by_user_id == shop.disp.user_id


def test_attachments_are_company_scoped(db, shop) -> None:
    other = Shop(db, "b-towing")
    job = assigned_tow(db, shop)
    row = photo(db, shop.disp, job)
    with pytest.raises(JobNotFound):
        list_attachments(db, other.disp, job_id=job.id)
    their_job = assigned_tow(db, other)
    with pytest.raises(AttachmentNotFound):
        get_attachment(db, other.disp, job_id=their_job.id, attachment_id=row.id)


def test_attachments_are_append_only(db, shop) -> None:
    job = assigned_tow(db, shop)
    row = photo(db, shop.disp, job)
    for statement in ("UPDATE job_attachments SET caption = 'x' WHERE id = :i",
                      "DELETE FROM job_attachments WHERE id = :i"):
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(text(statement), {"i": row.id})
    assert db.get(JobAttachment, row.id) is not None


# ------------------------------------------------------------------ HTTP


def test_http_upload_list_and_download_with_safe_headers(http, db, shop) -> None:
    job = assigned_tow(db, shop)
    driver = sign_in(db, shop.driver_ctx[0])
    created = driver.post(f"/jobs/{job.id}/attachments", {
        "kind": "photo", "content_type": "image/jpeg", "data_base64": b64(JPEG),
        "caption": "pickup",
    })
    assert created.status_code == 201, created.text
    assert "data" not in created.json() and "data_base64" not in created.json()
    listed = driver.get(f"/jobs/{job.id}/attachments")
    assert [row["id"] for row in listed.json()] == [created.json()["id"]]
    content = driver.get(f"/jobs/{job.id}/attachments/{created.json()['id']}/content")
    assert content.status_code == 200 and content.content[:3] == b"\xff\xd8\xff"
    assert Image.open(BytesIO(content.content)).size == (32, 24)
    assert content.headers["content-type"] == "image/jpeg"
    assert content.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in content.headers["cache-control"]
    assert "sandbox" in content.headers["content-security-policy"]


def test_http_upload_needs_csrf_and_rejects_svg(http, db, shop) -> None:
    job = assigned_tow(db, shop)
    disp = sign_in(db, shop.disp)
    body = {"kind": "photo", "content_type": "image/jpeg", "data_base64": b64(JPEG)}
    assert disp.post(f"/jobs/{job.id}/attachments", body, csrf=False).status_code == 403
    svg = {"kind": "photo", "content_type": "image/svg+xml", "data_base64": b64(b"<svg/>")}
    assert disp.post(f"/jobs/{job.id}/attachments", svg).status_code == 422


# ------------------------------------------------------------------ server-side sanitizing


def test_exif_and_gps_are_removed_server_side(db, shop) -> None:
    original = _jpeg_with_gps()
    assert b"SecretPhoneMaker" in original and Image.open(BytesIO(original)).getexif()
    job = assigned_tow(db, shop)
    row = photo(db, shop.driver_ctx[0], job, data=original)
    stored = get_attachment(db, shop.disp, job_id=job.id, attachment_id=row.id).data
    assert b"SecretPhoneMaker" not in stored and b"Exif" not in stored
    reopened = Image.open(BytesIO(stored))
    assert not reopened.getexif() and reopened.format == "JPEG"
    assert row.sha256 == hashlib.sha256(stored).hexdigest()


def test_http_upload_of_exif_photo_is_served_clean(http, db, shop) -> None:
    job = assigned_tow(db, shop)
    driver = sign_in(db, shop.driver_ctx[0])
    created = driver.post(f"/jobs/{job.id}/attachments", {
        "kind": "photo", "content_type": "image/jpeg", "data_base64": b64(_jpeg_with_gps()),
    })
    assert created.status_code == 201, created.text
    content = driver.get(f"/jobs/{job.id}/attachments/{created.json()['id']}/content").content
    assert b"SecretPhoneMaker" not in content and not Image.open(BytesIO(content)).getexif()


def test_signatures_are_reencoded_as_png_and_photos_as_jpeg() -> None:
    clean, kind_type = sanitize_image(WEBP, "image/webp", kind="photo")
    assert kind_type == "image/jpeg" and clean[:3] == b"\xff\xd8\xff"
    clean, kind_type = sanitize_image(JPEG, "image/jpeg", kind="signature")
    assert kind_type == "image/png" and clean[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize(
    "data, content_type",
    [
        (b"\xff\xd8\xff\xe0" + b"\x00" * 60, "image/jpeg"),  # right magic, not an image
        (_image("PNG")[:40], "image/png"),  # truncated
        (b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 60, "image/webp"),
    ],
)
def test_malformed_images_are_rejected(data, content_type) -> None:
    with pytest.raises(JobError, match="couldn't be read|isn't the image type"):
        sanitize_image(data, content_type, kind="photo")


def test_excessive_dimensions_are_rejected_before_decoding() -> None:
    wide = _image("PNG", size=(9000, 1))
    with pytest.raises(JobError, match="pixels on a side"):
        sanitize_image(wide, "image/png", kind="photo")
    out = BytesIO()
    Image.new("1", (7000, 7000)).save(out, format="PNG")  # 49 MP, tiny file
    with pytest.raises(JobError, match="megapixels"):
        sanitize_image(out.getvalue(), "image/png", kind="photo")

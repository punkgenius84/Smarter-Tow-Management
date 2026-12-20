"""The company's own profile: its name (the app's top left) and the branding on printed documents.

Owner-level (``company.settings.manage``). Each change is audited with the old and new
value. The slug and time zone aren't edited here: the slug is a stable identifier and a
time-zone change moves rate windows, so it needs its own reviewed flow.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
from io import BytesIO

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.attachments import _PIL_FORMATS, _SIGNATURES, MAX_PIXELS
from app.authz import require_permission
from app.dispatch_validation import InvalidValue, normalize_email, normalize_phone
from app.errors import NotFound
from app.models import AuditEvent, Company
from app.payments import PaymentError, _amount_minor
from app.tenant import TenantContext

COMPANY_SETTINGS_MANAGE = "company.settings.manage"
NAME_MAX = 160


class CompanyProfileError(ValueError):
    """The change isn't valid (422)."""


def rename_company(db: Session, actor: TenantContext, *, name: str) -> Company:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    cleaned = " ".join((name or "").split())
    if not cleaned or len(cleaned) > NAME_MAX:
        raise CompanyProfileError(f"Company name is required (at most {NAME_MAX} characters).")
    if any(ord(ch) < 32 for ch in cleaned) or "://" in cleaned:
        raise CompanyProfileError("Company name can't contain links or control characters.")
    company = db.scalar(select(Company).where(Company.id == actor.company_id).with_for_update())
    if company is None:  # pragma: no cover - TenantContext guarantees the company
        raise NotFound("Company not found.")
    if company.name != cleaned:
        old = company.name
        company.name = cleaned
        db.add(
            AuditEvent(
                company_id=company.id,
                actor_user_id=actor.user_id,
                action="company.renamed",
                target_type="company",
                target_id=str(company.id),
                details={"old": old, "new": cleaned},
            )
        )
        db.flush()
    return company


# ------------------------------------------------------------------ branding (issue #69)

LOGO_MAX_UPLOAD_BYTES = 2 * 1024 * 1024
LOGO_MAX_STORED_BYTES = 512 * 1024  # matches ck_companies_logo_size
LOGO_MAX_EDGE = 600
ADDRESS_MAX = 300
WEBSITE_MAX = 200
_BRAND_FIELDS = ("brand_phone", "brand_email", "brand_address", "brand_website")


def branding(company: Company) -> dict:
    """What a printed document shows for this company. Never another company's row."""
    return {
        "company_id": company.id,
        "name": company.name,
        "phone": company.brand_phone,
        "email": company.brand_email,
        "address": company.brand_address,
        "website": company.brand_website,
        "logo_sha256": company.logo_sha256,
    }


def _own_company(db: Session, actor: TenantContext, *, lock: bool = False) -> Company:
    query = select(Company).where(Company.id == actor.company_id)
    company = db.scalar(query.with_for_update() if lock else query)
    if company is None:  # pragma: no cover - TenantContext guarantees the company
        raise NotFound("Company not found.")
    return company


def get_branding(db: Session, actor: TenantContext) -> dict:
    """Any member may read it: it's what their company prints on its own documents."""
    return branding(_own_company(db, actor))


def _plain(value: object, field: str, max_len: int, *, lines: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CompanyProfileError(f"{field} must be text.")
    if lines:
        parts = [" ".join(line.split()) for line in value.replace("\r", "").split("\n")]
        cleaned = "\n".join(part for part in parts if part)
    else:
        cleaned = " ".join(value.split())
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise CompanyProfileError(f"{field} must be at most {max_len} characters.")
    if any(ord(ch) < 32 and ch != "\n" for ch in cleaned):
        raise CompanyProfileError(f"{field} can't contain control characters.")
    return cleaned


def _website(value: object) -> str | None:
    cleaned = _plain(value, "Website", WEBSITE_MAX)
    if cleaned is None:
        return None
    bare = cleaned.removeprefix("https://").removeprefix("http://").rstrip("/")
    if not bare or " " in bare or "@" in bare or "." not in bare.split("/")[0] \
            or any(ch in bare for ch in "<>\"'`\\"):
        raise CompanyProfileError("Website must look like example.com.")
    return bare


def update_branding(db: Session, actor: TenantContext, *, changes: dict) -> Company:
    """Set or clear the contact lines printed on documents. Owner-level; audited."""
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    unknown = set(changes) - {"phone", "email", "address", "website"}
    if unknown:
        raise CompanyProfileError(f"Unknown branding fields: {', '.join(sorted(unknown))}.")
    new: dict[str, str | None] = {}
    try:
        if "phone" in changes:
            raw = _plain(changes["phone"], "Phone", 40)
            new["brand_phone"] = normalize_phone(raw) if raw else None
        if "email" in changes:
            raw = _plain(changes["email"], "Email", 254)
            new["brand_email"] = normalize_email(raw) if raw else None
    except InvalidValue as exc:
        raise CompanyProfileError(str(exc)) from exc
    if "address" in changes:
        new["brand_address"] = _plain(changes["address"], "Address", ADDRESS_MAX, lines=True)
    if "website" in changes:
        new["brand_website"] = _website(changes["website"])
    company = _own_company(db, actor, lock=True)
    diff = {f: {"old": getattr(company, f), "new": v} for f, v in new.items()
            if getattr(company, f) != v}
    if diff:
        for field, values in diff.items():
            setattr(company, field, values["new"])
        db.add(AuditEvent(company_id=company.id, actor_user_id=actor.user_id,
                          action="company.branding_changed", target_type="company",
                          target_id=str(company.id), details={"changes": diff}))
        db.flush()
    return company


# ----------------------------------------------------------------- impound storage rate
# The owner's own per-day storage charge (owner request 2026-12-20). The release screen
# shows rate x days stored; it is never added to an invoice, and no legal limit is built
# in: the owner sets the number. The cap matches ck_companies_impound_daily_rate and only
# guards against a typo.

MAX_DAILY_RATE_MINOR = 1_000_000


def storage_rate(company: Company) -> dict:
    return {"daily_rate_minor": company.impound_daily_rate_minor}


def get_storage_rate(db: Session, actor: TenantContext) -> dict:
    """Owner-level, like changing it: other roles see it on the release screen instead."""
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    return storage_rate(_own_company(db, actor))


def set_storage_rate(db: Session, actor: TenantContext, *, daily_rate: object) -> Company:
    """Set the per-day rate from dollar text such as "35.00", or clear it with None or "".

    Owner-level; audited with the old and new value in cents.
    """
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    if daily_rate is None or (isinstance(daily_rate, str) and not daily_rate.strip()):
        new = None
    else:
        try:
            new = _amount_minor(daily_rate)
        except PaymentError as exc:
            raise CompanyProfileError(f"Daily storage rate: {exc}") from exc
        if new > MAX_DAILY_RATE_MINOR:
            raise CompanyProfileError("Daily storage rate can be at most $10,000.00.")
    company = _own_company(db, actor, lock=True)
    old = company.impound_daily_rate_minor
    if old != new:
        company.impound_daily_rate_minor = new
        db.add(AuditEvent(company_id=company.id, actor_user_id=actor.user_id,
                          action="company.storage_rate_changed", target_type="company",
                          target_id=str(company.id),
                          details={"daily_rate_minor": {"old": old, "new": new}}))
        db.flush()
    return company


def _clean_logo(data: bytes, content_type: str) -> bytes:
    """Re-encode as PNG without metadata, at most LOGO_MAX_EDGE on a side."""
    if content_type not in _SIGNATURES:
        raise CompanyProfileError("The logo must be a PNG, JPEG or WebP image.")
    if not data or len(data) > LOGO_MAX_UPLOAD_BYTES:
        raise CompanyProfileError("The logo must be at most 2 MB.")
    if not _SIGNATURES[content_type](data):
        raise CompanyProfileError("The file isn't the image type it claims to be.")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.format != _PIL_FORMATS[content_type]:
                raise CompanyProfileError("The file isn't the image type it claims to be.")
            width, height = image.size
            if width < 16 or height < 16 or width * height > MAX_PIXELS:
                raise CompanyProfileError("The logo must be at least 16 pixels on a side.")
            image.load()
            clean = image.convert("RGBA")
            clean.thumbnail((LOGO_MAX_EDGE, LOGO_MAX_EDGE))
            out = BytesIO()
            clean.save(out, format="PNG", optimize=True)
    except CompanyProfileError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise CompanyProfileError("The logo image couldn't be read.") from exc
    stored = out.getvalue()
    if len(stored) > LOGO_MAX_STORED_BYTES:
        raise CompanyProfileError("The logo is too detailed to store; try a simpler image.")
    return stored


def set_logo(db: Session, actor: TenantContext, *, data_base64: str, content_type: str) -> Company:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    if not isinstance(data_base64, str) or len(data_base64) > (LOGO_MAX_UPLOAD_BYTES * 4) // 3 + 8:
        raise CompanyProfileError("The logo must be at most 2 MB.")
    try:
        raw = base64.b64decode(data_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CompanyProfileError("The logo data isn't valid base64.") from exc
    stored = _clean_logo(raw, content_type)
    digest = hashlib.sha256(stored).hexdigest()
    company = _own_company(db, actor, lock=True)
    old = company.logo_sha256
    company.logo_png, company.logo_sha256 = stored, digest
    db.add(AuditEvent(company_id=company.id, actor_user_id=actor.user_id,
                      action="company.logo_changed", target_type="company",
                      target_id=str(company.id), details={"old": old, "new": digest}))
    db.flush()
    return company


def remove_logo(db: Session, actor: TenantContext) -> Company:
    require_permission(db, actor, COMPANY_SETTINGS_MANAGE)
    company = _own_company(db, actor, lock=True)
    if company.logo_sha256 is not None:
        old = company.logo_sha256
        company.logo_png, company.logo_sha256 = None, None
        db.add(AuditEvent(company_id=company.id, actor_user_id=actor.user_id,
                          action="company.logo_removed", target_type="company",
                          target_id=str(company.id), details={"old": old}))
        db.flush()
    return company


def logo_bytes(db: Session, actor: TenantContext) -> bytes | None:
    company = db.scalar(select(Company).where(Company.id == actor.company_id))
    return company.logo_png if company is not None else None

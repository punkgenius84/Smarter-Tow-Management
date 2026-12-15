"""The company's own profile: the name shown in the app's top left (and later on invoices).

Owner-level (``company.settings.manage``). Each change is audited with the old and new
value. The slug and time zone aren't edited here: the slug is a stable identifier and a
time-zone change moves rate windows, so it needs its own reviewed flow.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.authz import require_permission
from app.errors import NotFound
from app.models import AuditEvent, Company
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

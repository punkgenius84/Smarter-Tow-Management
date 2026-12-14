"""Price-change approval with a personal manager/owner PIN (owner requirement, 2026-11-29).

Protected operations take a ``PinApproval`` (approver + PIN) **inline**, and the server
verifies it in that same call: publishing a rate schedule (when any rate edit goes live)
and applying an invoice discount. The approval therefore covers exactly that one change:
there's no token to replay, nothing unlocks other changes, and a direct service or API
call can't skip it. Job-level price overrides will use the same gate when they exist.

- Each member with ``pricing.price_change.approve`` sets their own 6-digit PIN
  (``set_approval_pin``, with their account password). Trivial PINs are refused. Only an
  Argon2 hash is stored (``pwdlib``, the account-password hasher), and PINs are never
  logged.
- The approver must be an active member of the same company and hold the permission **at
  the moment of approval**. Removing the role, or revoking the PIN
  (``revoke_approval_pin``, ``company.members.manage``), takes effect immediately.
- Throttled per approver in ``auth_rate_limits`` on a separately committed connection, so a
  rejected change still counts. Attempts are reserved before hashing, so a parallel burst
  can't exceed the budget. 5 failures in 15 minutes locks the approver until the window
  ends. Every failure, whatever the cause, is the same generic ``PriceApprovalFailed``.
- The requester and approver can be the same person only when that person holds the
  approve permission, and they still enter their own PIN.

Not built here, because the app has no email/SMS provider yet (launch work): emailed or
texted one-time recovery codes, and notifying the account holder of PIN changes. Until
then, a PIN is reset by setting a new one with the account password, or by an owner/admin
revoking it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import rate_limits, reauth
from app.auth import HASH_SEMAPHORE, _rate_limit_key, password_hash
from app.authz import PermissionDenied, effective_permissions, require_permission
from app.jobs import JobError, _audit, _text, _uuid
from app.models import (
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Permission,
    User,
    role_permissions,
)
from app.pricing_models import PriceApprovalPin
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

APPROVE = "pricing.price_change.approve"
MEMBERS_MANAGE = "company.members.manage"
MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
# Re-entering your account password (to set a PIN) has its own budget: see ``app.reauth``.
PASSWORD_MAX_FAILURES = reauth.MAX_FAILURES
_PIN = re.compile(r"^[0-9]{6}$")
_TRIVIAL = frozenset(
    {d * 6 for d in "0123456789"}
    | {
        "123456",
        "234567",
        "345678",
        "456789",
        "012345",
        "654321",
        "543210",
        "987654",
        "876543",
        "765432",
    }
)
DUMMY_PIN_HASH = password_hash.hash("constant-invalid-pin-verification-secret")


class PriceApprovalFailed(PermissionDenied):
    """Generic: wrong PIN, unknown approver, no permission, no PIN, or locked out."""

    def __init__(self) -> None:
        super().__init__("Price approval failed. Check the approver and PIN, or try later.")


@dataclass(frozen=True)
class PinApproval:
    """Who approves this one change, and their PIN (never stored or logged)."""

    approver_user_id: UUID
    pin: str

    def __repr__(self) -> str:  # keep the PIN out of logs and tracebacks
        return f"PinApproval(approver_user_id={self.approver_user_id!r}, pin='******')"


def _hash_check(pin: str, stored: str | None) -> bool:
    if not HASH_SEMAPHORE.acquire(timeout=5):
        raise PriceApprovalFailed()
    try:
        return password_hash.verify(pin, stored or DUMMY_PIN_HASH) and stored is not None
    finally:
        HASH_SEMAPHORE.release()


def _membership(db: Session, actor: TenantContext) -> CompanyMembership:
    return db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.company_id == actor.company_id,
            CompanyMembership.user_id == actor.user_id,
        )
    )


# ------------------------------------------------------------------ setting a PIN


def set_approval_pin(db: Session, actor: TenantContext, *, pin: str, current_password: str) -> None:
    """Set or change your own price-approval PIN (requires your account password)."""
    require_permission(db, actor, APPROVE)
    if not isinstance(pin, str) or not _PIN.match(pin):
        raise JobError("The PIN must be exactly 6 digits.")
    if pin in _TRIVIAL:
        raise JobError("Choose a less guessable PIN (no repeated or sequential digits).")
    # Without a budget this would be an unlimited password oracle for anyone holding a
    # session (and Argon2 work on demand); ``reauth`` reserves before hashing.
    if not reauth.password_ok(db, actor.user_id, current_password):
        raise PermissionDenied("Your account password is required to set a PIN.")
    membership = _membership(db, actor)
    row = db.scalar(
        select(PriceApprovalPin)
        .where(PriceApprovalPin.membership_id == membership.id)
        .with_for_update()
    )
    hashed = password_hash.hash(pin)
    if row is None:
        db.add(
            PriceApprovalPin(
                company_id=actor.company_id, membership_id=membership.id, pin_hash=hashed
            )
        )
        action = "pricing.approval_pin_set"
    else:
        row.pin_hash, row.set_at = hashed, func.now()
        action = "pricing.approval_pin_changed"
    _audit(db, actor, action, "company_membership", membership.id)
    db.flush()


def revoke_approval_pin(
    db: Session, actor: TenantContext, *, membership_id: UUID, reason: str
) -> None:
    """Remove a member's PIN at once (owner/admin). They set a new one with their password."""
    require_permission(db, actor, MEMBERS_MANAGE)
    mid = _uuid(membership_id, "membership_id")
    cleaned = _text(reason, "reason", max_len=500, required=True)
    removed = db.execute(
        delete(PriceApprovalPin).where(
            PriceApprovalPin.company_id == actor.company_id,
            PriceApprovalPin.membership_id == mid,
        )
    ).rowcount
    if not removed:
        raise JobError("That member has no price-approval PIN in this company.")
    _audit(db, actor, "pricing.approval_pin_revoked", "company_membership", mid, reason=cleaned)
    db.flush()


# ------------------------------------------------------------------ throttling


def _limit_key(company_id: UUID, user_id: UUID) -> str:
    return _rate_limit_key(f"price-approval:{company_id}:{user_id}")


def _reserve(db: Session, key: str) -> None:
    """Reserve one attempt before hashing (shared limiter, its own committed connection)."""
    try:
        rate_limits.reserve_failure(
            db, key, max_failures=MAX_FAILURES, window_seconds=WINDOW_SECONDS
        )
    except rate_limits.RateLimited:
        raise PriceApprovalFailed() from None  # a lockout looks like any other failure


def _finish(db: Session, key: str, *, ok: bool) -> None:
    rate_limits.finish_failure(db, key, ok=ok)


# ------------------------------------------------------------------ verifying


def verify_approval(db: Session, actor: TenantContext, approval: Any) -> TenantContext:
    """Check an inline PIN approval for one operation; return the approver's context.

    The caller records the operation, requester and approver in its own audit event.

    Raises the generic ``PriceApprovalFailed`` on any failure, with the attempt counted.
    """
    if not isinstance(approval, PinApproval):
        raise PriceApprovalFailed()
    try:
        approver_id = UUID(str(approval.approver_user_id))
    except ValueError as exc:
        raise PriceApprovalFailed() from exc
    key = _limit_key(actor.company_id, approver_id)
    _reserve(db, key)
    ok = False
    try:
        try:
            approver = load_active_membership(db, user_id=approver_id, company_id=actor.company_id)
        except TenantAccessDenied:
            approver = None
        stored = None
        if approver is not None and APPROVE in effective_permissions(db, approver):
            row = db.scalar(
                select(PriceApprovalPin).where(
                    PriceApprovalPin.company_id == actor.company_id,
                    PriceApprovalPin.membership_id == _membership(db, approver).id,
                )
            )
            stored = row.pin_hash if row else None
        pin = approval.pin if isinstance(approval.pin, str) else ""
        ok = _hash_check(pin, stored) and approver is not None
    finally:
        _finish(db, key, ok=ok)
    if not ok:
        raise PriceApprovalFailed()
    return approver



# ------------------------------------------------------------------ approver picker

INVOICE_ISSUE = "pricing.invoice.issue"


@dataclass(frozen=True)
class ApproverRow:
    user_id: UUID
    display_name: str
    has_pin: bool


def list_approvers(db: Session, actor: TenantContext) -> list[ApproverRow]:
    """Active members who may approve a price change, for the approver picker.

    Needs ``pricing.invoice.issue`` or the approve permission. Company-scoped. Shows whether
    a PIN is set (so the picker can say "no PIN yet"); never the PIN or its hash. The
    approval itself is still checked in full by ``verify_approval`` on the protected call.
    """
    granted = effective_permissions(db, actor)
    if INVOICE_ISSUE not in granted and APPROVE not in granted:
        raise PermissionDenied(f"Missing permission {INVOICE_ISSUE}.")
    rows = db.execute(
        select(CompanyMembership.id, User.id, User.display_name)
        .join(User, User.id == CompanyMembership.user_id)
        .join(MembershipRole, MembershipRole.membership_id == CompanyMembership.id)
        .join(role_permissions, role_permissions.c.role_id == MembershipRole.role_id)
        .join(Permission, Permission.id == role_permissions.c.permission_id)
        .where(
            CompanyMembership.company_id == actor.company_id,
            MembershipRole.company_id == actor.company_id,
            CompanyMembership.status == MembershipStatus.ACTIVE.value,
            User.is_active.is_(True),
            Permission.key == APPROVE,
        )
        .distinct()
        .order_by(User.display_name, User.id)
    ).all()
    with_pin = set(
        db.scalars(
            select(PriceApprovalPin.membership_id).where(
                PriceApprovalPin.company_id == actor.company_id
            )
        )
    )
    return [
        ApproverRow(user_id=user_id, display_name=name, has_pin=membership_id in with_pin)
        for membership_id, user_id, name in rows
    ]

__all__ = [
    "APPROVE",
    "PinApproval",
    "list_approvers",
    "PriceApprovalFailed",
    "revoke_approval_pin",
    "set_approval_pin",
    "verify_approval",
]

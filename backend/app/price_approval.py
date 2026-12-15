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

Email (docs/EMAIL_RECOVERY_PLAN.md §3, Phase B): when the server can send mail, setting
or changing a PIN needs **both** the account password **and** a one-time 8-digit code
emailed to the member's **verified** address (``request_pin_code``). The code is stored
only as a keyed HMAC, is bound to the user and the membership, lasts 10 minutes, allows 5
tries, and is consumed under a row lock so two parallel uses can't both succeed. Every PIN
set, change and owner revocation queues a security notice to the holder. When mail is
off (no provider configured) the code can't be sent, so the password alone still sets a
PIN, as before; the audit row records which way it was set (``via``).
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import rate_limits, reauth
from app.account_models import AccountToken, TokenPurpose
from app.account_tokens import code_hash, issue, new_pin_code
from app.auth import HASH_SEMAPHORE, _rate_limit_key, password_hash
from app.authz import PermissionDenied, effective_permissions, require_permission
from app.jobs import JobError, _audit, _text, _uuid
from app.mail import get_mailer
from app.models import (
    Company,
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Permission,
    User,
    role_permissions,
)
from app.notifications import queue_notice
from app.pricing_models import PriceApprovalPin
from app.tenant import TenantAccessDenied, TenantContext, load_active_membership

APPROVE = "pricing.price_change.approve"
MEMBERS_MANAGE = "company.members.manage"
MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
# Re-entering your account password (to set a PIN) has its own budget: see ``app.reauth``.
PASSWORD_MAX_FAILURES = reauth.MAX_FAILURES
_PIN = re.compile(r"^[0-9]{6}$")
CODE_TTL = timedelta(minutes=10)
CODE_MAX_ATTEMPTS = 5
CODE_REQUESTS_PER_HOUR = 3


class PinCodeRejected(PermissionDenied):
    """The emailed code was wrong, used or expired. The try is already counted."""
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


def pin_code_required() -> bool:
    """Whether setting a PIN needs an emailed code: yes whenever this server can send mail."""
    return get_mailer().enabled


def _notice_facts(db: Session, actor: TenantContext) -> dict[str, str]:
    now = db.scalar(select(func.now()))
    name = db.scalar(select(Company.name).where(Company.id == actor.company_id))
    return {"at": now.isoformat(), "company": name or "your company"}


def request_pin_code(db: Session, actor: TenantContext) -> tuple[str, str, str]:
    """Issue a PIN code for the actor's own membership; return ``(email, code, hash)``.

    The caller commits and then sends the code (``app.pin_recovery``). An older unused
    code for this membership stops working.
    """
    require_permission(db, actor, APPROVE)
    if not pin_code_required():
        raise JobError("Email isn't set up on this server yet, so it can't send a PIN code.")
    user = db.get(User, actor.user_id)
    if user is None or user.email_verified_at is None:
        raise JobError("Verify your email address first; PIN codes only go to a verified email.")
    try:
        rate_limits.hit(
            db,
            _rate_limit_key(f"pin-code:{actor.membership_id}"),
            limit=CODE_REQUESTS_PER_HOUR,
            window_seconds=3600,
            detail="Too many PIN codes asked for. Try again later.",
        )
    except rate_limits.RateLimited as exc:
        raise JobError(exc.detail) from None
    code, hashed = new_pin_code()
    issue(
        db,
        user_id=actor.user_id,
        membership_id=actor.membership_id,
        purpose=TokenPurpose.PIN_RESET,
        token_hash=hashed,
        ttl=CODE_TTL,
        max_attempts=CODE_MAX_ATTEMPTS,
    )
    _audit(
        db, actor, "pricing.approval_pin_code_requested", "company_membership", actor.membership_id
    )
    db.flush()
    return user.email, code, hashed


def _consume_pin_code(db: Session, actor: TenantContext, code: object) -> bool:
    """Count one try at the live code for this user and membership; burn it on a match.

    The first UPDATE locks the row until this transaction ends, so a parallel use waits
    and then finds the code used. A wrong code's try must still be committed by the caller
    (the route commits on ``PinCodeRejected``).
    """
    row = db.execute(
        update(AccountToken)
        .where(
            AccountToken.user_id == actor.user_id,
            AccountToken.membership_id == actor.membership_id,
            AccountToken.purpose == TokenPurpose.PIN_RESET.value,
            AccountToken.used_at.is_(None),
            AccountToken.expires_at > func.now(),
            AccountToken.attempts < AccountToken.max_attempts,
        )
        .values(attempts=AccountToken.attempts + 1)
        .returning(AccountToken.id, AccountToken.token_hash)
    ).first()
    if row is None or not isinstance(code, str) or len(code) > 20:
        return False
    if not hmac.compare_digest(row.token_hash, code_hash(code)):
        return False
    db.execute(update(AccountToken).where(AccountToken.id == row.id).values(used_at=func.now()))
    return True


def set_approval_pin(
    db: Session,
    actor: TenantContext,
    *,
    pin: str,
    current_password: str,
    email_code: str | None = None,
) -> None:
    """Set or change your own price-approval PIN.

    Needs your account password, and also an emailed code when this server sends mail.
    """
    require_permission(db, actor, APPROVE)
    if not isinstance(pin, str) or not _PIN.match(pin):
        raise JobError("The PIN must be exactly 6 digits.")
    if pin in _TRIVIAL:
        raise JobError("Choose a less guessable PIN (no repeated or sequential digits).")
    need_code = pin_code_required()
    if need_code and not email_code:
        raise PermissionDenied("Ask for an emailed code and enter it to set a PIN.")
    # Without a budget this would be an unlimited password oracle for anyone holding a
    # session (and Argon2 work on demand); ``reauth`` reserves before hashing.
    if not reauth.password_ok(db, actor.user_id, current_password):
        raise PermissionDenied("Your account password is required to set a PIN.")
    if need_code and not _consume_pin_code(db, actor, email_code):
        raise PinCodeRejected("That code is wrong or has expired. Ask for a new one.")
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
        action, kind = "pricing.approval_pin_set", "approval_pin_set"
    else:
        row.pin_hash, row.set_at = hashed, func.now()
        action, kind = "pricing.approval_pin_changed", "approval_pin_changed"
    via = "password_and_email_code" if need_code else "password"
    _audit(db, actor, action, "company_membership", membership.id, via=via)
    queue_notice(db, user_id=actor.user_id, kind=kind, payload=_notice_facts(db, actor))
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
    holder = db.scalar(
        select(CompanyMembership.user_id).where(
            CompanyMembership.id == mid, CompanyMembership.company_id == actor.company_id
        )
    )
    by = db.scalar(select(User.email).where(User.id == actor.user_id))
    if holder is not None:
        queue_notice(
            db,
            user_id=holder,
            kind="approval_pin_revoked",
            payload={**_notice_facts(db, actor), "by": by or "a company owner"},
        )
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

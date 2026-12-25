"""Single-use invite links (owner decision 2026-12-08: no email service; links are shared by hand).

Flow:

1. A member with ``company.members.manage`` and ``company.roles.assign`` creates an invite for
   an email address and **one role whose permissions they hold themselves** (the same
   no-escalation rule as ``authz.assign_role``). The random token is returned **once**; only
   its SHA-256 hash is stored. The creator copies the link and sends it themselves.
2. The invitee opens the link. ``preview`` shows the company, role and email it was made
   for (nothing else) so they know what they're accepting.
3. ``accept`` creates the account with the invitee's own password (or, if an account already
   exists for that email, requires that account's current password), adds an **active**
   membership with the role, and marks the invite used, all in one transaction under a
   row lock. A second use, an expired or revoked invite, or a wrong token all fail the same
   way, so the token can't be probed for state.

Tokens never appear in URLs the server sees: the web app keeps them in the URL fragment and
sends them in a POST body; the access log records paths only.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import reauth
from app.auth import password_hash
from app.authz import (
    AuthorizationConflict,
    PermissionDenied,
    _authorize_role_change,
    _company_role,
    require_permission,
)
from app.models import (
    AuditEvent,
    Company,
    CompanyInvite,
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    Role,
    User,
    normalize_email,
)
from app.person_names import NAME_CHARACTERS_MESSAGE, has_disallowed_characters
from app.tenant import TenantContext, scope_to_company

MEMBERS_MANAGE = "company.members.manage"
MEMBERS_VIEW = "company.members.view"
DEFAULT_TTL_HOURS = 72
MAX_TTL_HOURS = 7 * 24
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_BYTES = 1024
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{40,64}$")


class InviteError(ValueError):
    """Invalid input for an invite (maps to 422)."""


class InviteUnavailable(Exception):
    """The link is unknown, used, revoked or expired. Deliberately one undistinguished error."""


@dataclass(frozen=True)
class CreatedInvite:
    invite: CompanyInvite
    token: str  # shown once; never stored


@dataclass(frozen=True)
class InvitePreview:
    company_name: str
    email: str
    display_name: str
    role: str
    expires_at: datetime
    existing_account: bool


@dataclass(frozen=True)
class AcceptedInvite:
    user_id: UUID
    membership_id: UUID
    company_id: UUID
    email: str


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _text(value: str, name: str, max_len: int) -> str:
    cleaned = (value or "").strip()
    if not cleaned or len(cleaned) > max_len:
        raise InviteError(f"{name} is required (at most {max_len} characters).")
    return cleaned


def _person_name(value: str) -> str:
    cleaned = _text(value, "Name", 160)
    if has_disallowed_characters(cleaned):
        raise InviteError(NAME_CHARACTERS_MESSAGE)
    return cleaned


def _audit(db: Session, company_id: UUID, actor_user_id: UUID | None, action: str, target_id,
           **details) -> None:
    db.add(AuditEvent(company_id=company_id, actor_user_id=actor_user_id, action=action,
                      target_type="invite", target_id=str(target_id), details=details))


def create_invite(
    db: Session,
    actor: TenantContext,
    *,
    email: str,
    display_name: str,
    role_key: str,
    ttl_hours: int = DEFAULT_TTL_HOURS,
) -> CreatedInvite:
    require_permission(db, actor, MEMBERS_MANAGE)
    address = normalize_email(email or "")
    if len(address) > 254 or not _EMAIL.match(address):
        raise InviteError("That doesn't look like an email address.")
    name = _person_name(display_name)
    if not isinstance(ttl_hours, int) or not 1 <= ttl_hours <= MAX_TTL_HOURS:
        raise InviteError(f"Invites can last between 1 and {MAX_TTL_HOURS} hours.")
    try:
        role = _company_role(db, actor, role_key)
    except AuthorizationConflict as exc:
        raise InviteError(str(exc)) from exc
    _authorize_role_change(db, actor, role)  # no granting permissions you don't hold
    existing = db.scalar(
        select(CompanyMembership.status)
        .join(User, User.id == CompanyMembership.user_id)
        .where(CompanyMembership.company_id == actor.company_id, User.email == address)
    )
    if existing is not None:
        raise InviteError(f"{address} already has a membership in this company ({existing}).")
    token = secrets.token_urlsafe(32)
    invite = CompanyInvite(
        company_id=actor.company_id,
        email=address,
        display_name=name,
        role_id=role.id,
        token_hash=_hash(token),
        created_by_user_id=actor.user_id,
        expires_at=_now() + timedelta(hours=ttl_hours),
    )
    try:
        with db.begin_nested():
            db.add(invite)
            db.flush()
    except IntegrityError as exc:
        raise InviteError(
            f"{address} already has a pending invite. Revoke it first to send a new one."
        ) from exc
    _audit(db, actor.company_id, actor.user_id, "company.invite_created", invite.id,
           email=address, role=role.key, expires_at=invite.expires_at.isoformat())
    db.flush()
    return CreatedInvite(invite=invite, token=token)


def list_pending_invites(db: Session, actor: TenantContext) -> list[tuple[CompanyInvite, str]]:
    """Pending (not accepted or revoked) invites with their role key, newest first."""
    require_permission(db, actor, MEMBERS_VIEW)
    rows = db.execute(
        scope_to_company(
            select(CompanyInvite, Role.key)
            .join(Role, Role.id == CompanyInvite.role_id)
            .where(CompanyInvite.accepted_at.is_(None), CompanyInvite.revoked_at.is_(None))
            .order_by(CompanyInvite.created_at.desc()),
            CompanyInvite,
            actor,
        )
    ).all()
    return [(invite, key) for invite, key in rows]


def revoke_invite(db: Session, actor: TenantContext, *, invite_id: UUID) -> CompanyInvite:
    require_permission(db, actor, MEMBERS_MANAGE)
    invite = db.scalar(
        scope_to_company(
            select(CompanyInvite).where(CompanyInvite.id == invite_id), CompanyInvite, actor
        ).with_for_update()
    )
    if invite is None:
        raise InviteError("Invite not found in this company.")
    if invite.accepted_at is not None:
        raise InviteError("This invite was already used; manage the member instead.")
    if invite.revoked_at is None:
        invite.revoked_at = _now()
        invite.revoked_by_user_id = actor.user_id
        _audit(db, actor.company_id, actor.user_id, "company.invite_revoked", invite.id,
               email=invite.email)
        db.flush()
    return invite


def _usable(db: Session, token: str, *, lock: bool) -> CompanyInvite:
    if not isinstance(token, str) or not _TOKEN.match(token):
        raise InviteUnavailable
    stmt = select(CompanyInvite).where(CompanyInvite.token_hash == _hash(token))
    invite = db.scalar(stmt.with_for_update() if lock else stmt)
    if (
        invite is None
        # Constant-time comparison of the stored hash, belt and braces after the lookup.
        or not hmac.compare_digest(invite.token_hash, _hash(token))
        or invite.accepted_at is not None
        or invite.revoked_at is not None
        or invite.expires_at <= _now()
    ):
        raise InviteUnavailable
    company = db.get(Company, invite.company_id)
    if company is None or not company.is_active:
        raise InviteUnavailable
    return invite


def preview_invite(db: Session, token: str) -> InvitePreview:
    invite = _usable(db, token, lock=False)
    company = db.get(Company, invite.company_id)
    role = db.get(Role, invite.role_id)
    existing = db.scalar(select(User.id).where(User.email == invite.email)) is not None
    return InvitePreview(
        company_name=company.name,
        email=invite.email,
        display_name=invite.display_name,
        role=role.key,
        expires_at=invite.expires_at,
        existing_account=existing,
    )


def accept_invite(
    db: Session, *, token: str, password: str, display_name: str | None = None
) -> AcceptedInvite:
    """Join the company. New accounts set ``password``; existing ones prove it."""
    invite = _usable(db, token, lock=True)
    if not isinstance(password, str) or not password:
        raise InviteError("Enter a password.")
    user = db.scalar(select(User).where(User.email == invite.email).with_for_update())
    if user is None:
        if len(password) < MIN_PASSWORD_CHARS:
            raise InviteError(f"Choose a password of at least {MIN_PASSWORD_CHARS} characters.")
        if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise InviteError(f"The password must be at most {MAX_PASSWORD_BYTES} bytes.")
        if password.strip().lower() == invite.email:
            raise InviteError("The password can't be your email address.")
        name = _person_name(display_name or invite.display_name)
        user = User(
            email=invite.email, display_name=name, password_hash=password_hash.hash(password)
        )
        db.add(user)
        db.flush()
    else:
        if not user.is_active:
            raise InviteUnavailable
        # The existing account's password, through the shared reauth budget (rate limited).
        if not reauth.password_ok(db, user.id, password):
            raise PermissionDenied("That isn't the password for this account.")
    if db.scalar(
        select(CompanyMembership.id).where(
            CompanyMembership.company_id == invite.company_id,
            CompanyMembership.user_id == user.id,
        )
    ) is not None:
        raise InviteUnavailable
    membership = CompanyMembership(
        company_id=invite.company_id, user_id=user.id, status=MembershipStatus.ACTIVE.value
    )
    db.add(membership)
    db.flush()
    db.add(MembershipRole(company_id=invite.company_id, membership_id=membership.id,
                          role_id=invite.role_id))
    invite.accepted_at = _now()
    invite.accepted_user_id = user.id
    role = db.get(Role, invite.role_id)
    _audit(db, invite.company_id, user.id, "company.invite_accepted", invite.id,
           email=invite.email, role=role.key, membership_id=str(membership.id))
    db.flush()
    return AcceptedInvite(user_id=user.id, membership_id=membership.id,
                          company_id=invite.company_id, email=invite.email)

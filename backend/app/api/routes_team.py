"""Company staff: the member directory and single-use invite links.

Invite management is company-scoped and needs the usual session, CSRF and Origin checks.
Opening and accepting an invite happens **before** the invitee has an account, so those two
routes use the same pre-auth CSRF pair and trusted-Origin check as login, and a per-client
request budget. The token travels only in the POST body.
"""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response, status

from app import auth, company_profile, invites, members
from app.api.deps import DB, Reader, Writer
from app.api.schemas import In, MemberOut, Out
from app.authz import effective_permissions
from app.errors import NotFound
from app.rate_limits import hit, limit_key

router = APIRouter(prefix="/api/v1/companies/{company_id}", tags=["company: team"])
public_router = APIRouter(prefix="/api/v1/invites", tags=["company: invites"])
CREATED = status.HTTP_201_CREATED
INVITE_REQUESTS_PER_WINDOW = 30
INVITE_WINDOW_SECONDS = 10 * 60


class InviteIn(In):
    email: str
    display_name: str
    role: str
    ttl_hours: int = invites.DEFAULT_TTL_HOURS


class InviteOut(Out):
    id: UUID
    email: str
    display_name: str
    role: str
    created_at: datetime
    expires_at: datetime


class CreatedInviteOut(InviteOut):
    token: str  # returned once, at creation; the server keeps only its hash


class TokenIn(In):
    token: str


class AcceptIn(TokenIn):
    password: str
    display_name: str | None = None


class PreviewOut(Out):
    company_name: str
    email: str
    display_name: str
    role: str
    expires_at: datetime
    existing_account: bool


class RoleOut(Out):
    key: str
    name: str
    description: str | None


class RoleChangeIn(In):
    role: str


class CompanyProfileIn(In):
    name: str


class CompanyProfileOut(Out):
    company_id: UUID
    name: str
    timezone: str


class MyPermissionsOut(Out):
    permissions: list[str]


class BrandingIn(In):
    changes: dict[str, str | None]


class LogoIn(In):
    content_type: str
    data_base64: str


class BrandingOut(Out):
    company_id: UUID
    name: str
    phone: str | None
    email: str | None
    address: str | None
    website: str | None
    logo_sha256: str | None


class StorageRateIn(In):
    # Dollar text such as "35.00"; null or "" clears it.
    daily_rate: str | None


class StorageRateOut(Out):
    daily_rate_minor: int | None


class MemberStatusIn(In):
    status: str
    reason: str


class ChangedOut(Out):
    changed: bool


def _invite_out(invite, role: str) -> dict:
    return {
        "id": invite.id, "email": invite.email, "display_name": invite.display_name,
        "role": role, "created_at": invite.created_at, "expires_at": invite.expires_at,
    }


# ------------------------------------------------------------------ members and invites


@router.get("/members", response_model=list[MemberOut])
def list_members(actor: Reader, db: DB):
    return members.list_members(db, actor)


@router.get("/roles", response_model=list[RoleOut])
def list_roles(actor: Reader, db: DB):
    return members.list_roles(db, actor)


@router.post("/members/{membership_id}/roles", response_model=ChangedOut)
def grant_role(membership_id: UUID, body: RoleChangeIn, actor: Writer, db: DB):
    changed = members.change_role(
        db, actor, membership_id=membership_id, role_key=body.role, grant=True
    )
    db.commit()
    return {"changed": changed}


@router.post("/members/{membership_id}/roles/remove", response_model=ChangedOut)
def remove_role(membership_id: UUID, body: RoleChangeIn, actor: Writer, db: DB):
    changed = members.change_role(
        db, actor, membership_id=membership_id, role_key=body.role, grant=False
    )
    db.commit()
    return {"changed": changed}


@router.post("/members/{membership_id}/status", response_model=ChangedOut)
def set_member_status(membership_id: UUID, body: MemberStatusIn, actor: Writer, db: DB):
    membership = members.set_member_status(
        db, actor, membership_id=membership_id, status=body.status, reason=body.reason
    )
    db.commit()
    return {"changed": membership.status == body.status}


@router.get("/invites", response_model=list[InviteOut])
def list_invites(actor: Reader, db: DB):
    return [_invite_out(invite, role) for invite, role in invites.list_pending_invites(db, actor)]


@router.post("/invites", response_model=CreatedInviteOut, status_code=CREATED)
def create_invite(body: InviteIn, actor: Writer, db: DB):
    created = invites.create_invite(
        db, actor, email=body.email, display_name=body.display_name, role_key=body.role,
        ttl_hours=body.ttl_hours,
    )
    db.commit()
    return {**_invite_out(created.invite, body.role), "token": created.token}


@router.post("/invites/{invite_id}/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_invite(invite_id: UUID, actor: Writer, db: DB):
    invites.revoke_invite(db, actor, invite_id=invite_id)
    db.commit()


# ------------------------------------------------------------------ public (pre-account)


def _pre_auth(request: Request, db, token_header: str | None) -> None:
    auth._check_origin(request)
    cookie = request.cookies.get(auth.PREAUTH_COOKIE_NAME)
    if not token_header or not cookie or not hmac.compare_digest(token_header, cookie):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Pre-auth CSRF validation failed.")
    client = request.client.host if request.client else "unknown"
    hit(db, limit_key("invite", client), limit=INVITE_REQUESTS_PER_WINDOW,
        window_seconds=INVITE_WINDOW_SECONDS)


@public_router.post("/preview", response_model=PreviewOut)
def preview_invite(
    body: TokenIn, request: Request, db: DB,
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
):
    _pre_auth(request, db, pre_auth_csrf)
    return invites.preview_invite(db, body.token)


@public_router.post("/accept", status_code=CREATED)
def accept_invite(
    body: AcceptIn, request: Request, db: DB,
    pre_auth_csrf: Annotated[str | None, Header(alias="X-Pre-Auth-CSRF")] = None,
):
    _pre_auth(request, db, pre_auth_csrf)
    accepted = invites.accept_invite(
        db, token=body.token, password=body.password, display_name=body.display_name
    )
    db.commit()
    return {"email": accepted.email, "company_id": str(accepted.company_id)}


@router.get("/me/permissions", response_model=MyPermissionsOut)
def my_permissions(actor: Reader, db: DB):
    """What the signed-in member may do here, so screens can hide what they can't use.

    Display only: every route still checks its own permission.
    """
    return {"permissions": sorted(effective_permissions(db, actor))}


@router.get("/branding", response_model=BrandingOut)
def get_branding(actor: Reader, db: DB):
    """The company's own name, contact lines and logo version, for printed documents."""
    return company_profile.get_branding(db, actor)


@router.patch("/branding", response_model=BrandingOut)
def update_branding(body: BrandingIn, actor: Writer, db: DB):
    company = company_profile.update_branding(db, actor, changes=body.changes)
    out = company_profile.branding(company)
    db.commit()
    return out


@router.get("/storage-rate", response_model=StorageRateOut)
def get_storage_rate(actor: Reader, db: DB):
    """The owner's daily impound storage rate (shown on the release screen, never invoiced)."""
    return company_profile.get_storage_rate(db, actor)


@router.put("/storage-rate", response_model=StorageRateOut)
def set_storage_rate(body: StorageRateIn, actor: Writer, db: DB):
    company = company_profile.set_storage_rate(db, actor, daily_rate=body.daily_rate)
    out = company_profile.storage_rate(company)
    db.commit()
    return out


@router.put("/branding/logo", response_model=BrandingOut)
def set_logo(body: LogoIn, actor: Writer, db: DB):
    company = company_profile.set_logo(
        db, actor, data_base64=body.data_base64, content_type=body.content_type
    )
    out = company_profile.branding(company)
    db.commit()
    return out


@router.delete("/branding/logo", response_model=BrandingOut)
def remove_logo(actor: Writer, db: DB):
    company = company_profile.remove_logo(db, actor)
    out = company_profile.branding(company)
    db.commit()
    return out


@router.get("/branding/logo")
def logo(actor: Reader, db: DB):
    data = company_profile.logo_bytes(db, actor)
    if data is None:
        raise NotFound("No logo has been uploaded.")
    return Response(
        content=data,
        media_type="image/png",  # always re-encoded as PNG by the service
        headers={
            # The URL carries the logo's hash, so a new logo is a new URL; private because
            # it's behind the company's sign-in.
            "Cache-Control": "private, max-age=86400",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": "inline",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@router.patch("/profile", response_model=CompanyProfileOut)
def update_profile(body: CompanyProfileIn, actor: Writer, db: DB):
    """Rename the company (owner). Shown in the app's top left."""
    company = company_profile.rename_company(db, actor, name=body.name)
    out = CompanyProfileOut(company_id=company.id, name=company.name, timezone=company.timezone)
    db.commit()
    return out

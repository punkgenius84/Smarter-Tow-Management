# ruff: noqa: F811 - pytest fixtures are imported from tests.test_api
"""Single-use invite links: creation rules, acceptance, tenant scope, and the HTTP contract."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.auth import password_hash
from app.authz import PermissionDenied
from app.invites import (
    InviteError,
    InviteUnavailable,
    accept_invite,
    create_invite,
    list_pending_invites,
    preview_invite,
    revoke_invite,
)
from app.main import app
from app.models import AuditEvent, CompanyInvite, CompanyMembership, MembershipRole, Role, User
from tests.test_api import ORIGIN, http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import Shop, catalog  # noqa: F401 - fixture

NEW_PASSWORD = "Fresh invitee password 9"


def invite(db, shop, email="new.driver@example.test", role="driver", **kw):
    return create_invite(db, shop.owner, email=email, display_name="New Driver", role_key=role,
                         **kw)


def actions(db, company_id) -> list[str]:
    return list(db.scalars(select(AuditEvent.action).where(AuditEvent.company_id == company_id)))


# ------------------------------------------------------------------ service


def test_create_stores_only_a_hash_and_audits_without_the_token(db, shop) -> None:
    created = invite(db, shop, email="  New.Driver@Example.TEST ")
    row = db.get(CompanyInvite, created.invite.id)
    assert row.email == "new.driver@example.test"
    assert created.token not in row.token_hash and len(row.token_hash) == 64
    assert abs(row.expires_at - row.created_at - timedelta(hours=72)) < timedelta(minutes=1)
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "company.invite_created",
                                               AuditEvent.company_id == shop.company.id))
    assert created.token not in str(audit.details)


def test_accept_creates_account_active_membership_and_role(db, shop) -> None:
    created = invite(db, shop)
    result = accept_invite(db, token=created.token, password=NEW_PASSWORD)
    user = db.get(User, result.user_id)
    assert user.email == "new.driver@example.test" and user.display_name == "New Driver"
    assert password_hash.verify(NEW_PASSWORD, user.password_hash)
    membership = db.get(CompanyMembership, result.membership_id)
    assert membership.company_id == shop.company.id and membership.status == "active"
    role_keys = db.scalars(
        select(Role.key).join(MembershipRole, MembershipRole.role_id == Role.id)
        .where(MembershipRole.membership_id == membership.id)
    ).all()
    assert role_keys == ["driver"]
    assert "company.invite_accepted" in actions(db, shop.company.id)


def test_a_link_works_once(db, shop) -> None:
    created = invite(db, shop)
    accept_invite(db, token=created.token, password=NEW_PASSWORD)
    with pytest.raises(InviteUnavailable):
        accept_invite(db, token=created.token, password=NEW_PASSWORD)
    with pytest.raises(InviteUnavailable):
        preview_invite(db, created.token)


def test_expired_revoked_and_unknown_links_fail_the_same_way(db, shop) -> None:
    expired = invite(db, shop, email="late@example.test")
    row = db.get(CompanyInvite, expired.invite.id)
    row.created_at = datetime.now(UTC) - timedelta(days=3)
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    revoked = invite(db, shop, email="gone@example.test")
    revoke_invite(db, shop.owner, invite_id=revoked.invite.id)
    for token in (expired.token, revoked.token, "x" * 43, "not a token", ""):
        with pytest.raises(InviteUnavailable):
            preview_invite(db, token)
        with pytest.raises(InviteUnavailable):
            accept_invite(db, token=token, password=NEW_PASSWORD)


def test_existing_account_must_prove_its_password(db, shop) -> None:
    other = Shop(db, "b-towing")
    person = db.get(User, other.disp.user_id)
    person.password_hash = password_hash.hash("their existing password 1")
    created = invite(db, shop, email=person.email, role="dispatcher")
    assert preview_invite(db, created.token).existing_account is True
    with pytest.raises(PermissionDenied):
        accept_invite(db, token=created.token, password=NEW_PASSWORD)
    result = accept_invite(db, token=created.token, password="their existing password 1")
    assert result.user_id == person.id
    assert db.get(User, person.id).password_hash  # unchanged account, new membership


def test_password_rules_for_new_accounts(db, shop) -> None:
    created = invite(db, shop)
    with pytest.raises(InviteError, match="at least 12"):
        accept_invite(db, token=created.token, password="short")
    with pytest.raises(InviteError, match="email"):
        accept_invite(db, token=created.token, password="new.driver@example.test")
    assert db.get(CompanyInvite, created.invite.id).accepted_at is None


def test_one_pending_invite_per_email_and_no_existing_members(db, shop) -> None:
    invite(db, shop)
    with pytest.raises(InviteError, match="pending invite"):
        invite(db, shop)
    with pytest.raises(InviteError, match="already has a membership"):
        invite(db, shop, email="disp@a-towing.test")


def test_no_privilege_escalation_or_unauthorized_inviting(db, shop) -> None:
    # A dispatcher can't invite at all; nobody can grant a role beyond their own.
    with pytest.raises(PermissionDenied):
        create_invite(db, shop.disp, email="x@example.test", display_name="X", role_key="driver")
    with pytest.raises(InviteError, match="does not exist"):
        invite(db, shop, role="platform_admin")


def test_ttl_bounds_and_input_validation(db, shop) -> None:
    for ttl in (0, 169):
        with pytest.raises(InviteError, match="between 1 and 168"):
            invite(db, shop, ttl_hours=ttl)
    with pytest.raises(InviteError, match="email"):
        invite(db, shop, email="not-an-email")


def test_listing_and_revoking_are_company_scoped(db, shop) -> None:
    other = Shop(db, "b-towing")
    mine = invite(db, shop)
    theirs = create_invite(db, other.owner, email="b@example.test", display_name="B",
                           role_key="driver")
    assert [i.id for i, _ in list_pending_invites(db, shop.owner)] == [mine.invite.id]
    with pytest.raises(InviteError, match="not found"):
        revoke_invite(db, shop.owner, invite_id=theirs.invite.id)
    assert db.get(CompanyInvite, theirs.invite.id).revoked_at is None


# ------------------------------------------------------------------ HTTP


def preauth_client() -> tuple[TestClient, str]:
    client = TestClient(app, base_url=ORIGIN)
    return client, client.get("/api/v1/auth/csrf").json()["csrf_token"]


def test_http_invite_round_trip_and_sign_in(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    created = owner.post("/invites", {"email": "web@example.test", "display_name": "Web Driver",
                                      "role": "driver"})
    assert created.status_code == 201, created.text
    token = created.json()["token"]
    assert [row["email"] for row in owner.get("/invites").json()] == ["web@example.test"]
    assert "token" not in owner.get("/invites").json()[0]

    client, pre = preauth_client()
    headers = {"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre}
    preview = client.post("/api/v1/invites/preview", json={"token": token}, headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["company_name"] == shop.company.name
    assert preview.json()["role"] == "driver" and preview.json()["existing_account"] is False
    accepted = client.post("/api/v1/invites/accept",
                           json={"token": token, "password": NEW_PASSWORD}, headers=headers)
    assert accepted.status_code == 201, accepted.text
    again = client.post("/api/v1/invites/accept",
                        json={"token": token, "password": NEW_PASSWORD}, headers=headers)
    assert again.status_code == 410 and again.json()["code"] == "invite_unavailable"
    # The new driver signs in with the normal login flow.
    pre2 = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    login = client.post("/api/v1/auth/login", json={"email": "web@example.test",
                                                    "password": NEW_PASSWORD},
                        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre2})
    assert login.status_code == 200, login.text


def test_http_public_routes_need_preauth_and_trusted_origin(http, db, shop) -> None:
    token = invite(db, shop).token
    client, pre = preauth_client()
    no_header = client.post("/api/v1/invites/preview", json={"token": token},
                            headers={"Origin": ORIGIN})
    assert no_header.status_code == 403
    evil = client.post("/api/v1/invites/accept", json={"token": token, "password": NEW_PASSWORD},
                       headers={"Origin": "https://evil.example", "X-Pre-Auth-CSRF": pre})
    assert evil.status_code == 403
    assert db.scalar(select(User).where(User.email == "new.driver@example.test")) is None


def test_http_driver_cannot_create_invites(http, db, shop) -> None:
    driver = sign_in(db, shop.driver_ctx[0])
    response = driver.post("/invites", {"email": "x@example.test", "display_name": "X",
                                        "role": "driver"})
    assert response.status_code == 403


def test_http_revoke(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    created = owner.post("/invites", {"email": "r@example.test", "display_name": "R",
                                      "role": "dispatcher"}).json()
    assert owner.post(f"/invites/{created['id']}/revoke").status_code == 204
    assert owner.get("/invites").json() == []


def test_names_with_markup_characters_are_refused(db, shop) -> None:
    for name in ("<script>x</script>", "Dee >", "Dee\x00"):
        with pytest.raises(InviteError, match="Names can't contain"):
            create_invite(db, shop.owner, email="markup@example.test", display_name=name,
                          role_key="driver")
    created = invite(db, shop, email="chooser@example.test")
    with pytest.raises(InviteError, match="Names can't contain"):
        accept_invite(db, token=created.token, password=NEW_PASSWORD,
                      display_name='<img src=x onerror="alert(1)">')
    result = accept_invite(db, token=created.token, password=NEW_PASSWORD,
                           display_name="Dee O'Neil-Smith")
    assert db.get(User, result.user_id).display_name == "Dee O'Neil-Smith"

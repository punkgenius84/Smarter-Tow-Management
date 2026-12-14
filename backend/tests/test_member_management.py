# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Member role changes, suspension/reactivation and the price-approver picker."""

from __future__ import annotations

import pytest
from sqlalchemy import insert, select

from app.assignments import assign_job
from app.authz import PermissionDenied
from app.jobs import JobError, JobNotFound
from app.members import (
    MemberChangeRejected,
    change_role,
    list_members,
    list_roles,
    set_member_status,
)
from app.models import AuditEvent, CompanyMembership, Permission, Role, role_permissions
from app.price_approval import list_approvers
from app.tenant import TenantAccessDenied, load_active_membership
from tests.pricing_fixtures import approve
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import KNOWN_CAR, Shop, catalog, ctx, member  # noqa: F401


def _status(db, actor) -> str:
    return db.get(CompanyMembership, actor.membership_id).status


def _custom_role(db, shop: Shop, key: str, permissions: set[str]) -> Role:
    role = Role(company_id=shop.company.id, key=key, name=key.title())
    db.add(role)
    db.flush()
    ids = db.scalars(select(Permission.id).where(Permission.key.in_(permissions))).all()
    assert len(ids) == len(permissions)
    db.execute(
        insert(role_permissions),
        [{"role_id": role.id, "permission_id": i, "permission_scope": "company"} for i in ids],
    )
    db.flush()
    return role


# ------------------------------------------------------------------ suspension


def test_owner_suspends_and_reactivates_with_audit(db, shop) -> None:
    set_member_status(
        db, shop.owner, membership_id=shop.billing.membership_id, status="suspended",
        reason="On leave",
    )
    assert _status(db, shop.billing) == "suspended"
    with pytest.raises(TenantAccessDenied):  # every request re-checks for an active membership
        load_active_membership(db, user_id=shop.billing.user_id, company_id=shop.company.id)
    set_member_status(
        db, shop.owner, membership_id=shop.billing.membership_id, status="active", reason="Back"
    )
    assert _status(db, shop.billing) == "active"
    actions = db.execute(
        select(AuditEvent.action, AuditEvent.details).where(
            AuditEvent.company_id == shop.company.id,
            AuditEvent.target_id == str(shop.billing.membership_id),
        )
    ).all()
    assert {(a, d["reason"], d["previous"]) for a, d in actions} == {
        ("company.member_suspended", "On leave", "active"),
        ("company.member_reactivated", "Back", "suspended"),
    }


def test_suspension_needs_a_reason_and_a_known_status(db, shop) -> None:
    with pytest.raises(JobError, match="reason is required"):
        set_member_status(
            db, shop.owner, membership_id=shop.billing.membership_id, status="suspended",
            reason="  ",
        )
    with pytest.raises(MemberChangeRejected, match="'active' or 'suspended'"):
        set_member_status(
            db, shop.owner, membership_id=shop.billing.membership_id, status="removed",
            reason="x",
        )


def test_no_one_changes_their_own_status(db, shop) -> None:
    with pytest.raises(MemberChangeRejected, match="your own status"):
        set_member_status(
            db, shop.owner, membership_id=shop.owner.membership_id, status="suspended",
            reason="test",
        )


def test_dispatcher_cannot_suspend(db, shop) -> None:
    with pytest.raises(PermissionDenied, match="company.members.manage"):
        set_member_status(
            db, shop.disp, membership_id=shop.billing.membership_id, status="suspended",
            reason="x",
        )


def test_a_manager_cannot_suspend_someone_with_more_access(db, shop) -> None:
    _custom_role(db, shop, "team_lead", {"company.members.view", "company.members.manage"})
    lead = ctx(db, member(db, shop.company, "lead@a-towing.test", "team_lead"))
    with pytest.raises(PermissionDenied, match="access you don't have"):
        set_member_status(
            db, lead, membership_id=shop.billing.membership_id, status="suspended", reason="x"
        )
    assert _status(db, shop.billing) == "active"


def test_last_active_owner_cannot_be_suspended(db, shop) -> None:
    from app.permission_catalog import COMPANY_PERMISSION_KEYS

    _custom_role(db, shop, "admin", set(COMPANY_PERMISSION_KEYS))
    admin = ctx(db, member(db, shop.company, "admin@a-towing.test", "admin"))
    with pytest.raises(MemberChangeRejected, match="last active owner"):
        set_member_status(
            db, admin, membership_id=shop.owner.membership_id, status="suspended", reason="x"
        )
    second = ctx(db, member(db, shop.company, "owner2@a-towing.test", "owner"))
    set_member_status(
        db, second, membership_id=shop.owner.membership_id, status="suspended", reason="Sold"
    )
    assert _status(db, shop.owner) == "suspended"


def test_driver_with_open_jobs_cannot_be_suspended(db, shop) -> None:
    job = shop.tow(**KNOWN_CAR)
    assign_job(db, shop.disp, job_id=job.id, driver_id=shop.drivers[0].id, truck_id=shop.light.id)
    with pytest.raises(MemberChangeRejected, match="assigned or queued"):
        set_member_status(
            db, shop.owner, membership_id=shop.driver_ctx[0].membership_id, status="suspended",
            reason="x",
        )
    # The other driver has no work and can be suspended.
    set_member_status(
        db, shop.owner, membership_id=shop.driver_ctx[1].membership_id, status="suspended",
        reason="Seasonal",
    )
    statuses = {row.email: row.status for row in list_members(db, shop.owner)}
    assert statuses["eli@a-towing.test"] == "suspended"


def test_another_companys_member_is_not_found(db, shop) -> None:
    other = Shop(db, "b-towing")
    with pytest.raises(JobNotFound):
        set_member_status(
            db, shop.owner, membership_id=other.billing.membership_id, status="suspended",
            reason="x",
        )
    with pytest.raises(JobNotFound):
        change_role(
            db, shop.owner, membership_id=other.billing.membership_id, role_key="dispatcher",
            grant=True,
        )
    assert _status(db, other.billing) == "active"


# ------------------------------------------------------------------ roles


def test_owner_grants_and_removes_a_role(db, shop) -> None:
    target = shop.billing.membership_id
    assert change_role(db, shop.owner, membership_id=target, role_key="dispatcher", grant=True)
    assert not change_role(db, shop.owner, membership_id=target, role_key="dispatcher", grant=True)
    roles = {row.email: row.roles for row in list_members(db, shop.owner)}
    assert roles["bill@a-towing.test"] == ["billing", "dispatcher"]
    assert change_role(db, shop.owner, membership_id=target, role_key="dispatcher", grant=False)
    roles = {row.email: row.roles for row in list_members(db, shop.owner)}
    assert roles["bill@a-towing.test"] == ["billing"]


def test_role_changes_refuse_self_unknown_roles_and_missing_permission(db, shop) -> None:
    with pytest.raises(MemberChangeRejected, match="your own roles"):
        change_role(
            db, shop.owner, membership_id=shop.owner.membership_id, role_key="driver", grant=True
        )
    with pytest.raises(MemberChangeRejected, match="does not exist"):
        change_role(
            db, shop.owner, membership_id=shop.billing.membership_id, role_key="boss", grant=True
        )
    with pytest.raises(PermissionDenied):
        change_role(
            db, shop.disp, membership_id=shop.billing.membership_id, role_key="driver", grant=True
        )


def test_roles_list_has_names_and_descriptions(db, shop) -> None:
    rows = {r.key: r for r in list_roles(db, shop.owner)}
    assert {"owner", "dispatcher", "driver", "billing"} <= set(rows)
    assert rows["driver"].name == "Driver" and rows["driver"].description == "Works assigned jobs"
    with pytest.raises(PermissionDenied):
        list_roles(db, shop.driver_ctx[0])


# ------------------------------------------------------------------ approvers


def test_approvers_lists_active_members_who_can_approve(db, shop) -> None:
    rows = list_approvers(db, shop.billing)
    assert [(r.display_name, r.has_pin) for r in rows] == [("owner", False)]
    approve(db, shop.owner)  # sets the owner's PIN
    assert [r.has_pin for r in list_approvers(db, shop.billing)] == [True]
    with pytest.raises(PermissionDenied):
        list_approvers(db, shop.disp)
    other = Shop(db, "b-towing")
    assert {r.user_id for r in list_approvers(db, shop.billing)}.isdisjoint(
        {other.owner.user_id}
    )


# ------------------------------------------------------------------ HTTP


def test_http_member_management_round_trip(http, db, shop) -> None:
    owner = sign_in(db, shop.owner)
    roles = owner.get("/roles")
    assert roles.status_code == 200 and "dispatcher" in {r["key"] for r in roles.json()}
    target = shop.billing.membership_id
    assert owner.post(f"/members/{target}/roles", {"role": "dispatcher"}).json() == {
        "changed": True
    }
    assert owner.post(f"/members/{target}/roles/remove", {"role": "dispatcher"}).status_code == 200
    billing = sign_in(db, shop.billing)
    assert billing.get("/approvers").status_code == 200
    response = owner.post(f"/members/{target}/status", {"status": "suspended", "reason": "Leave"})
    assert response.status_code == 200, response.text
    assert billing.get("/approvers").status_code == 403  # suspended on the very next request
    # Without CSRF the change is refused.
    assert owner.post(
        f"/members/{target}/status", {"status": "active", "reason": "Back"}, csrf=False
    ).status_code == 403
    back = owner.post(f"/members/{target}/status", {"status": "active", "reason": "Back"})
    assert back.json() == {"changed": True}
    assert billing.get("/approvers").status_code == 200
    self_change = owner.post(
        f"/members/{shop.owner.membership_id}/status", {"status": "suspended", "reason": "x"}
    )
    assert self_change.status_code == 422


def test_http_dispatcher_cannot_manage_members(http, db, shop) -> None:
    disp = sign_in(db, shop.disp)
    target = shop.billing.membership_id
    assert disp.post(f"/members/{target}/roles", {"role": "driver"}).status_code == 403
    assert disp.post(
        f"/members/{target}/status", {"status": "suspended", "reason": "x"}
    ).status_code == 403
    assert disp.get("/approvers").status_code == 403

# ruff: noqa: F811 - pytest fixtures are imported from other test modules
"""Impound release isn't owner-only (owner decision 2026-12-20).

Managers release vehicles, and an owner or a manager can give any worker the extra
"Impound release" role. Only an owner gives or takes the Manager role itself.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.authz import PermissionDenied, effective_permissions
from app.impound import release_vehicle
from app.members import change_role
from app.models import AuditEvent, Role
from app.role_sync import add_missing_roles, missing_roles
from tests.test_api import http, shop, sign_in  # noqa: F401 - fixtures
from tests.test_assignments import catalog, ctx, member  # noqa: F401
from tests.test_impound import intake

OPERATOR = {"operator": "test", "operator_uid": 0, "operator_claimed": None}


def release(shop, actor, record):
    return release_vehicle(
        shop.db,
        actor,
        impound_id=record.id,
        released_to_name="Pat Rivera",
        released_to_role="owner",
        id_checked=True,
        unpaid_acknowledged=True,
    )


def worker(db, shop, name, *roles):
    return ctx(db, member(db, shop.company, f"{name}@a-towing.test", *roles))


def test_a_manager_releases_a_vehicle(db, shop) -> None:
    manager = worker(db, shop, "mo", "manager")
    event = release(shop, manager, intake(shop))
    assert event.details["released_to_name"] == "Pat Rivera"


def test_a_dispatcher_needs_the_extra_role(db, shop) -> None:
    with pytest.raises(PermissionDenied):
        release(shop, shop.disp, intake(shop))
    yard = worker(db, shop, "yard", "dispatcher", "impound_release")
    assert release(shop, yard, intake(shop)).details["id_checked"] is True


def test_manager_gives_the_extra_role_to_a_worker(db, shop) -> None:
    manager = worker(db, shop, "mo", "manager")
    assert change_role(
        db, manager, membership_id=shop.disp.membership_id, role_key="impound_release", grant=True
    )
    assert "impound.release" in effective_permissions(db, shop.disp)
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "company.role_assigned",
            AuditEvent.actor_user_id == manager.user_id,
        )
    )
    assert audit.details == {"role": "impound_release"}
    assert change_role(
        db, manager, membership_id=shop.disp.membership_id, role_key="impound_release", grant=False
    )
    assert "impound.release" not in effective_permissions(db, shop.disp)


def test_manager_cannot_make_managers_or_hand_out_more_than_they_have(db, shop) -> None:
    manager = worker(db, shop, "mo", "manager")
    with pytest.raises(PermissionDenied, match="Only an owner"):
        change_role(
            db, manager, membership_id=shop.disp.membership_id, role_key="manager", grant=True
        )
    for role in ("billing", "owner"):  # billing has receivables and invoicing; owner has all
        with pytest.raises(PermissionDenied):
            change_role(
                db, manager, membership_id=shop.disp.membership_id, role_key=role, grant=True
            )
    assert change_role(
        db, manager, membership_id=shop.disp.membership_id, role_key="driver", grant=True
    )


def test_manager_role_needs_the_owner_role_not_just_owner_permissions(db, shop) -> None:
    """A non-owner holding company.members.manage plus company.roles.assign (through a
    custom role stacked on Manager) still can't grant or remove Manager."""
    from app.models import Permission, role_permissions

    lead = Role(company_id=shop.company.id, key="office_lead", name="Office lead")
    db.add(lead)
    db.flush()
    perms = {p.key: p.id for p in db.scalars(select(Permission))}
    db.execute(
        role_permissions.insert(),
        [
            {"role_id": lead.id, "permission_id": perms[k]}
            for k in ("company.members.manage", "company.roles.assign")
        ],
    )
    almost = worker(db, shop, "almost", "manager", "office_lead")
    assert "company.members.manage" in effective_permissions(db, almost)
    with pytest.raises(PermissionDenied, match="Only an owner"):
        change_role(
            db, almost, membership_id=shop.disp.membership_id, role_key="manager", grant=True
        )
    manager = worker(db, shop, "mo", "manager")
    with pytest.raises(PermissionDenied, match="Only an owner"):
        change_role(
            db, almost, membership_id=manager.membership_id, role_key="manager", grant=False
        )
    # The owner can do both.
    assert change_role(
        db, shop.owner, membership_id=shop.disp.membership_id, role_key="manager", grant=True
    )
    assert change_role(
        db, shop.owner, membership_id=manager.membership_id, role_key="manager", grant=False
    )


def test_owner_makes_a_manager_and_a_dispatcher_cannot_grant(db, shop) -> None:
    assert change_role(
        db, shop.owner, membership_id=shop.disp.membership_id, role_key="manager", grant=True
    )
    other = worker(db, shop, "pat", "dispatcher")
    with pytest.raises(PermissionDenied):
        change_role(
            db,
            other,
            membership_id=shop.billing.membership_id,
            role_key="impound_release",
            grant=True,
        )


def test_role_sync_adds_new_built_in_roles_to_older_companies(db, shop) -> None:
    for key in ("manager", "impound_release"):
        db.delete(
            db.scalar(select(Role).where(Role.company_id == shop.company.id, Role.key == key))
        )
    db.flush()
    missing = missing_roles(db)
    assert sorted(k for c, _, k in missing if c == shop.company.id) == [
        "impound_release",
        "manager",
    ]
    add_missing_roles(db, missing, OPERATOR)
    assert [m for m in missing_roles(db) if m[0] == shop.company.id] == []
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.company_id == shop.company.id, AuditEvent.action == "company.roles_synced"
        )
    )
    assert sorted(audit.details["added_roles"]) == ["impound_release", "manager"]


def test_http_manager_grants_release_on_the_users_page(http, db, shop) -> None:
    manager = worker(db, shop, "mo", "manager")
    api = sign_in(db, manager)
    roles = {r["key"]: r for r in api.get("/roles").json()}
    assert {"manager", "impound_release"} <= set(roles)
    done = api.post(f"/members/{shop.disp.membership_id}/roles", {"role": "impound_release"})
    assert done.status_code == 200, done.text
    refused = api.post(f"/members/{shop.disp.membership_id}/roles", {"role": "manager"})
    assert refused.status_code == 403

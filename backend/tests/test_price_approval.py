"""Price-change approval with a personal manager/owner PIN (owner requirement 2026-11-29)."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import password_hash
from app.authz import PermissionDenied, remove_role
from app.job_pricing import create_schedule_draft, publish_schedule, revise_schedule_item
from app.jobs import JobError
from app.models import (
    AuditEvent,
    AuthRateLimit,
    CompanyMembership,
    Permission,
    Role,
    User,
    role_permissions,
)
from app.price_approval import (
    MAX_FAILURES,
    PinApproval,
    PriceApprovalFailed,
    _limit_key,
    revoke_approval_pin,
    set_approval_pin,
)
from app.pricing_models import PriceApprovalPin
from tests.pricing_fixtures import EPOCH, OWNER_TOW_RULES, TEST_PIN, approve
from tests.test_assignments import Shop, catalog, ctx, member  # noqa: F401 - fixture

PASSWORD = "correct horse battery staple"


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def with_password(db, actor):
    user = db.get(User, actor.user_id)
    user.password_hash = password_hash.hash(PASSWORD)
    db.flush()
    return actor


def draft(db, actor, key="std"):
    return create_schedule_draft(
        db,
        actor,
        schedule_key=key,
        service_types=["tow"],
        effective_from=EPOCH,
        rules=OWNER_TOW_RULES,
    )


def clerk(db, shop, *permissions, email="clerk@a-towing.test", key="pricing_clerk"):
    """A member with exactly these permissions (e.g. may publish but not approve)."""
    role = Role(company_id=shop.company.id, key=key, name=key)
    db.add(role)
    db.flush()
    ids = db.scalars(select(Permission.id).where(Permission.key.in_(permissions))).all()
    db.execute(role_permissions.insert(), [{"role_id": role.id, "permission_id": i} for i in ids])
    return ctx(db, member(db, shop.company, email, key))


def membership_id(db, actor):
    return db.scalar(
        select(CompanyMembership.id).where(
            CompanyMembership.company_id == actor.company_id,
            CompanyMembership.user_id == actor.user_id,
        )
    )


def throttle(db, actor):
    return db.scalar(
        select(AuthRateLimit).where(
            AuthRateLimit.key_hash == _limit_key(actor.company_id, actor.user_id)
        )
    )


# ------------------------------------------------------------------ setting a PIN


def test_set_pin_stores_only_a_hash_and_is_audited(db, shop) -> None:
    owner = with_password(db, shop.owner)
    set_approval_pin(db, owner, pin="482916", current_password=PASSWORD)
    row = db.scalar(
        select(PriceApprovalPin).where(PriceApprovalPin.membership_id == membership_id(db, owner))
    )
    assert row.pin_hash.startswith("$argon2") and "482916" not in row.pin_hash
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_set"))
    assert "482916" not in str(audit.details)
    set_approval_pin(db, owner, pin="730241", current_password=PASSWORD)
    assert db.scalar(select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_changed"))
    with pytest.raises(PriceApprovalFailed):  # the old PIN stops working at once
        publish_schedule(
            db, owner, version_id=draft(db, owner).id, approval=PinApproval(owner.user_id, "482916")
        )
    publish_schedule(
        db,
        owner,
        version_id=draft(db, owner, "b").id,
        approval=PinApproval(owner.user_id, "730241"),
    )


@pytest.mark.parametrize(
    "pin, message",
    [
        ("12345", "exactly 6 digits"),
        ("1234567", "exactly 6 digits"),
        ("12a456", "6 digits"),
        (482916, "6 digits"),
        ("111111", "less guessable"),
        ("123456", "less guessable"),
        ("654321", "less guessable"),
    ],
)
def test_pin_rules(db, shop, pin, message) -> None:
    with pytest.raises(JobError, match=message):
        set_approval_pin(db, with_password(db, shop.owner), pin=pin, current_password=PASSWORD)


def test_setting_a_pin_needs_the_password_and_the_permission(db, shop) -> None:
    owner = with_password(db, shop.owner)
    with pytest.raises(PermissionDenied, match="account password"):
        set_approval_pin(db, owner, pin="482916", current_password="wrong")
    for actor in (shop.disp, shop.billing, shop.driver_ctx[0]):
        with pytest.raises(PermissionDenied, match="pricing.price_change.approve"):
            set_approval_pin(db, with_password(db, actor), pin="482916", current_password=PASSWORD)


def test_pin_hash_check_in_the_database(db, shop) -> None:
    with pytest.raises(IntegrityError, match="ck_approval_pin_is_a_hash"):
        with db.begin_nested():
            db.add(
                PriceApprovalPin(
                    company_id=shop.company.id,
                    membership_id=membership_id(db, shop.owner),
                    pin_hash="482916",
                )
            )
            db.flush()


def test_approval_repr_hides_the_pin(db, shop) -> None:
    assert TEST_PIN not in repr(PinApproval(shop.owner.user_id, TEST_PIN))


# ------------------------------------------------------------------ approving


def test_publishing_needs_an_approval(db, shop) -> None:
    approve(db, shop.owner)
    version = draft(db, shop.owner)
    for approval in (
        None,
        "482916",
        PinApproval(shop.owner.user_id, "000000"),
        PinApproval("not-a-uuid", TEST_PIN),
        PinApproval(uuid.uuid4(), TEST_PIN),
    ):
        with pytest.raises(PriceApprovalFailed):
            publish_schedule(db, shop.owner, version_id=version.id, approval=approval)
    db.refresh(version)
    assert version.status == "draft"


def test_requester_and_approver_are_both_recorded(db, shop) -> None:
    requester = clerk(
        db, shop, "pricing.schedule.edit_draft", "pricing.schedule.publish", "pricing.schedule.view"
    )
    first = draft(db, requester)
    publish_schedule(db, requester, version_id=first.id, approval=approve(db, shop.owner))
    second = revise_schedule_item(
        db,
        requester,
        schedule_key="std",
        rule_id="loaded_miles",
        rate="8.00",
        effective_from=EPOCH,
        reason="new rate",
    )
    published = publish_schedule(
        db, requester, version_id=second.id, approval=approve(db, shop.owner)
    )
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "pricing.schedule_published",
            AuditEvent.target_id == str(published.id),
        )
    )
    assert audit.actor_user_id == requester.user_id
    assert audit.details["requested_by_user_id"] == str(requester.user_id)
    assert audit.details["approved_by_user_id"] == str(shop.owner.user_id)
    assert audit.details["previous_version"] == 1
    assert audit.details["changes"] == [
        {
            "rule_id": "loaded_miles",
            "before": {"amount": None, "rate": "7.00", "included_qty": "5"},
            "after": {"amount": None, "rate": "8.00", "included_qty": "5"},
        }
    ]


def test_approver_needs_the_permission_at_that_moment(db, shop) -> None:
    requester = clerk(db, shop, "pricing.schedule.edit_draft", "pricing.schedule.publish")
    # A member without the approve permission can't approve, even with a PIN row.
    approve(db, requester)
    with pytest.raises(PriceApprovalFailed):
        publish_schedule(
            db,
            requester,
            version_id=draft(db, requester).id,
            approval=PinApproval(requester.user_id, TEST_PIN),
        )
    # A manager with the permission can, until the role is removed.
    manager = clerk(
        db, shop, "pricing.price_change.approve", email="mgr@a-towing.test", key="pricing_manager"
    )
    publish_schedule(
        db, requester, version_id=draft(db, requester, "b").id, approval=approve(db, manager)
    )
    remove_role(
        db, shop.owner, membership_id=membership_id(db, manager), role_key="pricing_manager"
    )
    with pytest.raises(PriceApprovalFailed):
        publish_schedule(
            db,
            requester,
            version_id=draft(db, requester, "c").id,
            approval=PinApproval(manager.user_id, TEST_PIN),
        )


def test_revoked_pin_stops_working_at_once(db, shop) -> None:
    approval = approve(db, shop.owner)
    manager = clerk(db, shop, "pricing.price_change.approve", email="mgr@a-towing.test")
    manager_approval = approve(db, manager)
    with pytest.raises(PermissionDenied):
        revoke_approval_pin(db, shop.disp, membership_id=membership_id(db, manager), reason="x")
    with pytest.raises(JobError, match="reason"):
        revoke_approval_pin(db, shop.owner, membership_id=membership_id(db, manager), reason=" ")
    revoke_approval_pin(
        db, shop.owner, membership_id=membership_id(db, manager), reason="left the company"
    )
    with pytest.raises(PriceApprovalFailed):
        publish_schedule(
            db, shop.owner, version_id=draft(db, shop.owner).id, approval=manager_approval
        )
    publish_schedule(db, shop.owner, version_id=draft(db, shop.owner, "b").id, approval=approval)
    assert (
        db.scalar(
            select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_revoked")
        ).details["reason"]
        == "left the company"
    )
    with pytest.raises(JobError, match="no price-approval PIN"):
        revoke_approval_pin(db, shop.owner, membership_id=membership_id(db, manager), reason="x")


def test_one_approval_covers_one_change(db, shop) -> None:
    publish_schedule(
        db, shop.owner, version_id=draft(db, shop.owner).id, approval=approve(db, shop.owner)
    )
    with pytest.raises(PriceApprovalFailed):  # nothing stays unlocked for the next change
        publish_schedule(db, shop.owner, version_id=draft(db, shop.owner, "b").id)


def test_other_companies_approvers_never_count(db, shop, catalog) -> None:  # noqa: F811
    other = Shop(db, "b-towing")
    outsider = approve(db, other.owner)  # a valid PIN, in another company
    approve(db, shop.owner)
    with pytest.raises(PriceApprovalFailed):
        publish_schedule(db, shop.owner, version_id=draft(db, shop.owner).id, approval=outsider)


def test_every_failure_looks_the_same(db, shop) -> None:
    approve(db, shop.owner)
    version = draft(db, shop.owner)
    messages = set()
    for approval in (
        PinApproval(shop.owner.user_id, "000000"),
        PinApproval(uuid.uuid4(), "1"),
        PinApproval(shop.billing.user_id, TEST_PIN),
    ):
        with pytest.raises(PriceApprovalFailed) as exc:
            publish_schedule(db, shop.owner, version_id=version.id, approval=approval)
        messages.add(str(exc.value))
    assert len(messages) == 1


# ------------------------------------------------------------------ throttling


def _age_window(db, actor) -> None:
    """Move the approver's throttle window back past 15 minutes (on its own connection)."""
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        with engine.begin() as conn:
            conn.execute(
                update(AuthRateLimit)
                .where(AuthRateLimit.key_hash == _limit_key(actor.company_id, actor.user_id))
                .values(window_started_at=text("now() - interval '16 minutes'"))
            )
    finally:
        engine.dispose()


def test_lockout_after_five_failures_even_though_each_change_rolled_back(db, shop) -> None:
    right = approve(db, shop.owner)
    wrong = PinApproval(shop.owner.user_id, "000000")
    version = draft(db, shop.owner)
    for _ in range(MAX_FAILURES):
        with pytest.raises(PriceApprovalFailed):
            with db.begin_nested():  # the protected change rolls back...
                publish_schedule(db, shop.owner, version_id=version.id, approval=wrong)
    row = throttle(db, shop.owner)  # ...but every attempt was counted
    assert (row.attempts, row.pending_attempts) == (MAX_FAILURES, 0)
    with pytest.raises(PriceApprovalFailed):  # locked: even the right PIN fails
        publish_schedule(db, shop.owner, version_id=version.id, approval=right)
    _age_window(db, shop.owner)
    publish_schedule(db, shop.owner, version_id=version.id, approval=right)
    db.expire_all()
    assert throttle(db, shop.owner).attempts == 0  # success resets the count


def test_success_resets_failures(db, shop) -> None:
    right = approve(db, shop.owner)
    for _ in range(MAX_FAILURES - 1):
        with pytest.raises(PriceApprovalFailed):
            publish_schedule(
                db,
                shop.owner,
                version_id=draft(db, shop.owner).id,
                approval=PinApproval(shop.owner.user_id, "000000"),
            )
    publish_schedule(db, shop.owner, version_id=draft(db, shop.owner, "b").id, approval=right)
    db.expire_all()
    assert throttle(db, shop.owner).attempts == 0


def test_owners_cannot_revoke_another_companys_pins(db, shop, catalog) -> None:  # noqa: F811
    approval = approve(db, shop.owner)
    other = Shop(db, "b-towing")
    with pytest.raises(JobError, match="no price-approval PIN in this company"):
        revoke_approval_pin(
            db, other.owner, membership_id=membership_id(db, shop.owner), reason="not yours"
        )
    publish_schedule(db, shop.owner, version_id=draft(db, shop.owner).id, approval=approval)

"""Email recovery Phase B: PIN changes need the password and an emailed code (when mail is
on), email verification, and the security notices (docs/EMAIL_RECOVERY_PLAN.md §3-§4)."""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import auth, email_verify, mail, pin_recovery
from app.account_models import AccountToken, PendingNotification, TokenPurpose
from app.account_tokens import code_hash
from app.api import routes_pricing
from app.api.schemas import PinIn
from app.authz import PermissionDenied
from app.db import get_db
from app.jobs import JobError
from app.main import app
from app.models import AuditEvent, AuthRateLimit, User
from app.notifications import render
from app.price_approval import (
    CODE_MAX_ATTEMPTS,
    PinApproval,
    PinCodeRejected,
    PriceApprovalFailed,
    pin_code_required,
    request_pin_code,
    revoke_approval_pin,
    set_approval_pin,
    verify_approval,
)
from app.rate_limits import limit_key
from app.support_mfa_reset import reset_user_mfa
from tests.test_assignments import Shop, catalog, ctx, member  # noqa: F401 - fixture
from tests.test_price_approval import PASSWORD, membership_id, with_password

ORIGIN = "https://testserver"
VERIFY_LINK = re.compile(r"https://app\.example\.test/verify-email#token=([A-Za-z0-9_-]+)")


@pytest.fixture
def shop(db: Session, catalog) -> Shop:  # noqa: F811
    return Shop(db)


def _clear_ip_limits(db: Session) -> None:
    """The per-IP budgets are committed on their own connection, so clear them per test."""
    keys = [
        limit_key("email-verify-complete-ip", "testclient"),
        auth._login_rate_limit_keys("", "testclient")["ip"],
    ]
    with db.get_bind().engine.begin() as conn:
        conn.execute(delete(AuthRateLimit).where(AuthRateLimit.key_hash.in_(keys)))


@pytest.fixture(autouse=True)
def fresh_ip_limits(db: Session) -> Iterator[None]:
    _clear_ip_limits(db)
    yield
    _clear_ip_limits(db)


@pytest.fixture
def outbox(db: Session, monkeypatch: pytest.MonkeyPatch) -> Iterator[mail.MemoryMailer]:
    """Mail switched on, with a captured outbox and background work on the test's connection."""
    mailer = mail.MemoryMailer()
    mail.set_mailer(mailer)
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    factory = lambda: Session(bind=db.connection(), join_transaction_mode="create_savepoint")  # noqa: E731
    monkeypatch.setattr(email_verify, "session_factory", factory)
    monkeypatch.setattr(pin_recovery, "session_factory", factory)
    yield mailer
    mail.set_mailer(None)
    app.dependency_overrides.clear()


def verified(db: Session, actor):
    user = db.get(User, actor.user_id)
    user.email_verified_at = db.scalar(select(func.now()))
    db.flush()
    return with_password(db, actor)


def ask_code(db: Session, actor, mailer: mail.MemoryMailer) -> str:
    email, code, hashed = request_pin_code(db, actor)
    pin_recovery.send_pin_code(actor.user_id, actor.company_id, email, code, hashed)
    sent = mailer.outbox[-1]
    assert sent.to == email and code in sent.text
    return code


def notices(db: Session, user_id) -> list[str]:
    db.flush()
    return list(
        db.scalars(
            select(PendingNotification.kind)
            .where(PendingNotification.user_id == user_id)
            .order_by(PendingNotification.created_at)
        )
    )


def pin_token(db: Session, actor) -> AccountToken:
    db.expire_all()
    return db.scalar(
        select(AccountToken)
        .where(
            AccountToken.user_id == actor.user_id,
            AccountToken.purpose == TokenPurpose.PIN_RESET.value,
        )
        .order_by(AccountToken.created_at.desc(), AccountToken.id)
    )


# ------------------------------------------------------------------ mail off


def test_with_mail_off_the_password_alone_still_sets_a_pin(db, shop) -> None:
    owner = with_password(db, shop.owner)
    assert pin_code_required() is False
    set_approval_pin(db, owner, pin="482916", current_password=PASSWORD)
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_set"))
    assert audit.details["via"] == "password"
    assert notices(db, owner.user_id) == ["approval_pin_set"]
    with pytest.raises(JobError, match="isn't set up"):
        request_pin_code(db, owner)


# ------------------------------------------------------------------ mail on


def test_mail_on_needs_both_the_password_and_the_code(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    assert pin_code_required() is True
    with pytest.raises(PermissionDenied, match="emailed code"):
        set_approval_pin(db, owner, pin="482916", current_password=PASSWORD)
    code = ask_code(db, owner, outbox)
    with pytest.raises(PermissionDenied, match="account password"):
        set_approval_pin(db, owner, pin="482916", current_password="wrong", email_code=code)
    # A wrong password doesn't use up the code.
    assert pin_token(db, owner).used_at is None and pin_token(db, owner).attempts == 0
    set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=code)
    audit = db.scalar(select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_set"))
    assert audit.details["via"] == "password_and_email_code"
    assert "482916" not in str(audit.details) and code not in str(audit.details)
    assert verify_approval(db, owner, PinApproval(owner.user_id, "482916"))
    # The code works once.
    with pytest.raises(PinCodeRejected):
        set_approval_pin(db, owner, pin="730241", current_password=PASSWORD, email_code=code)
    assert notices(db, owner.user_id) == ["approval_pin_set"]


def test_the_code_is_stored_only_as_a_keyed_hash(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    code = ask_code(db, owner, outbox)
    token = pin_token(db, owner)
    assert token.token_hash == code_hash(code)
    assert token.token_hash != hashlib.sha256(code.encode()).hexdigest()  # H2
    assert code not in token.token_hash
    assert token.membership_id == membership_id(db, owner)
    assert token.max_attempts == CODE_MAX_ATTEMPTS
    assert len(code) == 8 and code.isdigit()
    requested = db.scalar(
        select(AuditEvent).where(AuditEvent.action == "pricing.approval_pin_code_requested")
    )
    assert code not in str(requested.details)


def test_codes_go_only_to_a_verified_email(db, shop, outbox) -> None:
    owner = with_password(db, shop.owner)
    with pytest.raises(JobError, match="Verify your email"):
        request_pin_code(db, owner)
    assert outbox.outbox == []


def test_only_approvers_can_ask_for_a_code(db, shop, outbox) -> None:
    for actor in (shop.disp, shop.billing):
        with pytest.raises(PermissionDenied, match="pricing.price_change.approve"):
            request_pin_code(db, verified(db, actor))


def test_five_tries_then_the_code_is_dead(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    code = ask_code(db, owner, outbox)
    wrong = f"{(int(code) + 1) % 10**8:08d}"
    for _ in range(CODE_MAX_ATTEMPTS):
        with pytest.raises(PinCodeRejected):
            set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=wrong)
    assert pin_token(db, owner).attempts == CODE_MAX_ATTEMPTS
    with pytest.raises(PinCodeRejected):
        set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=code)


def test_an_expired_code_is_refused(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    code = ask_code(db, owner, outbox)
    db.execute(
        update(AccountToken)
        .where(AccountToken.id == pin_token(db, owner).id)
        .values(expires_at=AccountToken.created_at)
    )
    with pytest.raises(PinCodeRejected):
        set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=code)


def test_a_newer_code_replaces_the_older_one(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    first = ask_code(db, owner, outbox)
    second = ask_code(db, owner, outbox)
    if first != second:
        with pytest.raises(PinCodeRejected):
            set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=first)
    set_approval_pin(db, owner, pin="482916", current_password=PASSWORD, email_code=second)


def test_a_code_works_only_for_its_own_user_and_membership(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    other = verified(
        db, ctx(db, member(db, shop.company, f"mgr-{uuid.uuid4().hex[:6]}@a.test", "owner"))
    )
    code = ask_code(db, owner, outbox)
    with pytest.raises(PinCodeRejected):
        set_approval_pin(db, other, pin="482916", current_password=PASSWORD, email_code=code)
    assert pin_token(db, owner).used_at is None


def test_three_codes_an_hour(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)
    for _ in range(3):
        request_pin_code(db, owner)
    with pytest.raises(JobError, match="Too many PIN codes"):
        request_pin_code(db, owner)


def test_a_wrong_code_try_is_committed_by_the_route(db, shop, outbox, monkeypatch) -> None:
    """The route must commit before re-raising, or a rolled-back try wouldn't count."""
    owner = verified(db, shop.owner)
    ask_code(db, owner, outbox)
    commits: list[int] = []
    monkeypatch.setattr(db, "commit", lambda: commits.append(pin_token(db, owner).attempts))
    body = PinIn(pin="482916", current_password=PASSWORD, email_code="00000000")
    with pytest.raises(PinCodeRejected):
        routes_pricing.set_pin(body, owner, db)
    assert commits == [1]


def test_a_failed_send_is_audited_without_the_code(db, shop, outbox) -> None:
    owner = verified(db, shop.owner)

    email, code, hashed = request_pin_code(db, owner)
    outbox.fail_with = "timeout"
    pin_recovery.send_pin_code(owner.user_id, owner.company_id, email, code, hashed)
    failed = db.scalar(select(AuditEvent).where(AuditEvent.action == "mail.delivery_failed"))
    assert failed.details == {"message": "pin_code", "error": "timeout"}
    assert code not in str(failed.details)


# ------------------------------------------------------------------ notices


def test_revoking_a_pin_tells_the_holder_who_did_it(db, shop) -> None:
    owner = with_password(db, shop.owner)
    holder = with_password(
        db, ctx(db, member(db, shop.company, f"mgr-{uuid.uuid4().hex[:6]}@a.test", "owner"))
    )
    set_approval_pin(db, holder, pin="482916", current_password=PASSWORD)
    revoke_approval_pin(
        db, owner, membership_id=membership_id(db, holder), reason="Left the pricing team"
    )
    assert notices(db, holder.user_id) == ["approval_pin_set", "approval_pin_revoked"]
    row = db.scalar(
        select(PendingNotification).where(
            PendingNotification.user_id == holder.user_id,
            PendingNotification.kind == "approval_pin_revoked",
        )
    )
    owner_email = db.get(User, owner.user_id).email
    assert row.payload["by"] == owner_email and row.payload["company"] == shop.company.name
    subject, text = render(row.kind, row.payload)
    assert owner_email in text and shop.company.name in text and "removed" in subject
    with pytest.raises(PriceApprovalFailed):
        verify_approval(db, owner, PinApproval(holder.user_id, "482916"))


def test_notices_never_carry_a_link_or_more_than_one_line_of_a_fact() -> None:
    _, text = render(
        "approval_pin_revoked",
        {"at": "2026-12-15T01:00:00+00:00", "company": "Evil https://x.test", "by": "a\nb"},
    )
    assert "://" not in text and "your company" in text and "a b" in text


def test_every_notice_kind_renders() -> None:
    from app.notifications import NOTICES

    for kind in NOTICES:
        subject, text = render(kind, {"at": "2026-12-15T01:00:00+00:00"})
        assert subject and "{" not in text and "December 15, 2026" in text


def test_a_support_mfa_reset_queues_a_notice_without_mail_settings(db, shop) -> None:
    from app.models import UserTotp

    user = db.get(User, shop.owner.user_id)
    db.add(UserTotp(user_id=user.id, secret_ciphertext=b"x" * 40))
    db.flush()
    reset_user_mfa(db, email=user.email, reason="Verified by phone call to the owner")
    assert "mfa_reset_by_support" in notices(db, user.id)


# ------------------------------------------------------------------ email verification


def signed_in(db: Session, user: User) -> tuple[TestClient, str]:
    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS = {ORIGIN}
    auth.COOKIE_SECURE = True
    auth.COOKIE_NAME = "__Host-stm_session"
    client = TestClient(app, base_url=ORIGIN)
    pre = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    login = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre},
        json={"email": user.email, "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    return client, login.json()["csrf_token"]


def fresh_user(db: Session) -> User:
    from app.auth import password_hash

    user = User(
        email=f"verify-{uuid.uuid4().hex[:12]}@example.test",
        display_name="Verify Tester",
        password_hash=password_hash.hash(PASSWORD),
    )
    db.add(user)
    db.flush()
    return user


def test_verifying_an_email_by_link(db, outbox) -> None:
    user = fresh_user(db)
    client, csrf = signed_in(db, user)
    assert client.get("/api/v1/auth/me").json()["email_verified"] is False
    no_csrf = client.post("/api/v1/auth/email/verify-request", headers={"Origin": ORIGIN})
    assert no_csrf.status_code == 403
    sent = client.post(
        "/api/v1/auth/email/verify-request", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}
    )
    assert sent.status_code == 202, sent.text
    assert outbox.outbox[-1].to == user.email
    token = VERIFY_LINK.search(outbox.outbox[-1].text).group(1)
    token_row = db.scalar(select(AccountToken).where(AccountToken.user_id == user.id))
    assert token_row.purpose == "email_verify" and token not in token_row.token_hash

    pre = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    bad = client.post(
        "/api/v1/auth/email/verify",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre},
        json={"token": "not-a-real-token"},
    )
    assert bad.status_code == 400
    ok = client.post(
        "/api/v1/auth/email/verify",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre},
        json={"token": token},
    )
    assert ok.status_code == 200, ok.text
    db.refresh(user)
    assert user.email_verified_at is not None
    assert client.get("/api/v1/auth/me").json()["email_verified"] is True
    replay = client.post(
        "/api/v1/auth/email/verify",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": pre},
        json={"token": token},
    )
    assert replay.status_code == 400
    again = client.post(
        "/api/v1/auth/email/verify-request", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf}
    )
    assert again.json()["detail"] == email_verify.ALREADY


def test_verify_request_with_mail_off_says_so(db) -> None:
    user = fresh_user(db)
    client, csrf = signed_in(db, user)
    try:
        answer = client.post(
            "/api/v1/auth/email/verify-request",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        )
        assert answer.status_code == 409 and answer.json()["detail"] == email_verify.MAIL_OFF
    finally:
        app.dependency_overrides.clear()


def test_verify_requests_are_limited_per_account(db, outbox) -> None:
    user = fresh_user(db)
    client, csrf = signed_in(db, user)
    codes = [
        client.post(
            "/api/v1/auth/email/verify-request",
            headers={"Origin": ORIGIN, "X-CSRF-Token": csrf},
        ).status_code
        for _ in range(4)
    ]
    assert codes == [202, 202, 202, 429]
    # Only the newest link still works.
    live = db.scalars(
        select(AccountToken).where(AccountToken.user_id == user.id, AccountToken.used_at.is_(None))
    ).all()
    assert len(live) == 1


def test_two_parallel_uses_of_one_code_only_one_wins(pg_engine) -> None:
    """Real committed rows on two connections: the row lock lets exactly one use through."""
    import threading
    from types import SimpleNamespace

    from app.account_tokens import issue, new_pin_code
    from app.models import Company, CompanyMembership
    from app.price_approval import CODE_TTL, _consume_pin_code

    code, hashed = new_pin_code()
    tag = uuid.uuid4().hex[:12]
    with Session(pg_engine) as setup:
        company = Company(name=f"Race {tag}", slug=f"race-{tag}")
        user = User(email=f"pin-race-{tag}@example.test", display_name="Race", password_hash="x")
        setup.add_all([company, user])
        setup.flush()
        membership = CompanyMembership(company_id=company.id, user_id=user.id, status="active")
        setup.add(membership)
        setup.flush()
        ids = SimpleNamespace(user_id=user.id, membership_id=membership.id, company_id=company.id)
        issue(
            setup,
            user_id=user.id,
            membership_id=membership.id,
            purpose=TokenPurpose.PIN_RESET,
            token_hash=hashed,
            ttl=CODE_TTL,
            max_attempts=5,
        )
        setup.commit()
    results: list[bool] = []
    barrier = threading.Barrier(2)

    def use() -> None:
        with Session(pg_engine) as session:
            barrier.wait()
            results.append(_consume_pin_code(session, ids, code))
            session.commit()

    try:
        threads = [threading.Thread(target=use) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert sorted(results) == [False, True]
    finally:
        with pg_engine.begin() as conn:
            conn.execute(delete(AccountToken).where(AccountToken.user_id == ids.user_id))
            conn.execute(delete(CompanyMembership).where(CompanyMembership.id == ids.membership_id))
            conn.execute(delete(User).where(User.id == ids.user_id))
            conn.execute(delete(Company).where(Company.id == ids.company_id))

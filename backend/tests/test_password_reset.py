"""Password reset by emailed link (app.password_reset), the outbox (app.notifications),
the Resend mailer (app.mail) and the strict-environment mail settings (app.config_check).

Rate-limit rows are committed on their own connection, so each test signs up a fresh
email address and the per-IP counters for the test client are cleared around every test.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.orm import Session

from app import auth, mail, notifications, password_reset
from app.account_models import AccountToken, NoticeStatus, PendingNotification, TokenPurpose
from app.account_tokens import link_hash
from app.auth import password_hash
from app.config_check import problems
from app.db import get_db
from app.main import app
from app.models import AuditEvent, AuthRateLimit, User, UserSession
from app.rate_limits import limit_key

OLD_PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a brand new long passphrase"
ORIGIN = "https://testserver"
TOKEN_IN_LINK = re.compile(r"https://app\.example\.test/reset-password#token=([A-Za-z0-9_-]+)")


def _ip_keys() -> list[str]:
    return [
        limit_key("pwreset-ip", "testclient"),
        limit_key("pwreset-complete-ip", "testclient"),
        auth._login_rate_limit_keys("", "testclient")["ip"],
    ]


def _clear_ip_limits(db: Session) -> None:
    with db.get_bind().engine.begin() as conn:
        conn.execute(delete(AuthRateLimit).where(AuthRateLimit.key_hash.in_(_ip_keys())))


@pytest.fixture
def outbox(db: Session, monkeypatch: pytest.MonkeyPatch) -> Iterator[mail.MemoryMailer]:
    mailer = mail.MemoryMailer()
    mail.set_mailer(mailer)
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.test")
    # Background work shares the test's connection, inside its own savepoint.
    factory = lambda: Session(bind=db.connection(), join_transaction_mode="create_savepoint")  # noqa: E731
    monkeypatch.setattr(password_reset, "session_factory", factory)
    _clear_ip_limits(db)
    yield mailer
    _clear_ip_limits(db)
    mail.set_mailer(None)
    app.dependency_overrides.clear()


def client_for(db: Session) -> TestClient:
    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS = {ORIGIN}
    auth.COOKIE_SECURE = True
    auth.COOKIE_NAME = "__Host-stm_session"
    return TestClient(app, base_url=ORIGIN)


def make_user(db: Session) -> User:
    user = User(
        email=f"reset-{uuid.uuid4().hex[:12]}@example.test",
        display_name="Reset Tester",
        password_hash=password_hash.hash(OLD_PASSWORD),
    )
    db.add(user)
    db.flush()
    return user


def headers(client: TestClient, origin: str = ORIGIN) -> dict[str, str]:
    token = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    return {"Origin": origin, "X-Pre-Auth-CSRF": token}


def ask(client: TestClient, email: str):
    return client.post(
        "/api/v1/auth/password-reset/request", headers=headers(client), json={"email": email}
    )


def complete(client: TestClient, token: str, password: str = NEW_PASSWORD):
    return client.post(
        "/api/v1/auth/password-reset/complete",
        headers=headers(client),
        json={"token": token, "new_password": password},
    )


def login(client: TestClient, email: str, password: str):
    return client.post(
        "/api/v1/auth/login", headers=headers(client), json={"email": email, "password": password}
    )


def link_token(message: mail.Message) -> str:
    found = TOKEN_IN_LINK.search(message.text)
    assert found, message.text
    return found.group(1)


def tokens(db: Session, user: User) -> list[AccountToken]:
    db.expire_all()
    return list(
        db.scalars(
            select(AccountToken).where(
                AccountToken.user_id == user.id,
                AccountToken.purpose == TokenPurpose.PASSWORD_RESET.value,
            )
        )
    )


# ------------------------------------------------------------------ asking for a link


def test_request_sends_a_30_minute_single_use_link_by_fragment(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    response = ask(client, user.email.upper())  # addresses are matched case-insensitively
    assert response.status_code == 202
    assert response.json() == {"detail": password_reset.ACCEPTED}
    assert len(outbox.outbox) == 1
    message = outbox.outbox[0]
    assert message.to == user.email
    token = link_token(message)
    assert "?" not in message.text.split("reset-password")[1].split()[0]  # never a query
    [row] = tokens(db, user)
    assert row.token_hash == link_hash(token)  # only the hash is stored
    assert token not in row.token_hash
    ttl = db.scalar(
        select(AccountToken.expires_at - AccountToken.created_at).where(AccountToken.id == row.id)
    )
    assert 29 * 60 <= ttl.total_seconds() <= 31 * 60
    assert message.idempotency_key.startswith("password-reset/")
    assert db.scalar(
        select(AuditEvent.action).where(
            AuditEvent.target_id == str(user.id),
            AuditEvent.action == "auth.password_reset_requested",
        )
    )


def test_unknown_inactive_and_known_addresses_get_the_same_answer(db, outbox) -> None:
    known = make_user(db)
    inactive = make_user(db)
    inactive.is_active = False
    db.flush()
    client = client_for(db)
    answers = [
        ask(client, email)
        for email in (known.email, inactive.email, f"nobody-{uuid.uuid4().hex}@example.test")
    ]
    assert {r.status_code for r in answers} == {202}
    assert len({r.text for r in answers}) == 1
    assert [m.to for m in outbox.outbox] == [known.email]
    assert tokens(db, inactive) == []


def test_a_poisoned_host_header_never_changes_the_link(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    response = client.post(
        "/api/v1/auth/password-reset/request",
        headers={
            **headers(client),
            "X-Forwarded-Host": "attacker.example",
            "Forwarded": "host=attacker.example",
        },
        json={"email": user.email},
    )
    assert response.status_code == 202
    assert "attacker" not in outbox.outbox[0].text
    link_token(outbox.outbox[0])  # still the configured base URL


def test_the_response_path_never_looks_up_the_account(db, outbox, monkeypatch) -> None:
    """M1: the lookup happens only in the background task, after the answer."""
    from sqlalchemy import event

    user = make_user(db)
    client = client_for(db)
    queued: list[tuple] = []
    monkeypatch.setattr(password_reset, "send_reset_link", lambda *a: queued.append(a))
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement)

    engine = db.get_bind().engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert ask(client, user.email).status_code == 202
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert queued == [(user.email, limit_key("pwreset-requester", "testclient"))]
    assert not [s for s in statements if "FROM users" in s or "account_tokens" in s]
    assert outbox.outbox == []


def test_no_link_is_made_while_mail_is_off(db, outbox) -> None:
    mail.set_mailer(mail.DisabledMailer())
    user = make_user(db)
    assert ask(client_for(db), user.email).status_code == 202
    assert tokens(db, user) == []


def test_request_needs_the_origin_and_pre_auth_token(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    no_token = client.post(
        "/api/v1/auth/password-reset/request",
        headers={"Origin": ORIGIN},
        json={"email": user.email},
    )
    wrong_origin = client.post(
        "/api/v1/auth/password-reset/request",
        headers=headers(client, origin="https://attacker.example"),
        json={"email": user.email},
    )
    assert no_token.status_code == 403
    assert wrong_origin.status_code == 403
    assert outbox.outbox == []


def test_fourth_request_in_an_hour_is_answered_the_same_but_sends_nothing(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    try:
        answers = [ask(client, user.email) for _ in range(4)]
        assert [r.status_code for r in answers] == [202] * 4
        assert len({r.text for r in answers}) == 1
        assert len(outbox.outbox) == 3
    finally:
        with db.get_bind().engine.begin() as conn:
            conn.execute(
                delete(AuthRateLimit).where(
                    AuthRateLimit.key_hash == limit_key("pwreset-email", user.email)
                )
            )


def test_a_new_link_cancels_the_older_one(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    ask(client, user.email)
    ask(client, user.email)
    first, second = (link_token(m) for m in outbox.outbox)
    assert complete(client, first).status_code == 400
    assert complete(client, second).status_code == 200


def test_a_failed_send_is_audited_without_the_link(db, outbox) -> None:
    outbox.fail_with = "422:validation_error"
    user = make_user(db)
    assert ask(client_for(db), user.email).status_code == 202
    details = db.scalar(
        select(AuditEvent.details).where(
            AuditEvent.target_id == str(user.id), AuditEvent.action == "mail.delivery_failed"
        )
    )
    assert details == {"message": "password_reset", "error": "422:validation_error"}


# ------------------------------------------------------------------ using the link


def test_reset_changes_the_password_and_signs_out_everywhere(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    assert login(client, user.email, OLD_PASSWORD).status_code == 200
    ask(client, user.email)
    token = link_token(outbox.outbox[-1])

    response = complete(client, token)
    assert response.status_code == 200

    db.expire_all()
    sessions = list(db.scalars(select(UserSession).where(UserSession.user_id == user.id)))
    assert sessions and all(s.revoked_at is not None for s in sessions)
    assert {s.revoke_reason for s in sessions} == {"password_reset"}
    assert db.get(User, user.id).email_verified_at is not None
    audit = db.scalar(
        select(AuditEvent).where(
            AuditEvent.target_id == str(user.id), AuditEvent.action == "auth.password_reset"
        )
    )
    assert audit.details == {"sessions_revoked": len(sessions)}

    # The "password changed" notice went out through the outbox after the response.
    notice = db.scalar(select(PendingNotification).where(PendingNotification.user_id == user.id))
    assert notice.status == NoticeStatus.SENT.value
    sent = outbox.outbox[-1]
    assert sent.subject == "Your Smarter Tow password was changed"
    assert sent.idempotency_key == f"notice/{notice.id}"

    assert login(client, user.email, OLD_PASSWORD).status_code == 401
    assert login(client, user.email, NEW_PASSWORD).status_code == 200


def test_a_link_works_once(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    ask(client, user.email)
    token = link_token(outbox.outbox[-1])
    assert complete(client, token).status_code == 200
    again = complete(client, token, "another long passphrase here")
    assert again.status_code == 400
    assert again.json()["detail"] == password_reset.INVALID_LINK


def test_expired_and_made_up_links_are_refused_alike(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    ask(client, user.email)
    token = link_token(outbox.outbox[-1])
    db.execute(
        update(AccountToken)
        .where(AccountToken.user_id == user.id)
        .values(expires_at=text("now() - interval '1 second'"))
    )
    expired = complete(client, token)
    made_up = complete(client, "x" * 43)
    assert expired.status_code == made_up.status_code == 400
    assert expired.json() == made_up.json()


def test_a_weak_password_is_refused_and_the_link_still_works(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    ask(client, user.email)
    token = link_token(outbox.outbox[-1])
    assert complete(client, token, "short").status_code == 422
    assert complete(client, token, user.email).status_code == 422
    assert complete(client, token).status_code == 200


def test_completion_needs_the_origin_and_pre_auth_token(db, outbox) -> None:
    user = make_user(db)
    client = client_for(db)
    ask(client, user.email)
    token = link_token(outbox.outbox[-1])
    refused = client.post(
        "/api/v1/auth/password-reset/complete",
        headers={"Origin": ORIGIN},
        json={"token": token, "new_password": NEW_PASSWORD},
    )
    assert refused.status_code == 403
    assert complete(client, token).status_code == 200  # the refused call didn't use it


def test_guessing_links_is_rate_limited_per_address(db, outbox) -> None:
    client = client_for(db)
    codes = [complete(client, f"guess-{i:040d}").status_code for i in range(11)]
    assert codes[:10] == [400] * 10
    assert codes[10] == 429


# ------------------------------------------------------------------ the outbox


def test_outbox_backs_off_then_gives_up_and_audits(db, outbox) -> None:
    user = make_user(db)
    notifications.queue_notice(db, user_id=user.id, kind="password_changed", payload={})
    db.flush()
    outbox.fail_with = "500:internal_server_error"
    factory = password_reset.session_factory
    for attempt in range(1, notifications.MAX_ATTEMPTS + 1):
        db.execute(update(PendingNotification).values(next_attempt_at=text("now()")))
        assert notifications.deliver_due(factory, outbox) == 0
        db.expire_all()
        notice = db.scalar(
            select(PendingNotification).where(PendingNotification.user_id == user.id)
        )
        assert notice.attempts == attempt
    assert notice.status == NoticeStatus.FAILED.value
    assert db.scalar(
        select(AuditEvent.action).where(
            AuditEvent.target_id == str(user.id), AuditEvent.action == "mail.delivery_failed"
        )
    )


def test_unknown_notice_kinds_are_refused(db) -> None:
    with pytest.raises(ValueError):
        notifications.queue_notice(db, user_id=uuid.uuid4(), kind="anything", payload={})


# ------------------------------------------------------------------ the Resend mailer


def _resend(handler) -> mail.ResendMailer:
    return mail.ResendMailer(
        "re_test_key_not_real_123456",
        "Smarter Tow <no-reply@example.test>",
        transport=httpx.MockTransport(handler),
    )


def test_resend_mailer_sends_with_the_key_and_idempotency_key() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "email-id"})

    _resend(handler).send(
        mail.Message(to="a@example.test", subject="Hi", text="Body", idempotency_key="k/1")
    )
    [request] = seen
    assert str(request.url) == mail.RESEND_URL
    assert request.headers["Authorization"] == "Bearer re_test_key_not_real_123456"
    assert request.headers["Idempotency-Key"] == "k/1"
    assert json.loads(request.content) == {
        "from": "Smarter Tow <no-reply@example.test>",
        "to": ["a@example.test"],
        "subject": "Hi",
        "text": "Body",
    }


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (
            httpx.Response(422, json={"name": "validation_error", "message": "x"}),
            "422:validation_error",
        ),
        (
            httpx.Response(409, json={"name": "concurrent_idempotent_requests"}),
            "409:concurrent_idempotent_requests",
        ),
        (httpx.Response(500, text="<html>oops</html>"), "500:http_error"),
        (httpx.Response(429, json={"name": "rate limit; DROP"}), "429:http_error"),
    ],
)
def test_resend_errors_become_short_safe_kinds(response, kind) -> None:
    with pytest.raises(mail.MailDeliveryError) as exc:
        _resend(lambda _request: response).send(
            mail.Message(to="a@example.test", subject="s", text="t", idempotency_key="k")
        )
    assert exc.value.kind == kind


def test_resend_network_errors_hide_details_and_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom with secret details", request=request)

    mailer = _resend(handler)
    with pytest.raises(mail.MailDeliveryError) as exc:
        mailer.send(mail.Message(to="a@example.test", subject="s", text="t", idempotency_key="k"))
    assert exc.value.kind == "network_error"
    assert exc.value.__cause__ is None
    assert "re_test" not in repr(mailer)


# ------------------------------------------------------------------ configuration


STRICT_BASE = {
    "APP_ENV": "production",
    "TRUSTED_ORIGINS": "https://app.example.test",
}


def _mail_problems(**extra: str) -> list[str]:
    return [
        p
        for p in problems({**STRICT_BASE, **extra}, "web")
        if "MAIL" in p or "RESEND" in p or "APP_BASE_URL" in p
    ]


def test_strict_environments_may_leave_mail_off() -> None:
    assert _mail_problems() == []
    assert _mail_problems(MAIL_PROVIDER="disabled") == []


def test_strict_environments_refuse_development_mailers_and_typos() -> None:
    assert _mail_problems(MAIL_PROVIDER="console")
    assert _mail_problems(MAIL_PROVIDER="memory")
    assert _mail_problems(MAIL_PROVIDER="sendgrid")


def test_resend_needs_a_key_a_sender_and_a_trusted_https_base_url() -> None:
    assert len(_mail_problems(MAIL_PROVIDER="resend")) == 3
    good = {
        "MAIL_PROVIDER": "resend",
        "RESEND_API_KEY": "re_" + "x" * 30,
        "RESEND_FROM_EMAIL": "Smarter Tow <no-reply@example.test>",
        "APP_BASE_URL": "https://app.example.test",
    }
    assert _mail_problems(**good) == []
    assert _mail_problems(**{**good, "APP_BASE_URL": "https://elsewhere.example"})
    assert _mail_problems(**{**good, "APP_BASE_URL": "http://app.example.test"})
    assert _mail_problems(**{**good, "APP_BASE_URL": "https://app.example.test/x"})


# ------------------------------------------------------------------ two uses at once


def test_two_parallel_uses_of_one_link_only_one_wins(pg_engine) -> None:
    """Real committed rows on two connections: the conditional UPDATE lets one through."""
    import threading
    from datetime import timedelta

    from app.account_tokens import consume_link, issue, new_link_token

    raw, hashed = new_link_token()
    with Session(pg_engine) as setup:
        user = User(
            email=f"race-{uuid.uuid4().hex[:12]}@example.test",
            display_name="Race",
            password_hash="x",
        )
        setup.add(user)
        setup.flush()
        user_id = user.id
        issue(
            setup,
            user_id=user_id,
            purpose=TokenPurpose.PASSWORD_RESET,
            token_hash=hashed,
            ttl=timedelta(minutes=30),
        )
        setup.commit()
    results: list[object] = []
    barrier = threading.Barrier(2)

    def use() -> None:
        with Session(pg_engine) as session:
            barrier.wait()
            results.append(consume_link(session, raw, TokenPurpose.PASSWORD_RESET))
            session.commit()

    try:
        threads = [threading.Thread(target=use) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert sorted(results, key=lambda r: r is None) == [user_id, None]
    finally:
        with pg_engine.begin() as conn:
            conn.execute(delete(AccountToken).where(AccountToken.user_id == user_id))
            conn.execute(delete(User).where(User.id == user_id))


def test_control_characters_in_the_email_get_a_422_not_a_server_error(db, outbox) -> None:
    client = client_for(db)
    response = client.post(
        "/api/v1/auth/password-reset/request",
        headers=headers(client),
        json={"email": "someone\x00@example.test"},
    )
    assert response.status_code == 422
    assert outbox.outbox == []

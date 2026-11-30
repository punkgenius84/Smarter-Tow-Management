# ruff: noqa: F811 - scratch-database fixtures are imported from tests.scratch_db
"""Support reset of two-factor (``python -m app.support_mfa_reset``) on scratch databases."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import totp
from app.bootstrap import bootstrap_first_owner
from app.mfa import _encrypt, _new_recovery_codes
from app.models import (
    AuditEvent,
    CompanyMembership,
    MembershipRole,
    MfaRecoveryCode,
    User,
    UserSession,
    UserTotp,
)
from app.support_mfa_reset import MfaResetError, MfaResetRefused, reset_user_mfa
from tests.scratch_db import BACKEND, count, scratch, scratch_url, template_db  # noqa: F401

PASSWORD = "Tow-truck horse battery 42"
ORIGIN = "https://testserver"
REASON = "Lost phone and recovery codes; identity confirmed by co-owner call-back"


def setup_owner(engine, *, enroll: bool = True) -> tuple[object, bytes | None]:
    with Session(engine) as s:
        result = bootstrap_first_owner(
            s,
            company_name="Acme Towing",
            company_slug="acme-towing",
            owner_email="owner@acme.example",
            owner_name="Pat Owner",
            password=PASSWORD,
        )
        secret = None
        if enroll:
            secret = totp.new_secret()
            s.add(
                UserTotp(
                    user_id=result.owner_user_id,
                    secret_ciphertext=_encrypt(result.owner_user_id, secret),
                    confirmed_at=func.now(),
                )
            )
            _new_recovery_codes(s, result.owner_user_id)
        s.commit()
        return result, secret


def add_user(engine, email: str, *, enroll: bool) -> None:
    with Session(engine) as s:
        user = User(email=email, display_name="Other")
        s.add(user)
        s.flush()
        if enroll:
            s.add(
                UserTotp(
                    user_id=user.id,
                    secret_ciphertext=_encrypt(user.id, totp.new_secret()),
                    confirmed_at=func.now(),
                )
            )
            _new_recovery_codes(s, user.id)
        s.commit()


@contextlib.contextmanager
def http_against(engine):
    from app import auth
    from app.db import get_db
    from app.main import app

    def override_db():
        s = Session(engine)
        try:
            yield s
        finally:
            s.close()

    saved = (auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE, auth.COOKIE_NAME)
    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE = {ORIGIN}, True
    auth.COOKIE_NAME = "__Host-stm_session"
    try:
        yield lambda: TestClient(app, base_url=ORIGIN)
    finally:
        app.dependency_overrides.clear()
        auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE, auth.COOKIE_NAME = saved


def login(client: TestClient) -> dict:
    preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/api/v1/auth/login",
        headers={"Origin": ORIGIN, "X-Pre-Auth-CSRF": preauth},
        json={"email": "owner@acme.example", "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()


def cli(url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "app.support_mfa_reset", *args],
        cwd=BACKEND,
        env={**os.environ, "DATABASE_URL": url},
        input="",
        capture_output=True,
        text=True,
    )


# ------------------------------------------------------------------ end to end


def test_reset_signs_out_everywhere_and_requires_new_enrollment(scratch_url, scratch) -> None:
    result, secret = setup_owner(scratch)
    company_path = f"/api/v1/companies/{result.company_id}/jobs"
    with http_against(scratch) as new_client:
        old = new_client()
        pending = login(old)
        assert pending["mfa_required"] is True
        verified = old.post(
            "/api/v1/auth/mfa/verify",
            headers={"Origin": ORIGIN, "X-CSRF-Token": pending["csrf_token"]},
            json={"code": totp.hotp(secret, totp.current_step())},
        )
        assert verified.status_code == 200
        assert old.get(company_path).status_code == 200  # a working admin session

        with Session(scratch) as s:
            before = (
                s.get(User, result.owner_user_id).password_hash,
                s.scalar(select(func.count()).select_from(CompanyMembership)),
                sorted(
                    s.execute(select(MembershipRole.membership_id, MembershipRole.role_id)).all()
                ),
            )
        done = cli(
            scratch_url,
            "--email",
            "OWNER@acme.example",
            "--reason",
            REASON,
            "--ticket",
            "SUP-1234",
            "--yes",
        )
        assert done.returncode == 0, done.stderr
        # The operator saw who it was before anything changed.
        assert "Pat Owner <owner@acme.example>" in done.stdout
        assert "two-factor: enrolled" in done.stdout and "Acme Towing (active)" in done.stdout
        # The verified session is live; the pending one was already spent by /verify.
        assert "sessions revoked:       1" in done.stdout

        assert old.get(company_path).status_code == 401  # signed out everywhere
        fresh = new_client()
        again = login(fresh)  # same password still works...
        assert again["mfa_required"] is False  # ...with no second factor any more
        blocked = fresh.get(company_path)
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "mfa_enrollment_required"
        setup = fresh.post(
            "/api/v1/auth/mfa/totp/setup",
            headers={"Origin": ORIGIN, "X-CSRF-Token": again["csrf_token"]},
            json={"current_password": PASSWORD},
        )
        assert setup.status_code == 200  # and can enroll a new authenticator

    with Session(scratch) as s:
        row = s.get(UserTotp, result.owner_user_id)  # the new, unconfirmed setup from above
        assert row is not None and row.confirmed_at is None
        assert s.scalar(select(func.count()).select_from(MfaRecoveryCode)) == 0
        user = s.get(User, result.owner_user_id)
        assert user.is_active  # account, password, memberships and roles untouched
        after = (
            user.password_hash,
            s.scalar(select(func.count()).select_from(CompanyMembership)),
            sorted(s.execute(select(MembershipRole.membership_id, MembershipRole.role_id)).all()),
        )
        assert after == before
        event = s.scalar(select(AuditEvent).where(AuditEvent.action == "support.mfa_reset"))
        assert event.target_id == str(result.owner_user_id)
        assert event.actor_user_id is None  # never attributed to the target user
        assert event.company_id is None and event.target_type == "user"
        assert "operator" in event.details
        assert event.details["reason"] == REASON and event.details["ticket"] == "SUP-1234"
        assert event.details["recovery_codes_removed"] == 10
        assert event.details["sessions_revoked"] == 1
        reasons = sorted(r or "live" for r in s.scalars(select(UserSession.revoke_reason)))
        # pending (spent by /verify), verified (revoked by the reset), and the fresh
        # post-reset sign-in, which is the only live one
        assert reasons == ["live", "mfa_completed", "mfa_support_reset"]


# ------------------------------------------------------------------ guards


def test_only_the_named_user_is_affected(scratch) -> None:
    result, _ = setup_owner(scratch)
    add_user(scratch, "other@acme.example", enroll=True)
    with Session(scratch) as s:
        reset_user_mfa(s, email="owner@acme.example", reason=REASON)
        s.commit()
    with Session(scratch) as s:
        other = s.scalar(select(User).where(User.email == "other@acme.example"))
        assert s.get(UserTotp, other.id) is not None
        left = s.scalar(
            select(func.count())
            .select_from(MfaRecoveryCode)
            .where(MfaRecoveryCode.user_id == other.id)
        )
        assert left == 10


@pytest.mark.parametrize(
    ("email", "enroll"), [("nobody@acme.example", True), ("owner@acme.example", False)]
)
def test_nothing_to_reset_is_refused(scratch_url, scratch, email, enroll) -> None:
    setup_owner(scratch, enroll=enroll)
    before = count(scratch, AuditEvent)
    done = cli(scratch_url, "--email", email, "--reason", REASON, "--yes")
    assert done.returncode == 2 and "Refused" in done.stderr
    assert count(scratch, AuditEvent) == before  # nothing written


def test_a_real_reason_is_required(scratch) -> None:
    setup_owner(scratch)
    for reason in ("", "   ", "lost it"):
        with Session(scratch) as s, pytest.raises(MfaResetError):
            reset_user_mfa(s, email="owner@acme.example", reason=reason)
    assert count(scratch, UserTotp) == 1


def test_confirmation_is_required_without_a_terminal(scratch_url, scratch) -> None:
    setup_owner(scratch)
    done = cli(scratch_url, "--email", "owner@acme.example", "--reason", REASON)
    assert done.returncode == 1 and "--yes" in done.stderr
    assert count(scratch, UserTotp) == 1


def test_a_failure_part_way_changes_nothing(scratch, monkeypatch) -> None:
    result, _ = setup_owner(scratch)
    with Session(scratch) as s:
        s.add(
            UserSession(
                user_id=result.owner_user_id,
                secret_hash="a" * 64,
                csrf_hash="b" * 64,
                idle_expires_at=func.now() + timedelta(minutes=30),
                absolute_expires_at=func.now() + timedelta(hours=12),
            )
        )
        s.commit()

    import app.support_mfa_reset as mod

    class Boom(Exception):
        pass

    def explode(*args, **kwargs):
        raise Boom()

    monkeypatch.setattr(mod, "AuditEvent", explode)
    with Session(scratch) as s:
        with pytest.raises(Boom):
            reset_user_mfa(s, email="owner@acme.example", reason=REASON)
        s.rollback()
    with Session(scratch) as s:
        assert s.get(UserTotp, result.owner_user_id) is not None
        assert s.scalar(select(func.count()).select_from(MfaRecoveryCode)) == 10
        assert s.scalar(select(UserSession.revoked_at)) is None


def test_reset_by_function_reports_what_it_did(scratch) -> None:
    result, _ = setup_owner(scratch)
    with Session(scratch) as s:
        outcome = reset_user_mfa(
            s,
            email=" Owner@ACME.example ",
            reason=REASON,
            operator={"operator": "ops", "operator_uid": 1000, "operator_claimed": None},
        )
        s.commit()
    assert outcome.user_id == result.owner_user_id
    assert (outcome.recovery_codes_removed, outcome.sessions_revoked) == (10, 0)
    with Session(scratch) as s, pytest.raises(MfaResetRefused):
        reset_user_mfa(s, email="owner@acme.example", reason=REASON)  # already reset


def test_unknown_arguments_are_never_echoed(scratch_url, scratch) -> None:
    setup_owner(scratch)
    secret = "Not-a-real-option-secret-99"
    done = cli(
        scratch_url,
        "--email",
        "owner@acme.example",
        "--reason",
        REASON,
        "--password",
        secret,
        "--yes",
    )
    assert done.returncode == 2  # argparse usage error
    assert secret not in done.stdout and secret not in done.stderr
    assert count(scratch, UserTotp) == 1


def test_unknown_user_is_refused_before_confirmation(scratch_url, scratch) -> None:
    setup_owner(scratch)
    done = cli(scratch_url, "--email", "nobody@acme.example", "--reason", REASON, "--yes")
    assert done.returncode == 2 and "No user has that email" in done.stderr
    assert "Reset two-factor for" not in done.stdout


# ------------------------------------------------------------------ operator attribution


def test_spoofed_environment_cannot_become_the_recorded_operator(scratch_url, scratch) -> None:
    """Review finding on #37: USER / USERNAME / SUDO_USER are caller-controlled."""
    import pwd

    setup_owner(scratch)
    real = pwd.getpwuid(os.geteuid()).pw_name
    env = {
        **os.environ,
        "DATABASE_URL": scratch_url,
        "USER": "mallory",
        "USERNAME": "mallory",
        "SUDO_USER": "alice",
    }
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "app.support_mfa_reset",
            "--email",
            "owner@acme.example",
            "--reason",
            REASON,
            "--yes",
        ],
        cwd=BACKEND,
        env=env,
        input="",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    with Session(scratch) as s:
        details = s.scalar(
            select(AuditEvent.details).where(AuditEvent.action == "support.mfa_reset")
        )
    assert details["operator"] == real != "mallory"  # what the OS vouches for
    assert details["operator_uid"] == os.geteuid()
    assert details["operator_claimed"] == {  # kept, but only as an unverified claim
        "SUDO_USER": "alice",
        "USER": "mallory",
        "USERNAME": "mallory",
    }


def test_operator_identity_never_falls_back_to_a_claim(monkeypatch) -> None:
    import app.operator_identity as ident

    monkeypatch.setattr(ident, "_verified_account", lambda: (None, None))
    monkeypatch.setenv("USER", "mallory")
    found = ident.operator_identity()
    assert found["operator"] is None and found["operator_uid"] is None
    assert found["operator_claimed"]["USER"] == "mallory"


# ------------------------------------------------------------------ races with sign-in


def _wait_until_blocked(engine, pid: int, timeout: float = 10.0) -> None:
    """Wait until backend ``pid`` is waiting on a lock (proves real contention)."""
    import time

    deadline = time.monotonic() + timeout
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            waiting = conn.execute(
                select(func.count())
                .select_from(text("pg_stat_activity"))
                .where(text("pid = :pid AND wait_event_type = 'Lock'")),
                {"pid": pid},
            ).scalar_one()
            if waiting:
                return
            time.sleep(0.05)
    raise AssertionError(f"backend {pid} never blocked on the lock")


def _verify_and_open_session(s: Session, user_id, secret: bytes) -> UserSession:
    """What POST /auth/mfa/verify does: check the code, then create a verified session."""
    from app.mfa import verify_second_factor

    user = s.get(User, user_id)
    verify_second_factor(s, user, code=totp.hotp(secret, totp.current_step()))
    session = UserSession(
        user_id=user_id,
        secret_hash=os.urandom(32).hex(),
        csrf_hash=os.urandom(32).hex(),
        idle_expires_at=func.now() + timedelta(minutes=30),
        absolute_expires_at=func.now() + timedelta(hours=12),
        mfa_verified_at=func.clock_timestamp(),
    )
    s.add(session)
    s.flush()
    return session


def test_race_reset_holds_the_lock_first(scratch) -> None:
    """Reset locks the enrollment; a sign-in verification waits, then finds no enrollment,
    so no session is ever verified against the old authenticator."""
    import threading

    from app.mfa import MfaError

    result, secret = setup_owner(scratch)
    outcome: dict = {}
    reset_session = Session(scratch)
    reset_user_mfa(reset_session, email="owner@acme.example", reason=REASON)  # holds the lock

    def verifier() -> None:
        with Session(scratch) as s:
            outcome["pid"] = s.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            try:
                _verify_and_open_session(s, result.owner_user_id, secret)
                s.commit()
                outcome["result"] = "verified"
            except MfaError:
                s.rollback()
                outcome["result"] = "no enrollment"

    ready = threading.Event()
    worker = threading.Thread(target=verifier)
    worker.start()
    ready.wait(10)
    _wait_until_blocked(scratch, outcome["pid"])  # really queued behind the reset
    reset_session.commit()
    reset_session.close()
    worker.join(20)
    assert outcome["result"] == "no enrollment"
    with Session(scratch) as s:
        live_verified = s.scalar(
            select(func.count())
            .select_from(UserSession)
            .where(
                UserSession.user_id == result.owner_user_id,
                UserSession.revoked_at.is_(None),
                UserSession.mfa_verified_at.is_not(None),
            )
        )
        assert live_verified == 0


def test_race_verification_holds_the_lock_first(scratch) -> None:
    """A sign-in verification locks the enrollment and creates its session; the reset waits,
    then revokes that very session when it proceeds."""
    import threading

    from app.mfa import session_satisfies_mfa

    result, secret = setup_owner(scratch)
    verify_session = Session(scratch)
    new = _verify_and_open_session(verify_session, result.owner_user_id, secret)  # holds lock
    new_id = new.id
    outcome: dict = {}

    def resetter() -> None:
        with Session(scratch) as s:
            outcome["pid"] = s.scalar(text("SELECT pg_backend_pid()"))
            ready.set()
            outcome["result"] = reset_user_mfa(s, email="owner@acme.example", reason=REASON)
            s.commit()

    ready = threading.Event()
    worker = threading.Thread(target=resetter)
    worker.start()
    ready.wait(10)
    _wait_until_blocked(scratch, outcome["pid"])  # the reset is queued behind sign-in
    verify_session.commit()  # the verified session now exists...
    verify_session.close()
    worker.join(20)
    assert outcome["result"].sessions_revoked == 1  # ...and the reset revoked it
    with Session(scratch) as s:
        session = s.get(UserSession, new_id)
        assert session.revoked_at is not None and session.revoke_reason == "mfa_support_reset"
        assert session.mfa_verified_at is None
        assert session_satisfies_mfa(s, session) is False
        assert s.get(UserTotp, result.owner_user_id) is None

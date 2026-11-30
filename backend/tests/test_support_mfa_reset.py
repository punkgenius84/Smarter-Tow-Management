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
from sqlalchemy import func, select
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
        outcome = reset_user_mfa(s, email=" Owner@ACME.example ", reason=REASON, operator="ops")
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

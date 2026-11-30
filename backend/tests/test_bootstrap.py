"""First-owner bootstrap (``python -m app.bootstrap``) against truly empty databases.

The shared test database accumulates committed rows from other tests (and audit rows can
never be deleted), so "first run on a brand-new database" can't be tested there. Each test
here gets its own scratch database, copied from a template that was set up the production
way: roles bootstrapped, migrated as the migrator, grants applied. The bootstrap then runs as
the restricted runtime role (``stm_app``), as the operator docs require.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.auth import password_hash
from app.bootstrap import BootstrapError, BootstrapRefused, bootstrap_first_owner
from app.models import (
    AuditEvent,
    Company,
    CompanyMembership,
    MembershipRole,
    PlatformAdminAssignment,
    Role,
    User,
)
from app.permission_catalog import COMPANY_PERMISSION_KEYS, ROLE_TEMPLATES

BACKEND = Path(__file__).resolve().parents[1]
PASSWORD = "Tow-truck horse battery 42"
GOOD = dict(
    company_name="Acme Towing",
    company_slug="acme-towing",
    owner_email="  Owner@Acme.Example  ",
    owner_name="Pat Owner",
    timezone="America/New_York",
)


def _with_db(url: str, name: str) -> str:
    return make_url(url).set(database=name).render_as_string(hide_password=False)


@pytest.fixture(scope="module")
def template_db() -> Iterator[str]:
    admin = os.getenv("STM_DB_ADMIN_URL")
    if not admin or not os.getenv("MIGRATION_DATABASE_URL"):
        pytest.skip("needs STM_DB_ADMIN_URL and MIGRATION_DATABASE_URL (set in CI)")
    name = f"stm_boot_tmpl_{uuid.uuid4().hex[:10]}"
    engine = create_engine(admin, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    env = {
        **os.environ,
        "STM_DB_ADMIN_URL": _with_db(admin, name),
        "MIGRATION_DATABASE_URL": _with_db(os.environ["MIGRATION_DATABASE_URL"], name),
        "DATABASE_URL": _with_db(os.environ["DATABASE_URL"], name),
    }
    try:
        for command in (
            [sys.executable, "-m", "app.db_roles", "bootstrap"],
            ["alembic", "upgrade", "head"],
            [sys.executable, "-m", "app.db_roles", "grant"],
        ):
            done = subprocess.run(command, cwd=BACKEND, env=env, capture_output=True, text=True)
            assert done.returncode == 0, (command, done.stderr[-2000:])
        yield name
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        engine.dispose()


@pytest.fixture
def scratch_url(template_db: str) -> Iterator[str]:
    """A brand-new, fully migrated, empty database; the runtime role's URL to it."""
    admin = create_engine(os.environ["STM_DB_ADMIN_URL"], isolation_level="AUTOCOMMIT")
    name = f"stm_boot_{uuid.uuid4().hex[:10]}"
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}" TEMPLATE "{template_db}"'))
    try:
        yield _with_db(os.environ["DATABASE_URL"], name)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def scratch(scratch_url: str) -> Iterator:
    engine = create_engine(scratch_url)
    yield engine
    engine.dispose()


def count(engine, model) -> int:
    with Session(engine) as s:
        return s.scalar(select(func.count()).select_from(model))


def run_bootstrap(engine, **overrides):
    with Session(engine) as s:
        result = bootstrap_first_owner(s, password=PASSWORD, **{**GOOD, **overrides})
        s.commit()
        return result


# ------------------------------------------------------------------ first run


def test_first_run_creates_company_roles_and_owner(scratch) -> None:
    result = run_bootstrap(scratch, operator="ops-admin")
    with Session(scratch) as s:
        company = s.get(Company, result.company_id)
        assert (company.name, company.slug, company.timezone, company.is_active) == (
            "Acme Towing",
            "acme-towing",
            "America/New_York",
            True,
        )
        user = s.get(User, result.owner_user_id)
        assert user.email == "owner@acme.example"  # normalized
        assert user.display_name == "Pat Owner" and user.is_active
        assert password_hash.verify(PASSWORD, user.password_hash)
        membership = s.get(CompanyMembership, result.membership_id)
        assert (membership.company_id, membership.user_id, membership.status) == (
            company.id,
            user.id,
            "active",
        )
        roles = {r.key for r in s.scalars(select(Role).where(Role.company_id == company.id))}
        assert roles == {t.key for t in ROLE_TEMPLATES}  # every template provisioned
        held = set(
            s.scalars(
                select(Role.key)
                .join(MembershipRole, MembershipRole.role_id == Role.id)
                .where(MembershipRole.membership_id == membership.id)
            )
        )
        assert held == {"owner"}
        from app.authz import effective_permissions
        from app.tenant import load_active_membership

        ctx = load_active_membership(s, user_id=user.id, company_id=company.id)
        assert effective_permissions(s, ctx) == COMPANY_PERMISSION_KEYS
        event = s.scalar(
            select(AuditEvent).where(AuditEvent.action == "platform.first_owner_bootstrapped")
        )
        assert event.company_id == company.id and event.details["operator"] == "ops-admin"
        assert event.details["owner_user_id"] == str(user.id)
    assert count(scratch, PlatformAdminAssignment) == 0  # no platform admin is invented


# ------------------------------------------------------------------ fail closed


def test_a_second_run_is_refused_and_changes_nothing(scratch) -> None:
    run_bootstrap(scratch)
    with pytest.raises(BootstrapRefused, match="already has companies"):
        run_bootstrap(scratch, company_slug="other-co", owner_email="x@other.example")
    assert count(scratch, Company) == 1 and count(scratch, User) == 1


@pytest.mark.parametrize("existing", ["user", "company", "platform_admin"])
def test_any_existing_identity_state_is_refused(scratch, existing) -> None:
    with Session(scratch) as s:
        if existing == "company":
            s.add(Company(name="Old", slug="old-co"))
        else:
            user = User(email="someone@old.example", display_name="Someone")
            s.add(user)
            s.flush()
            if existing == "platform_admin":
                s.add(PlatformAdminAssignment(user_id=user.id, role_key="super_admin"))
        s.commit()
    before = (count(scratch, Company), count(scratch, User))
    with pytest.raises(BootstrapRefused):
        run_bootstrap(scratch)
    assert (count(scratch, Company), count(scratch, User)) == before
    assert count(scratch, AuditEvent) == 0


def test_a_failure_part_way_leaves_nothing_behind(scratch, monkeypatch) -> None:
    import app.bootstrap as boot

    def explode(*args, **kwargs):
        raise RuntimeError("simulated failure after the company row was written")

    monkeypatch.setattr(boot, "provision_company_roles", explode)
    with Session(scratch) as s:
        with pytest.raises(RuntimeError):
            bootstrap_first_owner(s, password=PASSWORD, **GOOD)
        s.rollback()
    for model in (Company, User, CompanyMembership, Role, AuditEvent):
        assert count(scratch, model) == 0, model
    monkeypatch.undo()
    run_bootstrap(scratch)  # and a clean retry still works afterwards
    assert count(scratch, Company) == 1


def test_two_simultaneous_runs_cannot_both_succeed(scratch) -> None:
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def attempt(i: int) -> None:
        with Session(scratch) as s:
            barrier.wait()
            try:
                bootstrap_first_owner(
                    s,
                    password=PASSWORD,
                    **{
                        **GOOD,
                        "company_slug": f"race-{i}",
                        "owner_email": f"owner{i}@race.example",
                    },
                )
                s.commit()
                outcomes.append("created")
            except BootstrapRefused:
                s.rollback()
                outcomes.append("refused")

    threads = [threading.Thread(target=attempt, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(outcomes) == ["created", "refused"]
    assert count(scratch, Company) == 1 and count(scratch, User) == 1


# ------------------------------------------------------------------ input checks


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"password": "short-pw"}, "at least 12"),
        ({"password": "x" * 1025}, "at most 1024"),
        ({"password": "owner@acme.example"}, "can't be the email"),
        ({"company_slug": "Acme Towing"}, "slug"),
        ({"company_slug": "a"}, "slug"),
        ({"owner_email": "not-an-email"}, "email"),
        ({"timezone": "Mars/Olympus_Mons"}, "time zone"),
        ({"company_name": "   "}, "Company name"),
        ({"owner_name": ""}, "Owner name"),
    ],
)
def test_bad_input_is_refused_before_writing(scratch, override, message) -> None:
    password = override.pop("password", PASSWORD)
    with Session(scratch) as s:
        with pytest.raises(BootstrapError, match=message):
            bootstrap_first_owner(s, password=password, **{**GOOD, **override})
        s.rollback()
    assert count(scratch, Company) == 0 and count(scratch, User) == 0


# ------------------------------------------------------------------ the command line


def _cli(scratch_url: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": scratch_url}
    return subprocess.run(
        [sys.executable, "-m", "app.bootstrap", *args],
        cwd=BACKEND,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
    )


ARGS = [
    "--company-name",
    "Acme Towing",
    "--company-slug",
    "acme-towing",
    "--owner-email",
    "owner@acme.example",
    "--owner-name",
    "Pat Owner",
]


def test_cli_creates_the_owner_without_ever_showing_the_password(scratch_url, scratch) -> None:
    done = _cli(scratch_url, *ARGS, "--password-stdin", "--yes", stdin=PASSWORD + "\n")
    assert done.returncode == 0, done.stderr
    assert PASSWORD not in done.stdout and PASSWORD not in done.stderr
    assert "company_id" in done.stdout and "two-factor" in done.stdout
    with Session(scratch) as s:
        user = s.scalar(select(User))
        assert user.password_hash.startswith("$argon2") and PASSWORD not in user.password_hash
        assert password_hash.verify(PASSWORD, user.password_hash)
        details = str(s.scalar(select(AuditEvent.details)))
        assert PASSWORD not in details
    again = _cli(scratch_url, *ARGS, "--password-stdin", "--yes", stdin=PASSWORD + "\n")
    assert again.returncode == 2 and "Refused" in again.stderr


def test_cli_never_accepts_or_echoes_a_password_argument(scratch_url, scratch) -> None:
    secret = "Hunter2-but-longer!"
    done = _cli(scratch_url, *ARGS, "--password", secret, "--yes")
    assert done.returncode == 2  # argparse usage error
    assert secret not in done.stdout and secret not in done.stderr
    assert "never accepted on the command line" in done.stderr
    assert count(scratch, User) == 0


def test_cli_needs_explicit_confirmation_without_a_terminal(scratch_url, scratch) -> None:
    no_yes = _cli(scratch_url, *ARGS, stdin="")
    assert no_yes.returncode == 1 and "--yes" in no_yes.stderr
    stdin_no_yes = _cli(scratch_url, *ARGS, "--password-stdin", stdin=PASSWORD + "\n")
    assert stdin_no_yes.returncode == 1 and "--password-stdin requires --yes" in stdin_no_yes.stderr
    assert count(scratch, User) == 0


def test_cli_without_a_terminal_never_falls_back_to_getpass(scratch_url, scratch) -> None:
    """Review finding on #35: with no TTY, ``--yes`` alone must not reach ``getpass`` (which
    falls back to stdin and may echo). It refuses before reading anything."""
    secret = "Piped-in secret 123456"
    done = _cli(scratch_url, *ARGS, "--yes", stdin=secret + "\n")
    assert done.returncode == 1
    assert "--password-stdin" in done.stderr
    assert secret not in done.stdout and secret not in done.stderr
    assert "GetPassWarning" not in done.stderr and "echoed" not in done.stderr
    assert "Target database" not in done.stdout  # refused before doing anything else
    assert count(scratch, User) == 0 and count(scratch, Company) == 0


# ------------------------------------------------------------------ first login


def test_first_login_must_enroll_two_factor(scratch) -> None:
    from fastapi.testclient import TestClient

    from app import auth
    from app.db import get_db
    from app.main import app

    result = run_bootstrap(scratch)
    origin = "https://testserver"

    def override_db():
        s = Session(scratch)
        try:
            yield s
        finally:
            s.close()

    saved = (auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE, auth.COOKIE_NAME)
    app.dependency_overrides[get_db] = override_db
    auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE = {origin}, True
    auth.COOKIE_NAME = "__Host-stm_session"
    try:
        client = TestClient(app, base_url=origin)
        preauth = client.get("/api/v1/auth/csrf").json()["csrf_token"]
        login = client.post(
            "/api/v1/auth/login",
            headers={"Origin": origin, "X-Pre-Auth-CSRF": preauth},
            json={"email": "OWNER@acme.example", "password": PASSWORD},
        )
        assert login.status_code == 200, login.text
        assert login.json()["mfa_required"] is False  # nothing enrolled yet...
        companies = client.get("/api/v1/auth/companies")
        assert [c["company_id"] for c in companies.json()] == [str(result.company_id)]
        blocked = client.get(f"/api/v1/companies/{result.company_id}/jobs")
        assert blocked.status_code == 403  # ...so company access waits for setup
        assert blocked.json()["code"] == "mfa_enrollment_required"
        setup = client.post(
            "/api/v1/auth/mfa/totp/setup",
            headers={"Origin": origin, "X-CSRF-Token": login.json()["csrf_token"]},
            json={"current_password": PASSWORD},
        )
        assert setup.status_code == 200 and setup.json()["otpauth_uri"].startswith("otpauth://")
    finally:
        app.dependency_overrides.clear()
        auth.TRUSTED_ORIGINS, auth.COOKIE_SECURE, auth.COOKIE_NAME = saved

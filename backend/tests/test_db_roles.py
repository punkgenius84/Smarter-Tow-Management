"""Database role separation tests (ADR-0007 Phase 1).

CI runs the suite as the unprivileged runtime role (`DATABASE_URL`) with
`STM_EXPECT_APP_ROLE=1`; the role-specific checks are skipped in single-role local setups.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from app.db_roles import _ident, app_role, bootstrap, migrator_role, runtime_role_problems

EXPECT_APP_ROLE = os.getenv("STM_EXPECT_APP_ROLE") == "1"
needs_app_role = pytest.mark.skipif(
    not EXPECT_APP_ROLE, reason="Set STM_EXPECT_APP_ROLE=1 when DATABASE_URL is the app role."
)


@needs_app_role
def test_runtime_role_is_unprivileged(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        assert runtime_role_problems(conn) == []


@needs_app_role
@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TABLE stm_should_not_exist (id int)",
        "ALTER TABLE audit_events DISABLE TRIGGER audit_events_append_only",
        "UPDATE audit_events SET action = 'tampered'",
        "DELETE FROM audit_events",
        "TRUNCATE audit_events",
        "DROP TABLE companies",
    ],
)
def test_runtime_role_cannot_run_ddl_or_tamper_with_audit(pg_engine: Engine, statement: str):
    with pg_engine.connect() as conn, pytest.raises(DBAPIError) as exc:
        with conn.begin():
            conn.execute(text(statement))
    message = str(exc.value).lower()
    assert "permission denied" in message or "must be owner" in message


@needs_app_role
def test_runtime_role_can_still_append_audit_events(pg_engine: Engine) -> None:
    with pg_engine.connect() as conn:
        trans = conn.begin()
        conn.execute(
            text(
                "INSERT INTO audit_events (id, action, target_type, target_id) "
                "VALUES (gen_random_uuid(), 'role.test', 'test', 't')"
            )
        )
        trans.rollback()


@pytest.mark.skipif(
    not os.getenv("MIGRATION_DATABASE_URL"), reason="MIGRATION_DATABASE_URL not set."
)
def test_check_flags_the_owner_role_as_unsafe() -> None:
    engine = create_engine(os.environ["MIGRATION_DATABASE_URL"])
    try:
        with engine.connect() as conn:
            problems = runtime_role_problems(conn)
    finally:
        engine.dispose()
    assert any("owns" in p for p in problems)


@pytest.mark.parametrize("name", ['stm"; DROP ROLE x; --', "Stm_App", "1app", "a" * 64, ""])
def test_identifier_validation_rejects_unsafe_names(name: str) -> None:
    with pytest.raises(ValueError):
        _ident(name)


# ---------------------------------------------------------------- role memberships
# These run as the bootstrap admin inside a transaction that is always rolled back
# (GRANT/REVOKE role and SET ROLE are transactional), so the shared roles are untouched.

ADMIN_URL = os.getenv("STM_DB_ADMIN_URL")
needs_admin = pytest.mark.skipif(
    not (ADMIN_URL and EXPECT_APP_ROLE), reason="STM_DB_ADMIN_URL and the app role required."
)


@pytest.fixture
def admin_conn():
    engine = create_engine(ADMIN_URL)
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()


def _problems_as(conn, role: str) -> list[str]:
    conn.execute(text(f"SET LOCAL ROLE {_ident(role)}"))
    try:
        return runtime_role_problems(conn)
    finally:
        conn.execute(text("RESET ROLE"))


MEMBERSHIP_GRANTS = [
    "GRANT {migrator} TO {app}",
    "GRANT {migrator} TO {app} WITH INHERIT FALSE",  # no inheritance, but SET ROLE works
    "GRANT pg_write_all_data TO {app}",
    "GRANT pg_read_all_data TO {app}",
]


def _fmt(sql: str) -> str:
    return sql.format(migrator=_ident(migrator_role()), app=_ident(app_role()))


@needs_admin
@pytest.mark.parametrize("grant", MEMBERSHIP_GRANTS)
def test_check_detects_runtime_role_memberships(admin_conn, grant: str) -> None:
    assert _problems_as(admin_conn, app_role()) == []
    admin_conn.execute(text(_fmt(grant)))
    problems = _problems_as(admin_conn, app_role())
    assert any("is a member of" in p for p in problems), problems


@needs_admin
def test_check_detects_transitive_membership(admin_conn) -> None:
    admin_conn.execute(text("CREATE ROLE stm_probe_middle NOLOGIN"))
    admin_conn.execute(text(_fmt("GRANT {migrator} TO stm_probe_middle")))
    admin_conn.execute(text(_fmt("GRANT stm_probe_middle TO {app}")))
    problems = _problems_as(admin_conn, app_role())
    joined = " ".join(problems)
    assert "stm_probe_middle" in joined and migrator_role() in joined, problems


@needs_admin
def test_bootstrap_strips_preexisting_memberships(admin_conn) -> None:
    for grant in MEMBERSHIP_GRANTS[::2]:
        admin_conn.execute(text(_fmt(grant)))
    assert _problems_as(admin_conn, app_role())
    bootstrap(
        admin_conn,
        database=admin_conn.execute(text("SELECT current_database()")).scalar_one(),
        migrator=migrator_role(),
        migrator_password=os.environ["STM_MIGRATOR_PASSWORD"],
        app=app_role(),
        app_password=os.environ["STM_APP_PASSWORD"],
    )
    assert _problems_as(admin_conn, app_role()) == []


# ------------------------------------------------- Azure Flexible Server-shaped bootstrap
# Azure's administrator is a CREATEROLE/CREATEDB non-superuser in a restricted
# azure_pg_admin role that owns schema public. Under PostgreSQL 16 it gets only ADMIN (no
# SET) on roles it creates, so a plain ALTER ... OWNER TO <new role> fails. This rebuilds
# that shape in a throwaway database and runs bootstrap as the simulated administrator.


@pytest.fixture
def azure_shaped_db():
    from sqlalchemy.engine import make_url

    name = "stm_azure_shape_test"
    root = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
    with root.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        conn.execute(text(f"CREATE DATABASE {name}"))
    engine = create_engine(make_url(ADMIN_URL).set(database=name))
    conn = engine.connect()
    trans = conn.begin()
    try:
        yield conn, name
    finally:
        trans.rollback()
        conn.close()
        engine.dispose()
        with root.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        root.dispose()


@needs_admin
def test_bootstrap_as_non_superuser_admin_with_restricted_public_owner(azure_shaped_db):
    conn, name = azure_shaped_db
    for sql in (
        "CREATE ROLE stm_az_restricted NOLOGIN",
        "CREATE ROLE stm_az_admin NOLOGIN CREATEROLE CREATEDB NOSUPERUSER",
        "GRANT stm_az_restricted TO stm_az_admin",
        f"ALTER DATABASE {name} OWNER TO stm_az_admin",
        "ALTER SCHEMA public OWNER TO stm_az_restricted",
        "SET LOCAL ROLE stm_az_admin",
    ):
        conn.execute(text(sql))
    bootstrap(
        conn,
        database=name,
        migrator="stm_az_migrator",
        migrator_password="m-secret",
        app="stm_az_app",
        app_password="a-secret",
    )
    conn.execute(text("RESET ROLE"))

    def one(sql: str):
        return conn.execute(text(sql)).scalar_one()

    assert one(f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = '{name}'") == (
        "stm_az_migrator"
    )
    # public is left with its restricted owner; the migrator can still run migrations.
    assert one("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'public'") == (
        "stm_az_restricted"
    )
    assert one("SELECT has_schema_privilege('stm_az_migrator', 'public', 'CREATE')")
    assert not one("SELECT has_schema_privilege('stm_az_app', 'public', 'CREATE')")
    assert not one("SELECT has_schema_privilege('public', 'public', 'CREATE')")
    # The app's USAGE is explicit, not inherited from PUBLIC's default.
    acl = one("SELECT array_to_string(nspacl, ',') FROM pg_namespace WHERE nspname = 'public'")
    assert any(entry.startswith("stm_az_app=U") for entry in acl.split(",")), acl
    # The temporary SET grant used to hand over ownership is gone again. (The creator keeps
    # PostgreSQL 16's automatic ADMIN membership, which allows neither SET nor INHERIT.)
    assert not one("SELECT pg_has_role('stm_az_admin', 'stm_az_migrator', 'SET')")
    assert not one("SELECT pg_has_role('stm_az_admin', 'stm_az_migrator', 'USAGE')")

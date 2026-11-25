"""Database role separation tests (ADR-0007 Phase 1).

CI runs the suite as the unprivileged runtime role (`DATABASE_URL`) with
`STM_EXPECT_APP_ROLE=1`; the role-specific checks are skipped in single-role local setups.
"""

import os

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from app.db_roles import _ident, runtime_role_problems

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

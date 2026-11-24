"""PostgreSQL-backed fixtures.

Tenant tests run against the schema produced by ``alembic upgrade head`` (CI applies it
before pytest), not ``Base.metadata.create_all``. Each test runs inside a transaction
that is rolled back, so tests never see each other's rows.
"""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session


@pytest.fixture(scope="session")
def pg_engine() -> Iterator[Engine]:
    url = os.getenv("DATABASE_URL")
    if not url or not url.startswith("postgresql"):
        pytest.fail(
            "DATABASE_URL must point to a PostgreSQL database migrated with "
            "`alembic upgrade head` (see backend/README.md)."
        )
    engine = create_engine(url)
    if "alembic_version" not in inspect(engine).get_table_names():
        pytest.fail("Database is not migrated; run `alembic upgrade head` first.")
    yield engine
    engine.dispose()


@pytest.fixture
def db(pg_engine: Engine) -> Iterator[Session]:
    connection = pg_engine.connect()
    outer = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        connection.close()

"""Scratch PostgreSQL databases for tests that need a truly empty, production-style database.

The shared test database accumulates committed rows from other tests (and audit rows can
never be deleted). Tests that need "a brand-new installation" get their own database,
copied from a template set up the production way: roles bootstrapped, migrated as the
migrator, grants applied. Code under test connects as the runtime role (``stm_app``).
Needs ``STM_DB_ADMIN_URL`` and ``MIGRATION_DATABASE_URL`` (both set in CI).
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

BACKEND = Path(__file__).resolve().parents[1]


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

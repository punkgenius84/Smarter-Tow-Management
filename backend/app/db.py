import os
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config_check import is_strict


class Base(DeclarativeBase):
    """Base class for application persistence models."""


_DEV_DATABASE_URL = (
    "postgresql+psycopg://smarter_tow:local_dev_only_change_me@localhost:5432/smarter_tow"
)
# Outside development and test there is no fallback to the local development database
# (issue #57). Without DATABASE_URL the engine points at an address that can never
# resolve: the web app refuses to start (``app.config_check`` in the lifespan), while the
# migration job, which imports the models but connects with MIGRATION_DATABASE_URL, still
# works without being handed the runtime role's credentials.
UNSET_DATABASE_URL = "postgresql+psycopg://unset@database-url-not-set.invalid/unset"
DATABASE_URL = os.getenv("DATABASE_URL") or (
    UNSET_DATABASE_URL if is_strict() else _DEV_DATABASE_URL
)

# A bounded connect timeout keeps a request (or a readiness probe) from hanging on an
# unreachable database host.
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    connect_args={"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "5"))},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    """Yield a request-scoped database session and always close it."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

import os
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    """Base class for application persistence models."""


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://smarter_tow:local_dev_only_change_me@localhost:5432/smarter_tow",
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

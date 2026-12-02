"""Classify database errors that mean "the database is unreachable right now".

Only these become ``503 Service Unavailable`` (``observability.install_request_context``).
Everything else, including integrity, programming, serialization and statement-timeout
errors, stays a generic ``500``: those are bugs or data problems, and calling them
"temporarily unavailable" would invite blind retries of requests that can't succeed.

A ``503`` here does **not** tell the client whether its write was committed. The
connection may have dropped after the commit and before the response. Clients must retry
only with the same idempotency key (ADR-0008), which makes a retry safe either way.
"""

from __future__ import annotations

from sqlalchemy import exc as sa_exc

# SQLSTATE class 08 = connection exception. 57P01 admin_shutdown, 57P02 crash_shutdown,
# 57P03 cannot_connect_now (server starting up or promoting during failover).
_TRANSIENT_SQLSTATE_CLASSES = ("08",)
_TRANSIENT_SQLSTATES = frozenset({"57P01", "57P02", "57P03"})


def is_transient_database_error(exc: BaseException) -> bool:
    """True only for connection loss, a refused/timed-out connect, or pool exhaustion."""
    if isinstance(exc, sa_exc.TimeoutError):
        # Connection pool exhausted: no connection could be checked out in time.
        return True
    if not isinstance(exc, sa_exc.DBAPIError):
        return False
    if exc.connection_invalidated:
        # SQLAlchemy saw the connection die mid-use and discarded it.
        return True
    if not isinstance(exc, sa_exc.OperationalError):
        # InterfaceError, IntegrityError, ProgrammingError, DataError, ...: not transient.
        return False
    sqlstate = getattr(exc.orig, "sqlstate", None)
    if sqlstate is None:
        # Raised by the driver before the server answered: refused, unreachable, timed out.
        return True
    return sqlstate.startswith(_TRANSIENT_SQLSTATE_CLASSES) or sqlstate in _TRANSIENT_SQLSTATES

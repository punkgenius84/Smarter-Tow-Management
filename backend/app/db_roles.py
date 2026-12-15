"""Database role separation (ADR-0007 Phase 1).

Two login roles:

- **migrator** owns the schema and runs Alembic. Never used by the running app.
- **app** is the runtime role: not a superuser, not an owner, ``NOBYPASSRLS``, no DDL,
  and a member of **no other role** (membership would let it inherit or ``SET ROLE`` to
  privileges that defeat the separation). It gets DML on application tables, but only
  ``SELECT``/``INSERT`` on ``audit_events`` (append-only is then enforced by privileges
  *and* by the existing trigger).

Usage (passwords come from environment variables, never from the repository)::

    # once per environment, as a PostgreSQL admin (superuser or CREATEROLE + db owner)
    STM_DB_ADMIN_URL=... STM_MIGRATOR_PASSWORD=... STM_APP_PASSWORD=... \\
        python -m app.db_roles bootstrap
    # after every `alembic upgrade`, as the migrator
    MIGRATION_DATABASE_URL=... python -m app.db_roles grant
    # verify the runtime connection is unprivileged (also used at production startup)
    DATABASE_URL=... python -m app.db_roles check

Role names default to ``stm_migrator`` / ``stm_app`` and can be overridden with
``STM_MIGRATOR_ROLE`` / ``STM_APP_ROLE``.
"""

from __future__ import annotations

import os
import re
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine

APPEND_ONLY_TABLES = (
    "audit_events", "job_events", "pricing_snapshots", "job_measurements", "job_attachments",
    "truck_inspections", "truck_defects", "truck_defect_resolutions", "truck_maintenance",
    "truck_documents", "impound_records", "impound_events", "job_parties", "invoice_payments",
)
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class UnsafeRuntimeRole(RuntimeError):
    """The runtime database role has privileges that would defeat tenant/audit controls."""


def _ident(name: str) -> str:
    """Validate a role/database name before it is interpolated into DDL."""
    if not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return f'"{name}"'


def migrator_role() -> str:
    return os.getenv("STM_MIGRATOR_ROLE", "stm_migrator")


def app_role() -> str:
    return os.getenv("STM_APP_ROLE", "stm_app")


# ------------------------------------------------------------------ bootstrap


def bootstrap(
    conn: Connection,
    *,
    database: str,
    migrator: str,
    migrator_password: str,
    app: str,
    app_password: str,
) -> None:
    """Create/align both roles and hand the database and public schema to the migrator."""
    if not migrator_password or not app_password:
        raise ValueError("Both role passwords must be provided via environment variables.")
    if migrator == app:
        raise ValueError("Migrator and app roles must be different.")
    attrs = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
    for role, password in ((migrator, migrator_password), (app, app_password)):
        exists = conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
        ).scalar()
        verb = "ALTER" if exists else "CREATE"
        # CREATE/ALTER ROLE can't take bind parameters; let the server quote the literal.
        literal = conn.execute(text("SELECT quote_literal(:pw)"), {"pw": password}).scalar_one()
        conn.execute(text(f"{verb} ROLE {_ident(role)} WITH {attrs} PASSWORD {literal}"))
    _revoke_memberships(conn, app)
    # PostgreSQL 16: changing an owner requires being able to SET ROLE to the new owner.
    # A non-superuser admin (Azure Flexible Server's administrator) gets only ADMIN on
    # roles it creates, not SET, so grant SET temporarily and drop it again below.
    temporary_set = _grant_temporary_set(conn, migrator)
    conn.execute(text(f"ALTER DATABASE {_ident(database)} OWNER TO {_ident(migrator)}"))
    # Don't take ownership of schema public: on Azure it stays owned by the restricted
    # azure_pg_admin role. The migrator needs only USAGE and CREATE to run migrations;
    # on vanilla PostgreSQL 15+ it owns public anyway via pg_database_owner.
    conn.execute(text(f"GRANT USAGE, CREATE ON SCHEMA public TO {_ident(migrator)}"))
    conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
    conn.execute(text(f"REVOKE CREATE ON SCHEMA public FROM {_ident(app)}"))
    conn.execute(text(f"GRANT CONNECT ON DATABASE {_ident(database)} TO {_ident(app)}"))
    # Grant schema USAGE here, as the admin: on Azure the migrator doesn't own public, so
    # its later GRANT in apply_grants() is a no-op ("no privileges were granted") and the
    # app would otherwise depend on PUBLIC's default USAGE.
    conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {_ident(app)}"))
    # Objects created earlier by another role (e.g. a previous single-role setup) must be
    # owned by the migrator so the app role never owns anything.
    for (table,) in conn.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    ):
        conn.execute(text(f"ALTER TABLE public.{_ident(table)} OWNER TO {_ident(migrator)}"))
    for (seq,) in conn.execute(
        text("SELECT sequencename FROM pg_sequences WHERE schemaname = 'public'")
    ):
        conn.execute(text(f"ALTER SEQUENCE public.{_ident(seq)} OWNER TO {_ident(migrator)}"))
    if temporary_set:
        conn.execute(text(f"REVOKE {_ident(migrator)} FROM CURRENT_USER"))


def _grant_temporary_set(conn: Connection, role: str) -> bool:
    """Let a non-superuser admin SET ROLE to ``role`` (needed to hand it ownership).

    Returns True if a grant was added, so the caller can revoke it afterwards. Superusers
    and admins that can already SET ROLE to it need nothing.
    """
    can_set = conn.execute(
        text(
            "SELECT rolsuper OR pg_has_role(current_user, :r, 'SET') "
            "FROM pg_roles WHERE rolname = current_user"
        ),
        {"r": role},
    ).scalar_one()
    if can_set:
        return False
    conn.execute(text(f"GRANT {_ident(role)} TO CURRENT_USER WITH INHERIT FALSE, SET TRUE"))
    return True


def _revoke_memberships(conn: Connection, role: str) -> None:
    """Remove every role membership held by ``role`` (direct grants, any grantor).

    Upgrading a pre-existing environment must not leave the runtime role inheriting from,
    or able to ``SET ROLE`` to, the migrator, an admin, or a predefined role such as
    ``pg_write_all_data``. Names come from the catalog and are quoted by the server.
    """
    rows = conn.execute(
        text(
            "SELECT quote_ident(g.rolname), quote_ident(gr.rolname) "
            "FROM pg_auth_members m "
            "JOIN pg_roles g ON g.oid = m.roleid "
            "JOIN pg_roles gr ON gr.oid = m.grantor "
            "WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = :r)"
        ),
        {"r": role},
    ).all()
    for granted, grantor in rows:
        conn.execute(
            text(f"REVOKE {granted} FROM {_ident(role)} GRANTED BY {grantor} CASCADE")
        )


# ------------------------------------------------------------------ grants


def apply_grants(conn: Connection, *, app: str) -> None:
    """Idempotently grant runtime DML; restrict append-only tables. Run after migrations."""
    a = _ident(app)
    conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {a}"))
    conn.execute(text(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {a}"))
    conn.execute(
        text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {a}")
    )
    conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {a}"))
    for table in APPEND_ONLY_TABLES:
        exists = conn.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}).scalar()
        if exists:
            conn.execute(text(f"REVOKE UPDATE, DELETE, TRUNCATE ON public.{table} FROM {a}"))
    # Tables created later by the migrator get the same DML grants automatically; the
    # append-only revocations above must be re-applied by running `grant` after each
    # migration (CI does this).
    conn.execute(
        text(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {a}"
        )
    )
    conn.execute(
        text(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO {a}")
    )


# ------------------------------------------------------------------ runtime check


def runtime_role_problems(conn: Connection) -> list[str]:
    """Return reasons the current connection's role is unsafe for the running app."""
    problems: list[str] = []
    role, superuser, bypass, createrole, createdb, replication = conn.execute(
        text(
            "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
            "rolreplication FROM pg_roles WHERE rolname = current_user"
        )
    ).one()
    if superuser:
        problems.append(f"role {role} is a superuser")
    if bypass:
        problems.append(f"role {role} has BYPASSRLS")
    for flag, name in (
        (createrole, "CREATEROLE"),
        (createdb, "CREATEDB"),
        (replication, "REPLICATION"),
    ):
        if flag:
            problems.append(f"role {role} has {name}")
    if not superuser:
        # Effective membership, direct or transitive, with or without INHERIT: any of it
        # lets the role inherit privileges or SET ROLE to another role.
        memberships = conn.execute(
            text(
                "SELECT rolname FROM pg_roles "
                "WHERE rolname <> current_user AND pg_has_role(current_user, oid, 'MEMBER') "
                "ORDER BY rolname"
            )
        ).scalars().all()
        if memberships:
            problems.append(f"role {role} is a member of: {', '.join(memberships)}")
    owned = conn.execute(
        text(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' "
            "AND tableowner = current_user"
        )
    ).scalar()
    if owned:
        problems.append(f"role {role} owns {owned} table(s) in schema public")
    if conn.execute(text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")).scalar():
        problems.append(f"role {role} can CREATE in schema public (DDL)")
    for table in APPEND_ONLY_TABLES:
        exists = conn.execute(text("SELECT to_regclass(:t)"), {"t": f"public.{table}"}).scalar()
        if not exists:
            continue
        for priv in ("UPDATE", "DELETE", "TRUNCATE"):
            if conn.execute(
                text("SELECT has_table_privilege(current_user, :t, :p)"),
                {"t": f"public.{table}", "p": priv},
            ).scalar():
                problems.append(f"role {role} has {priv} on append-only table {table}")
    return problems


def assert_safe_runtime_role(engine: Engine) -> None:
    with engine.connect() as conn:
        problems = runtime_role_problems(conn)
    if problems:
        raise UnsafeRuntimeRole(
            "Unsafe runtime database role (see ADR-0007): " + "; ".join(problems)
        )


# ------------------------------------------------------------------ CLI


def _url(var: str) -> str:
    url = os.getenv(var)
    if not url:
        raise SystemExit(f"{var} is not set.")
    return url


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command == "bootstrap":
        engine = create_engine(_url("STM_DB_ADMIN_URL"))
        with engine.begin() as conn:
            database = conn.execute(text("SELECT current_database()")).scalar_one()
            bootstrap(
                conn,
                database=database,
                migrator=migrator_role(),
                migrator_password=os.getenv("STM_MIGRATOR_PASSWORD", ""),
                app=app_role(),
                app_password=os.getenv("STM_APP_PASSWORD", ""),
            )
        print(f"Bootstrapped roles {migrator_role()} (owner) and {app_role()} (runtime).")
        return 0
    if command == "grant":
        engine = create_engine(_url("MIGRATION_DATABASE_URL"))
        with engine.begin() as conn:
            apply_grants(conn, app=app_role())
        print(f"Applied runtime grants to {app_role()}.")
        return 0
    if command == "check":
        assert_safe_runtime_role(create_engine(_url("DATABASE_URL")))
        print("Runtime database role is unprivileged.")
        return 0
    print("usage: python -m app.db_roles {bootstrap|grant|check}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv))

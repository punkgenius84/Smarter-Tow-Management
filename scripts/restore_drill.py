"""Backup restore drill: dump a database, restore it into a new scratch database, compare.

Proves that a logical backup of this schema restores cleanly and completely (RELIABILITY.md
§7.1/§8 T3). It never writes to the source. The scratch database gets a unique name with
this run's ID, and only that database is ever dropped, at the end, unless --keep.

  python scripts/restore_drill.py --admin-url postgresql://ADMIN@HOST:5432/postgres \
      --source-db smarter_tow [--keep]

The admin role needs CREATEDB and must be able to read the source. Development, CI or a
scratch server only: in production the restore goes to a new instance (RUNBOOKS.md §7.2).
Checks, each pass/fail: the restore finishes without errors, the migration head matches,
every table's row count matches, per-company row counts match, and the append-only
triggers came back.
"""

import argparse
import os
import secrets
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql


def with_db(url: str, database: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + database))


def table_counts(conn: psycopg.Connection) -> dict[str, int]:
    tables = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    ).fetchall()
    return {
        name: conn.execute(
            sql.SQL("SELECT count(*) FROM public.{}").format(sql.Identifier(name))
        ).fetchone()[0]
        for (name,) in tables
    }


def company_counts(conn: psycopg.Connection) -> dict[tuple[str, str], int]:
    tables = conn.execute(
        "SELECT table_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND column_name = 'company_id' ORDER BY table_name"
    ).fetchall()
    counts: dict[tuple[str, str], int] = {}
    for (name,) in tables:
        rows = conn.execute(
            sql.SQL("SELECT company_id::text, count(*) FROM public.{} GROUP BY 1").format(
                sql.Identifier(name)
            )
        ).fetchall()
        for company, count in rows:
            counts[(name, company or "-")] = count
    return counts


def triggers(conn: psycopg.Connection) -> set[tuple[str, str]]:
    rows = conn.execute(
        "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND NOT t.tgisinternal"
    ).fetchall()
    return {(table, name) for table, name in rows}


def head(conn: psycopg.Connection) -> str | None:
    row = conn.execute("SELECT version_num FROM public.alembic_version").fetchone()
    return row[0] if row else None


def snapshot(url: str) -> dict:
    with psycopg.connect(url) as conn:
        return {
            "head": head(conn),
            "tables": table_counts(conn),
            "companies": company_counts(conn),
            "triggers": triggers(conn),
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--admin-url", required=True, help="postgresql:// URL of an admin role")
    parser.add_argument("--source-db", required=True)
    parser.add_argument("--keep", action="store_true", help="keep the scratch database")
    args = parser.parse_args()

    run_id = datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "_" + secrets.token_hex(3)
    scratch = f"stm_restore_drill_{run_id}"
    source_url = with_db(args.admin_url, args.source_db)
    scratch_url = with_db(args.admin_url, scratch)
    results: list[tuple[str, bool, str]] = []

    before = snapshot(source_url)
    with tempfile.TemporaryDirectory() as tmp:
        dump = os.path.join(tmp, "backup.dump")
        started = datetime.now(UTC)
        subprocess.run(["pg_dump", "--format=custom", f"--file={dump}", source_url], check=True)
        with psycopg.connect(args.admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch)))
            admin.execute(
                sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                    sql.Identifier(scratch), sql.Literal(f"restore drill run {run_id}")
                )
            )
        try:
            restore = subprocess.run(
                ["pg_restore", "--exit-on-error", f"--dbname={scratch_url}", dump],
                check=False,
                capture_output=True,
                text=True,
            )
            seconds = (datetime.now(UTC) - started).total_seconds()
            results.append(("restore finished", restore.returncode == 0, restore.stderr[-300:]))
            if restore.returncode == 0:
                after = snapshot(scratch_url)
                results.append(
                    ("migration head", after["head"] == before["head"], str(after["head"]))
                )
                diff = {
                    t: (before["tables"].get(t), after["tables"].get(t))
                    for t in before["tables"].keys() | after["tables"].keys()
                    if before["tables"].get(t) != after["tables"].get(t)
                }
                results.append(
                    (f"row counts ({len(before['tables'])} tables)", not diff, str(diff)[:300])
                )
                results.append(
                    (
                        f"per-company counts ({len(before['companies'])} groups)",
                        before["companies"] == after["companies"],
                        "",
                    )
                )
                results.append(
                    (
                        f"triggers ({len(before['triggers'])})",
                        before["triggers"] == after["triggers"],
                        str(before["triggers"] ^ after["triggers"])[:300],
                    )
                )
            results.append(("duration", True, f"{seconds:.1f}s dump + restore"))
        finally:
            if not args.keep:
                with psycopg.connect(args.admin_url, autocommit=True) as admin:
                    comment = admin.execute(
                        "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
                        "WHERE datname = %s",
                        (scratch,),
                    ).fetchone()
                    # Only drop the database this run created and tagged.
                    if comment and comment[0] == f"restore drill run {run_id}":
                        admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(scratch)))

    failed = False
    print(f"Restore drill {run_id} (source {args.source_db}, scratch {scratch})")
    for name, ok, detail in results:
        failed |= not ok
        print(
            f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  {detail}" if detail and not ok else "")
        )
        if name == "duration":
            print(f"        {detail}")
    print("Scratch database kept." if args.keep else "Scratch database dropped.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

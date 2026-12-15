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

pg_dump and pg_restore must both be the server's own major version. An older pg_dump
refuses to dump a newer server, and a newer one writes settings (for example
transaction_timeout) that an older server rejects on restore, so the drill would report a
failed restore that says nothing about the backup. The drill looks in --pg-bin, or else
/usr/lib/postgresql/<major>/bin and then PATH, checks both tools' versions, and refuses
with a clear message before it creates anything.
"""

import argparse
import os
import re
import secrets
import shutil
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


def server_major(url: str) -> int:
    with psycopg.connect(url) as conn:
        return int(conn.execute("SHOW server_version_num").fetchone()[0]) // 10000


def client_major(binary: str) -> int:
    out = subprocess.run([binary, "--version"], check=True, capture_output=True, text=True)
    match = re.search(r"(\d+)(?:\.\d+)?", out.stdout)
    if match is None:
        raise SystemExit(f"Can't read the version of {binary}: {out.stdout.strip()}")
    return int(match.group(1))


def pick_tools(pg_bin: str | None, major: int) -> tuple[str, str]:
    """pg_dump and pg_restore that are both the server's major version (see the module note)."""
    folders: list[str | None] = [pg_bin] if pg_bin else [f"/usr/lib/postgresql/{major}/bin", None]
    seen: list[str] = []
    for folder in folders:
        if folder is None:
            dump, restore = shutil.which("pg_dump"), shutil.which("pg_restore")
        else:
            dump, restore = os.path.join(folder, "pg_dump"), os.path.join(folder, "pg_restore")
        if not (dump and restore and os.access(dump, os.X_OK) and os.access(restore, os.X_OK)):
            continue
        versions = client_major(dump), client_major(restore)
        if versions == (major, major):
            return dump, restore
        seen.append(f"{os.path.dirname(dump)} (pg_dump {versions[0]}, pg_restore {versions[1]})")
    found = "; found " + ", ".join(seen) if seen else ""
    raise SystemExit(
        f"The server is PostgreSQL {major}, and the drill needs pg_dump and pg_restore {major}"
        f"{found}. Install postgresql-client-{major} or pass --pg-bin with that version's bin "
        f"folder. Nothing was created."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--admin-url", required=True, help="postgresql:// URL of an admin role")
    parser.add_argument("--source-db", required=True)
    parser.add_argument("--keep", action="store_true", help="keep the scratch database")
    parser.add_argument("--pg-bin", help="folder holding pg_dump and pg_restore")
    args = parser.parse_args()

    run_id = datetime.now(UTC).strftime("%Y%m%d%H%M%S") + "_" + secrets.token_hex(3)
    scratch = f"stm_restore_drill_{run_id}"
    source_url = with_db(args.admin_url, args.source_db)
    scratch_url = with_db(args.admin_url, scratch)
    results: list[tuple[str, bool, str]] = []

    pg_dump, pg_restore = pick_tools(args.pg_bin, server_major(args.admin_url))
    before = snapshot(source_url)
    with tempfile.TemporaryDirectory() as tmp:
        dump = os.path.join(tmp, "backup.dump")
        started = datetime.now(UTC)
        subprocess.run([pg_dump, "--format=custom", f"--file={dump}", source_url], check=True)
        with psycopg.connect(args.admin_url, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(scratch)))
            admin.execute(
                sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                    sql.Identifier(scratch), sql.Literal(f"restore drill run {run_id}")
                )
            )
        try:
            restore = subprocess.run(
                [pg_restore, "--exit-on-error", f"--dbname={scratch_url}", dump],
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

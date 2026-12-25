"""Create the first company and its owner on a brand-new database (operator-run CLI).

This is the only way the first owner account comes into existence: there is no public
sign-up and no unauthenticated endpoint. Run it **once**, by hand, during controlled setup,
against the intended database, after migrations and grants::

    DATABASE_URL=postgresql+psycopg://stm_app:...@host/db \\
      python -m app.bootstrap --company-name "Acme Towing" --company-slug acme-towing \\
        --owner-email owner@example.com --owner-name "Pat Owner"

The password is prompted for twice without echo. For scripted setups, ``--password-stdin``
reads it once from standard input (never from the command line, where it would land in
shell history and the process list). It is never printed or stored in plain text.

Safety:

- **Fail closed.** It refuses if the database already has *any* company, user or
  platform-admin assignment. It never adds to, changes or repairs existing data.
- **Atomic.** Everything happens in one transaction under a PostgreSQL advisory lock, so a
  failure leaves nothing behind and two simultaneous runs can't both succeed.
- **Existing building blocks only:** the permission catalog sync, ``provision_company_roles``
  (role templates → company roles), the shared Argon2 hasher and email normalization.
- **Two-factor on first login.** The owner role grants ``company.members.manage``, so the
  API's company-admin rule (ADR-0006 §9) requires authenticator setup before the owner can
  use any company route.
"""

from __future__ import annotations

import argparse
import getpass
import re
import sys
from dataclasses import dataclass
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.auth import password_hash
from app.authz import provision_company_roles, sync_permission_catalog
from app.models import (
    AuditEvent,
    Company,
    CompanyMembership,
    MembershipRole,
    MembershipStatus,
    PlatformAdminAssignment,
    Role,
    User,
    normalize_email,
)
from app.operator_identity import operator_identity
from app.person_names import NAME_CHARACTERS_MESSAGE, has_disallowed_characters

OWNER_ROLE = "owner"
MIN_PASSWORD_CHARS = 12
MAX_PASSWORD_BYTES = 1024
# A fixed key for pg_advisory_xact_lock: "STM-BOOT" as an integer.
_LOCK_KEY = int.from_bytes(b"STM-BOOT", "big") & 0x7FFFFFFFFFFFFFFF
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

__all__ = ["BootstrapError", "BootstrapRefused", "BootstrapResult", "bootstrap_first_owner"]


class BootstrapError(ValueError):
    """Invalid input; nothing was written."""


class BootstrapRefused(RuntimeError):
    """The database isn't brand new; nothing was written."""


@dataclass(frozen=True)
class BootstrapResult:
    company_id: UUID
    owner_user_id: UUID
    membership_id: UUID


def _text(value: str, name: str, max_len: int) -> str:
    cleaned = (value or "").strip()
    if not cleaned or len(cleaned) > max_len:
        raise BootstrapError(f"{name} is required (at most {max_len} characters).")
    return cleaned


def _validate(
    *,
    company_name: str,
    company_slug: str,
    timezone: str,
    owner_email: str,
    owner_name: str,
    password: str,
) -> tuple[str, str, str, str, str]:
    name = _text(company_name, "Company name", 160)
    slug = (company_slug or "").strip()
    if not (3 <= len(slug) <= 80 and _SLUG.match(slug)):
        raise BootstrapError(
            "Company slug must be 3-80 lowercase letters, digits and single hyphens."
        )
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise BootstrapError(f"Unknown time zone {timezone!r}.") from exc
    email = normalize_email(owner_email or "")
    if len(email) > 254 or not _EMAIL.match(email):
        raise BootstrapError("Owner email doesn't look like an email address.")
    display = _text(owner_name, "Owner name", 160)
    if has_disallowed_characters(display):
        raise BootstrapError(NAME_CHARACTERS_MESSAGE)
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_CHARS:
        raise BootstrapError(f"The password must be at least {MIN_PASSWORD_CHARS} characters.")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise BootstrapError(f"The password must be at most {MAX_PASSWORD_BYTES} bytes.")
    if password.strip().lower() == email:
        raise BootstrapError("The password can't be the email address.")
    return name, slug, timezone, email, display


def _refuse_unless_empty(db: Session) -> None:
    for model, what in (
        (Company, "companies"),
        (User, "users"),
        (PlatformAdminAssignment, "platform-admin assignments"),
    ):
        if db.scalar(select(func.count()).select_from(model)):
            raise BootstrapRefused(
                f"This database already has {what}. The bootstrap only runs on a brand-new "
                "database and never changes existing data."
            )


def bootstrap_first_owner(
    db: Session,
    *,
    company_name: str,
    company_slug: str,
    owner_email: str,
    owner_name: str,
    password: str,
    timezone: str = "America/New_York",
    operator: dict | None = None,
) -> BootstrapResult:
    """Create the first company, its roles, the owner user and owner membership.

    Flushes but does not commit; the caller commits (or rolls back). Raises
    ``BootstrapError`` for bad input and ``BootstrapRefused`` for a non-empty database,
    before writing anything.
    """
    name, slug, tz, email, display = _validate(
        company_name=company_name,
        company_slug=company_slug,
        timezone=timezone,
        owner_email=owner_email,
        owner_name=owner_name,
        password=password,
    )
    # Serialize concurrent runs for the rest of this transaction, then check emptiness.
    db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_KEY})
    _refuse_unless_empty(db)

    sync_permission_catalog(db)
    company = Company(name=name, slug=slug, timezone=tz)
    db.add(company)
    db.flush()
    provision_company_roles(db, company_id=company.id, actor_user_id=None)
    owner_role = db.scalar(
        select(Role).where(Role.company_id == company.id, Role.key == OWNER_ROLE)
    )
    if owner_role is None:  # the catalog always defines it; guard anyway
        raise BootstrapError("The owner role template is missing from the permission catalog.")

    user = User(email=email, display_name=display, password_hash=password_hash.hash(password))
    db.add(user)
    db.flush()
    membership = CompanyMembership(
        company_id=company.id, user_id=user.id, status=MembershipStatus.ACTIVE.value
    )
    db.add(membership)
    db.flush()
    db.add(
        MembershipRole(company_id=company.id, membership_id=membership.id, role_id=owner_role.id)
    )
    db.add(
        AuditEvent(
            company_id=company.id,
            actor_user_id=None,  # no account existed yet; the operator is recorded below
            action="platform.first_owner_bootstrapped",
            target_type="company",
            target_id=str(company.id),
            details={
                "owner_user_id": str(user.id),
                "membership_id": str(membership.id),
                **(operator or {"operator": None, "operator_uid": None, "operator_claimed": None}),
            },
        )
    )
    db.flush()
    return BootstrapResult(company.id, user.id, membership.id)


# ------------------------------------------------------------------ command line


class _QuietParser(argparse.ArgumentParser):
    """Never echo unrecognized arguments: someone may have typed ``--password <secret>``."""

    def error(self, message: str):  # noqa: D401 - argparse hook
        if "unrecognized arguments" in message:
            message = (
                "unrecognized arguments (not shown). Passwords are never accepted on the "
                "command line: you'll be prompted, or use --password-stdin."
            )
        super().error(message)


def _parser() -> argparse.ArgumentParser:
    parser = _QuietParser(
        prog="python -m app.bootstrap",
        description=(
            "Create the first company and owner on a brand-new database. Refuses if any "
            "company, user or platform admin already exists. The password is prompted for "
            "(or read from stdin with --password-stdin); it is never a command-line argument."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("--company-name", required=True)
    parser.add_argument("--company-slug", required=True, help="e.g. acme-towing")
    parser.add_argument("--timezone", default="America/New_York")
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--owner-name", required=True)
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the owner password from the first line of standard input (requires --yes)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip the interactive confirmation (required when stdin isn't a terminal)",
    )
    return parser


def _read_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        line = sys.stdin.readline()
        return line[:-1] if line.endswith("\n") else line
    first = getpass.getpass("Owner password (not shown): ")
    second = getpass.getpass("Repeat the password: ")
    if first != second:
        raise BootstrapError("The passwords didn't match.")
    return first


def _target(engine) -> str:
    url = engine.url
    return f"{url.host or 'local socket'}/{url.database}"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from app.db import SessionLocal, engine  # imported late so --help needs no database

    interactive = sys.stdin.isatty() and not args.password_stdin
    if not sys.stdin.isatty() and not args.password_stdin:
        # getpass would fall back to reading stdin and may echo it: never try.
        print("No terminal to prompt for the password: re-run with --password-stdin --yes "
              "and pipe the password in, or run from an interactive terminal.", file=sys.stderr)
        return 1
    if args.password_stdin and not args.yes:
        print(
            "--password-stdin requires --yes (there's no terminal to confirm on).", file=sys.stderr
        )
        return 1
    if not interactive and not args.yes:
        print(
            "No terminal for confirmation: re-run with --yes once you've checked the "
            "target database.",
            file=sys.stderr,
        )
        return 1
    print(f"Target database: {_target(engine)}")
    print(f"Company: {args.company_name!r} ({args.company_slug}), owner {args.owner_email}")
    if not args.yes:
        typed = input(f"Type the company slug ({args.company_slug}) to confirm: ").strip()
        if typed != args.company_slug:
            print("Confirmation didn't match; nothing was changed.", file=sys.stderr)
            return 1
    try:
        password = _read_password(args)
    except BootstrapError as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 1
    operator = operator_identity()
    with SessionLocal() as db:
        try:
            result = bootstrap_first_owner(
                db,
                company_name=args.company_name,
                company_slug=args.company_slug,
                timezone=args.timezone,
                owner_email=args.owner_email,
                owner_name=args.owner_name,
                password=password,
                operator=operator,
            )
            db.commit()
        except BootstrapRefused as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        except BootstrapError as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 1
        except BaseException:
            db.rollback()
            raise
    del password
    print("Created the first company and owner.")
    print(f"  company_id:    {result.company_id}")
    print(f"  owner_user_id: {result.owner_user_id}")
    print(f"  membership_id: {result.membership_id}")
    print("Next: sign in as the owner and set up two-factor (required for company admins);")
    print("save the recovery codes it shows. Keep a database backup from before this run.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

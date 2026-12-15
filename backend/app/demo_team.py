"""Synthetic demo team for the demo company (development and test only).

``python -m app.demo_team --company <slug> --as <owner email>`` adds one made-up member for
each non-owner role, so a tester can sign in as each and see what that role can and can't do:

- ``dispatcher@example.com`` (Demo Dispatcher, role ``dispatcher``);
- ``billing@example.com`` (Demo Billing, role ``billing``);
- ``driver@example.com`` (Demo Driver, role ``driver``, with a driver profile for light and
  medium trucks).

All three share one password that the tester types (it is never stored in the repository).

Safety:

- **Development and test only.** It refuses unless ``APP_ENV`` is ``development`` or
  ``test``, so it can't run against staging, production or the Azure PoC.
- **Fail closed.** It refuses if any of the three addresses already has an account, a
  membership or a pending invite in that company. It never changes existing data.
- **The normal services only:** each member is invited by the named owner and joins through
  the same invite-acceptance code as the web app (permission checks, validation, audit).
- **One transaction.** A failure leaves nothing behind.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.demo_seed import DemoSeedRefused, _owner_context, _refuse_unless_allowed_env
from app.fleet import create_driver_profile
from app.invites import (
    MIN_PASSWORD_CHARS,
    InviteError,
    InviteUnavailable,
    accept_invite,
    create_invite,
)
from app.models import CompanyInvite, User, normalize_email

TEAM = (
    ("dispatcher@example.com", "Demo Dispatcher", "dispatcher"),
    ("billing@example.com", "Demo Billing", "billing"),
    ("driver@example.com", "Demo Driver", "driver"),
)


@dataclass(frozen=True)
class DemoTeamResult:
    members: dict[str, UUID]  # email -> membership id
    driver_id: UUID


def _refuse_unless_new(db: Session, company_id: UUID) -> None:
    emails = [normalize_email(email) for email, _, _ in TEAM]
    taken = db.scalars(select(User.email).where(User.email.in_(emails))).all()
    if taken:
        verb = "has" if len(taken) == 1 else "have"
        raise DemoSeedRefused(
            f"{', '.join(sorted(taken))} already {verb} an account; the demo team is not added."
        )
    pending = db.scalars(
        select(CompanyInvite.email).where(
            CompanyInvite.company_id == company_id, CompanyInvite.email.in_(emails)
        )
    ).all()
    if pending:
        verb = "has" if len(set(pending)) == 1 else "have"
        raise DemoSeedRefused(
            f"{', '.join(sorted(set(pending)))} already {verb} an invite; the demo team is not "
            "added."
        )


def seed_demo_team(
    db: Session, *, company_slug: str, owner_email: str, password: str, env: str | None = None
) -> DemoTeamResult:
    """Invite and accept the three demo members as the named owner. The caller commits."""
    _refuse_unless_allowed_env(env)
    actor = _owner_context(db, company_slug=company_slug, owner_email=owner_email)
    _refuse_unless_new(db, actor.company_id)
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_CHARS:
        # Checked before any invite exists, so a weak password leaves nothing behind.
        raise DemoSeedRefused(f"Choose a password of at least {MIN_PASSWORD_CHARS} characters.")
    members: dict[str, UUID] = {}
    for email, name, role in TEAM:
        created = create_invite(db, actor, email=email, display_name=name, role_key=role)
        joined = accept_invite(db, token=created.token, password=password)
        members[email] = joined.membership_id
    driver = create_driver_profile(
        db, actor, membership_id=members["driver@example.com"], license_class="E",
        can_operate_light=True, can_operate_medium=True,
    )
    return DemoTeamResult(members=members, driver_id=driver.id)


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        line = sys.stdin.readline()
        return line[:-1] if line.endswith("\n") else line
    first = getpass.getpass("Password for the three demo members (not shown): ")
    second = getpass.getpass("Repeat the password: ")
    if first != second:
        raise DemoSeedRefused("The passwords didn't match.")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.demo_team",
        description="Add a made-up dispatcher, billing clerk and driver (development/test only).",
    )
    parser.add_argument("--company", required=True, help="Company slug")
    parser.add_argument("--as", dest="email", required=True, help="Owner's email")
    parser.add_argument("--password-stdin", action="store_true",
                        help="read the shared password from the first line of stdin")
    args = parser.parse_args(argv)
    from app.db import SessionLocal  # imported late so --help needs no database

    with SessionLocal() as db:
        try:
            _refuse_unless_allowed_env()
            password = _read_password(args.password_stdin)
            seed_demo_team(db, company_slug=args.company, owner_email=args.email,
                           password=password)
            db.commit()
        except (DemoSeedRefused, InviteError) as exc:  # for example, a short password
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        except InviteUnavailable:
            db.rollback()
            print("Refused: a demo invite could not be used.", file=sys.stderr)
            return 2
        except BaseException:
            db.rollback()
            raise
    print("Added the demo team, all with the password you just chose:")
    for email, name, role in TEAM:
        print(f"  {email}  ({name}, {role})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

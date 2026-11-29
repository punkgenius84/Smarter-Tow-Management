"""``python -m app.rate_sheets``: list rate sheets, or apply one to one company."""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import datetime

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Company, CompanyMembership, User
from app.price_approval import PinApproval
from app.rate_sheets import apply_rate_sheet, available_rate_sheets
from app.tenant import load_active_membership


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.rate_sheets")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List available rate sheets")
    apply = sub.add_parser("apply", help="Draft a rate sheet as one company's schedule")
    apply.add_argument("name")
    apply.add_argument("--company", required=True, help="Company slug")
    apply.add_argument("--as", dest="email", required=True, help="Acting user's email")
    apply.add_argument("--effective-from", required=True, help="ISO time with UTC offset")
    apply.add_argument("--publish", action="store_true", help="Publish after drafting")
    apply.add_argument(
        "--approver", help="Approver's email (required with --publish; PIN is prompted)"
    )
    args = parser.parse_args(argv)

    if args.command == "list":
        print("\n".join(available_rate_sheets()))
        return 0
    effective_from = datetime.fromisoformat(args.effective_from)
    if effective_from.tzinfo is None:
        parser.error("--effective-from needs a UTC offset, e.g. 2026-12-01T00:00:00-05:00")
    with SessionLocal() as db:
        company = db.scalar(select(Company).where(Company.slug == args.company))
        user = db.scalar(select(User).where(User.email == args.email.strip().lower()))
        member = (
            company
            and user
            and db.scalar(
                select(CompanyMembership).where(
                    CompanyMembership.company_id == company.id,
                    CompanyMembership.user_id == user.id,
                )
            )
        )
        if not member:
            print("No such company, user, or membership.", file=sys.stderr)
            return 2
        actor = load_active_membership(db, user_id=user.id, company_id=company.id)
        approval = None
        if args.publish:
            approver = args.approver and db.scalar(
                select(User).where(User.email == args.approver.strip().lower())
            )
            if not approver:
                print("--publish needs --approver <email> of a PIN holder.", file=sys.stderr)
                return 2
            approval = PinApproval(approver.id, getpass.getpass("Approver PIN: "))
        row = apply_rate_sheet(
            db,
            actor,
            name=args.name,
            effective_from=effective_from,
            publish=args.publish,
            approval=approval,
        )
        db.commit()
        print(f"{row.schedule_key} v{row.version} {row.status} for {company.slug} ({row.id})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

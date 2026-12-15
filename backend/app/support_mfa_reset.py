"""Support reset of a user's two-factor authentication (operator-run CLI).

For the case ``docs/API.md`` §7 leaves open: an admin who has lost **both** their phone and
every recovery code. An operator with direct database access runs it, **after verifying
the person's identity out of band** (for example, a call-back to a known number confirmed by
a second owner). There is no HTTP endpoint for this: platform-admin accounts and audited
support access don't exist yet.

    DATABASE_URL=postgresql+psycopg://stm_app:...@db-host/smarter_tow \\
      python -m app.support_mfa_reset --email owner@example.com \\
        --reason "Lost phone and recovery codes; identity confirmed by co-owner" \\
        --ticket SUP-1234

In one transaction it:

- removes the user's authenticator secret and every recovery code;
- clears second-factor status on, and **revokes**, every session of that user (whoever
  holds a session may be the reason for the reset);
- writes an audit event ``support.mfa_reset`` (OS-verified operator account, any
  environment-claimed name kept separately as unverified, reason, ticket, sessions revoked).

The password is not changed. On next sign-in the user has no second factor, so a company
admin is blocked (``mfa_enrollment_required``) until they set up a new authenticator.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    Company,
    CompanyMembership,
    MfaRecoveryCode,
    User,
    UserSession,
    UserTotp,
    normalize_email,
)
from app.notifications import queue_notice
from app.operator_identity import operator_identity

MIN_REASON_CHARS = 10

__all__ = ["MfaResetError", "MfaResetRefused", "MfaResetResult", "reset_user_mfa"]


class MfaResetError(ValueError):
    """Invalid input; nothing was written."""


class MfaResetRefused(RuntimeError):
    """Nothing to reset (unknown user, or no two-factor); nothing was written."""


@dataclass(frozen=True)
class MfaResetResult:
    user_id: UUID
    recovery_codes_removed: int
    sessions_revoked: int


def reset_user_mfa(
    db: Session,
    *,
    email: str,
    reason: str,
    ticket: str | None = None,
    operator: dict | None = None,
) -> MfaResetResult:
    """Remove a user's TOTP enrollment, revoke their sessions and audit it.

    Flushes but doesn't commit; the caller commits. Raises before writing anything if the
    input is invalid or there's nothing to reset.
    """
    normalized = normalize_email(email or "")
    cleaned_reason = (reason or "").strip()
    if len(cleaned_reason) < MIN_REASON_CHARS or len(cleaned_reason) > 500:
        raise MfaResetError(
            f"A reason of {MIN_REASON_CHARS}-500 characters is required (it goes in the audit "
            "log): say how the person's identity was verified."
        )
    cleaned_ticket = (ticket or "").strip()[:80] or None

    user = db.scalar(select(User).where(User.email == normalized))
    if user is None:
        raise MfaResetRefused("No user has that email address.")
    # Lock the enrollment row first, as every MFA code check does, so a concurrent sign-in
    # verification waits for this reset rather than racing it.
    enrollment = db.scalar(select(UserTotp).where(UserTotp.user_id == user.id).with_for_update())
    if enrollment is None:
        raise MfaResetRefused("That user has no two-factor set up; there's nothing to reset.")

    codes = db.execute(delete(MfaRecoveryCode).where(MfaRecoveryCode.user_id == user.id)).rowcount
    db.delete(enrollment)
    revoked = db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=func.now(), revoke_reason="mfa_support_reset", mfa_verified_at=None)
    ).rowcount
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.mfa_verified_at.is_not(None))
        .values(mfa_verified_at=None)
    )
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=None,  # an operator, not an account; recorded below
            action="support.mfa_reset",
            target_type="user",
            target_id=str(user.id),
            details={
                # ``operator`` is OS-verified (or None); environment claims are recorded
                # separately as unverified (see app.operator_identity).
                **(operator or {"operator": None, "operator_uid": None, "operator_claimed": None}),
                "reason": cleaned_reason,
                "ticket": cleaned_ticket,
                "recovery_codes_removed": codes,
                "sessions_revoked": revoked,
                "enrollment_confirmed": enrollment.confirmed_at is not None,
            },
        )
    )
    # Through the outbox, so this operator command never needs the mail key (M3).
    queue_notice(
        db,
        user_id=user.id,
        kind="mfa_reset_by_support",
        payload={"at": db.scalar(select(func.now())).isoformat()},
    )
    db.flush()
    return MfaResetResult(user.id, codes, revoked)


# ------------------------------------------------------------------ command line


def describe_target(db: Session, email: str) -> list[str] | None:
    """Read-only summary of who would be reset (for the operator to check), or None."""
    user = db.scalar(select(User).where(User.email == normalize_email(email or "")))
    if user is None:
        return None
    enrollment = db.get(UserTotp, user.id)
    companies = db.execute(
        select(Company.name, CompanyMembership.status)
        .join(CompanyMembership, CompanyMembership.company_id == Company.id)
        .where(CompanyMembership.user_id == user.id)
        .order_by(Company.name)
    ).all()
    live = db.scalar(
        select(func.count())
        .select_from(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
    )
    return [
        f"  user:       {user.display_name} <{user.email}> ({user.id})",
        f"  account:    {'active' if user.is_active else 'INACTIVE'}",
        "  two-factor: "
        + (
            "none"
            if enrollment is None
            else "enrolled"
            if enrollment.confirmed_at
            else "setup started, not confirmed"
        ),
        "  companies:  " + (", ".join(f"{n} ({st})" for n, st in companies) or "none"),
        f"  sessions not yet revoked: {live}",
    ]


def _parser() -> argparse.ArgumentParser:
    from app.bootstrap import _QuietParser  # same rule: never echo unrecognized arguments

    parser = _QuietParser(
        prog="python -m app.support_mfa_reset",
        description=(
            "Remove a user's two-factor (authenticator and recovery codes) and sign them out "
            "everywhere, after verifying their identity out of band. The password is unchanged."
        ),
        allow_abbrev=False,
    )
    parser.add_argument("--email", required=True)
    parser.add_argument("--reason", required=True, help="how identity was verified (audited)")
    parser.add_argument("--ticket", help="support ticket or reference (audited)")
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip the interactive confirmation (required when stdin isn't a terminal)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    from app.db import SessionLocal, engine  # late import: --help needs no database

    if not sys.stdin.isatty() and not args.yes:
        print(
            "No terminal for confirmation: re-run with --yes once you've checked the "
            "target database and the person's identity.",
            file=sys.stderr,
        )
        return 1
    url = engine.url
    print(f"Target database: {url.host or 'local socket'}/{url.database}")
    with SessionLocal() as db:
        summary = describe_target(db, args.email)
    if summary is None:
        print("Refused: No user has that email address.", file=sys.stderr)
        return 2
    print("Reset two-factor for:")
    print("\n".join(summary))
    if not args.yes:
        typed = input("Type the email address again to confirm: ").strip()
        if normalize_email(typed) != normalize_email(args.email):
            print("Confirmation didn't match; nothing was changed.", file=sys.stderr)
            return 1
    with SessionLocal() as db:
        try:
            result = reset_user_mfa(
                db,
                email=args.email,
                reason=args.reason,
                ticket=args.ticket,
                operator=operator_identity(),
            )
            db.commit()
        except MfaResetRefused as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 2
        except MfaResetError as exc:
            db.rollback()
            print(f"Refused: {exc}", file=sys.stderr)
            return 1
        except BaseException:
            db.rollback()
            raise
    print("Two-factor removed.")
    print(f"  user_id:                {result.user_id}")
    print(f"  recovery codes removed: {result.recovery_codes_removed}")
    print(f"  sessions revoked:       {result.sessions_revoked}")
    print("Tell the person (by a channel you've verified) to sign in and set up a new")
    print("authenticator straight away; admin access stays blocked until they do.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

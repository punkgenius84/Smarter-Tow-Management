"""Security notices through an outbox (docs/EMAIL_RECOVERY_PLAN.md §1, M3).

``queue_notice`` writes a ``pending_notifications`` row **in the caller's transaction**, so
the notice exists exactly when the change it reports was committed. ``deliver_due`` sends
due notices one at a time (``FOR UPDATE SKIP LOCKED``, so several senders never send the
same row), retries with backoff, and after the last try marks the row ``failed`` and
audits ``mail.delivery_failed``. A mail outage never blocks or undoes the change.

Notices say what happened and when, and tell the reader to contact their company owner
if it wasn't them. They carry no links that act on the account and no codes or PINs.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.account_models import NoticeStatus, PendingNotification
from app.mail import MailDeliveryError, Mailer, Message
from app.models import AuditEvent, User

logger = logging.getLogger("stm.mail")

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = (1, 5, 15, 60)
# A notice that couldn't go out for this long is stale; it's marked failed, not sent late.
STALE_AFTER = timedelta(days=2)

_FOOTER = (
    "\n\nIf this wasn't you, contact your company owner right away.\n\n"
    "This is an automatic security notice from Smarter Tow Management. It contains no "
    "links, and nobody from Smarter Tow will ever ask for your password or PIN."
)

NOTICES: dict[str, tuple[str, str]] = {
    "password_changed": (
        "Your Smarter Tow password was changed",
        "The password for your Smarter Tow account was changed {when}. Everywhere you "
        "were signed in has been signed out.",
    ),
    "approval_pin_set": (
        "Your Smarter Tow price-approval PIN was set",
        "A price-approval PIN was set for your account at {company} {when}.",
    ),
    "approval_pin_changed": (
        "Your Smarter Tow price-approval PIN was changed",
        "The price-approval PIN for your account at {company} was changed {when}. "
        "The old PIN no longer works.",
    ),
    "approval_pin_revoked": (
        "Your Smarter Tow price-approval PIN was removed",
        "Your price-approval PIN at {company} was removed by {by} {when}. You can't "
        "approve price changes there until you set a new one.",
    ),
    "mfa_enabled": (
        "Two-factor sign-in was turned on for your Smarter Tow account",
        "Two-factor sign-in with an authenticator app was turned on for your account {when}.",
    ),
    "mfa_disabled": (
        "Two-factor sign-in was turned off for your Smarter Tow account",
        "Two-factor sign-in was turned off for your account {when}. Signing in now needs "
        "only your password.",
    ),
    "mfa_recovery_codes_regenerated": (
        "New two-factor recovery codes for your Smarter Tow account",
        "New two-factor recovery codes were made for your account {when}. The old codes "
        "no longer work.",
    ),
    "mfa_reset_by_support": (
        "Two-factor sign-in was reset on your Smarter Tow account",
        "Smarter Tow support removed the two-factor setup on your account {when}, and "
        "everywhere you were signed in has been signed out. You'll set up two-factor again "
        "at your next sign-in.",
    ),
}


def queue_notice(db: Session, *, user_id: UUID, kind: str, payload: dict[str, Any]) -> None:
    if kind not in NOTICES:
        raise ValueError(f"Unknown notice kind {kind!r}")
    db.add(PendingNotification(user_id=user_id, kind=kind, payload=payload))


def _when(value: str | None) -> str:
    if not value:
        return "just now"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return "just now"
    return moment.strftime("on %B %d, %Y at %H:%M UTC")


def render(kind: str, payload: dict[str, Any]) -> tuple[str, str]:
    subject, body = NOTICES[kind]
    facts = {
        "when": _when(payload.get("at")),
        "company": _plain(payload.get("company"), "your company"),
        "by": _plain(payload.get("by"), "a company owner"),
    }
    return subject, body.format(**facts) + _FOOTER


def _plain(value: object, fallback: str) -> str:
    """A short single-line fact for a notice (never a link or anything multi-line)."""
    if not isinstance(value, str):
        return fallback
    cleaned = " ".join(value.split())[:120]
    if not cleaned or "://" in cleaned:
        return fallback
    return cleaned


def deliver_due(session_factory: Callable[[], Session], mailer: Mailer, limit: int = 20) -> int:
    """Send up to ``limit`` due notices; return how many were sent."""
    if not mailer.enabled:
        return 0
    sent = 0
    for _ in range(limit):
        db = session_factory()
        try:
            row = db.execute(
                select(PendingNotification, User.email)
                .join(User, User.id == PendingNotification.user_id)
                .where(
                    PendingNotification.status == NoticeStatus.PENDING.value,
                    PendingNotification.next_attempt_at <= func.now(),
                )
                .order_by(PendingNotification.next_attempt_at)
                .limit(1)
                .with_for_update(of=PendingNotification, skip_locked=True)
            ).first()
            if row is None:
                db.rollback()
                return sent
            notice, email = row
            now = db.scalar(select(func.now()))
            if now - notice.created_at > STALE_AFTER:
                _give_up(db, notice, "stale")
                db.commit()
                continue
            subject, text = render(notice.kind, notice.payload)
            notice.attempts += 1
            try:
                mailer.send(
                    Message(
                        to=email,
                        subject=subject,
                        text=text,
                        idempotency_key=f"notice/{notice.id}",
                    )
                )
            except MailDeliveryError as exc:
                notice.last_error_type = exc.kind[:80]
                if notice.attempts >= MAX_ATTEMPTS:
                    _give_up(db, notice, exc.kind)
                else:
                    minutes = BACKOFF_MINUTES[min(notice.attempts - 1, len(BACKOFF_MINUTES) - 1)]
                    notice.next_attempt_at = now + timedelta(minutes=minutes)
                db.commit()
                continue
            notice.status = NoticeStatus.SENT.value
            notice.sent_at = now
            db.commit()
            sent += 1
        finally:
            db.close()
    return sent


def _give_up(db: Session, notice: PendingNotification, reason: str) -> None:
    notice.status = NoticeStatus.FAILED.value
    notice.last_error_type = reason[:80]
    db.add(
        AuditEvent(
            company_id=None,
            actor_user_id=None,
            action="mail.delivery_failed",
            target_type="user",
            target_id=str(notice.user_id),
            details={"message": notice.kind, "notice_id": str(notice.id), "error": reason[:80]},
        )
    )
    logger.warning(
        "Security notice not delivered",
        extra={"notice_kind": notice.kind, "error_type": reason[:80]},
    )


class NoticeSender:
    """Background thread that delivers the outbox every ``interval`` seconds."""

    def __init__(
        self, session_factory: Callable[[], Session], mailer: Mailer, interval: float = 30.0
    ) -> None:
        self._factory = session_factory
        self._mailer = mailer
        self._interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="notice-sender", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                deliver_due(self._factory, self._mailer)
            except Exception:  # keep the loop alive; the next pass retries
                logger.exception("Notice sender pass failed")

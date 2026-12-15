"""Sending a price-approval PIN code by email (docs/EMAIL_RECOVERY_PLAN.md §3).

``price_approval.request_pin_code`` issues the code in the request's transaction; once
that commits, the route hands the code to ``send_pin_code`` as a background task. One
attempt with a timeout: the member can simply ask again. The code exists only in this
email and in memory until it's sent, never in a log, the audit trail or the database
(which keeps only its keyed hash).
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.db import SessionLocal
from app.mail import MailDeliveryError, Message, get_mailer
from app.models import AuditEvent

logger = logging.getLogger("stm.mail")

# Background tasks open their own session (the request's is closed by then).
session_factory = SessionLocal


def send_pin_code(user_id: UUID, company_id: UUID, email: str, code: str, token_hash: str) -> None:
    """Background task: email the code. Never raises; a failed send is audited."""
    mailer = get_mailer()
    if not mailer.enabled:
        return
    try:
        mailer.send(
            Message(
                to=email,
                subject="Your Smarter Tow PIN code",
                text=(
                    f"Your code to set your price-approval PIN is {code}\n\n"
                    "It works once, for 10 minutes. Enter it with your account password "
                    "on the PIN screen.\n\n"
                    "If you didn't ask for this, someone may be signed in as you: change "
                    "your password and tell your company owner. Nobody from Smarter Tow will "
                    "ever ask for this code, your password or your PIN."
                ),
                idempotency_key=f"pin-code/{token_hash[:32]}",
            )
        )
    except MailDeliveryError as exc:
        db = session_factory()
        try:
            db.add(
                AuditEvent(
                    company_id=company_id,
                    actor_user_id=user_id,
                    action="mail.delivery_failed",
                    target_type="user",
                    target_id=str(user_id),
                    details={"message": "pin_code", "error": exc.kind[:80]},
                )
            )
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("Couldn't audit a failed PIN code mail")
        finally:
            db.close()
        logger.warning("PIN code mail not delivered", extra={"error_type": exc.kind})
    except Exception:
        logger.exception("PIN code mail failed")

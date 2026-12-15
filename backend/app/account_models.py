"""Account email records: one-time tokens and the security-notice outbox.

``account_tokens`` holds password-reset and email-verification links and PIN recovery
codes, **only as hashes**: SHA-256 for 256-bit link tokens, a keyed HMAC for the short PIN
codes (``docs/EMAIL_RECOVERY_PLAN.md`` §5, H2). Each is purpose-bound, expires, and is
consumed by one conditional UPDATE, so two parallel uses can't both succeed (H1).

``pending_notifications`` is the outbox for security notices ("your password was
changed"). A row is written in the same transaction as the change it reports, and a
sender delivers it later with bounded retries, so a crash after commit can't lose one
and a mail outage never blocks or rolls back the change (M3).
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Uuid, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

NOW = text("now()")


class TokenPurpose(enum.StrEnum):
    PASSWORD_RESET = "password_reset"
    EMAIL_VERIFY = "email_verify"
    PIN_RESET = "pin_reset"


class NoticeStatus(enum.StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


PURPOSE_VALUES = ", ".join(f"'{p.value}'" for p in TokenPurpose)
NOTICE_STATUS_VALUES = ", ".join(f"'{s.value}'" for s in NoticeStatus)


class AccountToken(Base):
    __tablename__ = "account_tokens"
    __table_args__ = (
        CheckConstraint(f"purpose IN ({PURPOSE_VALUES})", name="ck_account_tokens_purpose"),
        CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts", name="ck_account_tokens_attempts"
        ),
        CheckConstraint(
            "(purpose = 'pin_reset') = (membership_id IS NOT NULL)",
            name="ck_account_tokens_membership_only_for_pin",
        ),
        Index("ix_account_tokens_user_purpose", "user_id", "purpose"),
        Index("ix_account_tokens_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    membership_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("company_memberships.id", ondelete="CASCADE"),
        nullable=True,
    )
    purpose: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=NOW, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(nullable=False, server_default=text("1"))
    requested_ip_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PendingNotification(Base):
    __tablename__ = "pending_notifications"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({NOTICE_STATUS_VALUES})", name="ck_pending_notifications_status"
        ),
        CheckConstraint("attempts >= 0", name="ck_pending_notifications_attempts"),
        Index(
            "ix_pending_notifications_due",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    # Non-secret facts only: what happened, when, and by whom. Never a link, code or PIN.
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=NOW, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=NOW, nullable=False
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_type: Mapped[str | None] = mapped_column(String(80), nullable=True)

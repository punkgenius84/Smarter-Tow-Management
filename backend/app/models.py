"""Tenant identity and access persistence models.

Security notes (see docs/DECISIONS/ADR-0004-tenant-identity-schema.md):
- Every company role is owned by exactly one company. Built-in roles are platform
  ``RoleTemplate`` rows that are copied into a company when it is provisioned.
- ``membership_roles`` carries ``company_id`` and composite foreign keys so PostgreSQL
  rejects linking a membership in one company to a role owned by another company.
- Permissions have a ``scope``. Company roles and role templates can only reference
  ``company``-scoped permissions, enforced by a composite foreign key. Platform authority
  comes only from ``platform_admin_assignments``.
- ``audit_events`` is append-only; the migration installs a trigger that rejects
  UPDATE, DELETE, and TRUNCATE.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.db import Base

NOW = text("now()")


class MembershipStatus(enum.StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REMOVED = "removed"


class PermissionScope(enum.StrEnum):
    COMPANY = "company"
    PLATFORM = "platform"


MEMBERSHIP_STATUS_VALUES = ", ".join(f"'{s.value}'" for s in MembershipStatus)
PERMISSION_SCOPE_VALUES = ", ".join(f"'{s.value}'" for s in PermissionScope)


def normalize_email(value: str) -> str:
    """Canonical form used for storage and uniqueness: trimmed and lower-cased."""
    return value.strip().lower()


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=NOW, nullable=False)


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)


# Company roles may only hold company-scoped permissions: the composite FK to
# permissions(id, scope) plus the CHECK on permission_scope enforce it in PostgreSQL.
role_permissions = Table(
    "role_permissions",
    Base.metadata,
    Column("role_id", Uuid(as_uuid=True), nullable=False),
    Column("permission_id", Uuid(as_uuid=True), nullable=False),
    Column(
        "permission_scope",
        String(20),
        nullable=False,
        server_default=text("'company'::character varying"),
    ),
    PrimaryKeyConstraint("role_id", "permission_id", name="pk_role_permissions"),
    ForeignKeyConstraint(
        ["role_id"], ["roles.id"], name="fk_role_permissions_role", ondelete="CASCADE"
    ),
    ForeignKeyConstraint(
        ["permission_id", "permission_scope"],
        ["permissions.id", "permissions.scope"],
        name="fk_role_permissions_permission_scope",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "permission_scope = 'company'", name="ck_role_permissions_company_scope"
    ),
)

role_template_permissions = Table(
    "role_template_permissions",
    Base.metadata,
    Column("role_template_id", Uuid(as_uuid=True), nullable=False),
    Column("permission_id", Uuid(as_uuid=True), nullable=False),
    Column(
        "permission_scope",
        String(20),
        nullable=False,
        server_default=text("'company'::character varying"),
    ),
    PrimaryKeyConstraint(
        "role_template_id", "permission_id", name="pk_role_template_permissions"
    ),
    ForeignKeyConstraint(
        ["role_template_id"],
        ["role_templates.id"],
        name="fk_role_template_permissions_template",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["permission_id", "permission_scope"],
        ["permissions.id", "permissions.scope"],
        name="fk_role_template_permissions_permission_scope",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "permission_scope = 'company'", name="ck_role_template_permissions_company_scope"
    ),
)


class Company(Base):
    __tablename__ = "companies"
    __table_args__ = (
        CheckConstraint(
            "logo_png IS NULL OR octet_length(logo_png) <= 524288", name="ck_companies_logo_size"
        ),
        CheckConstraint(
            "(logo_png IS NULL) = (logo_sha256 IS NULL)", name="ck_companies_logo_pair"
        ),
        CheckConstraint(
            "impound_daily_rate_minor IS NULL OR "
            "(impound_daily_rate_minor > 0 AND impound_daily_rate_minor <= 1000000)",
            name="ck_companies_impound_daily_rate",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True, nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        server_default=text("'America/New_York'::character varying"),
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = _created_at()
    # Printed-document branding (issue #69): the company's own contact lines and logo.
    brand_phone: Mapped[str | None] = mapped_column(String(20))
    brand_email: Mapped[str | None] = mapped_column(String(254))
    brand_address: Mapped[str | None] = mapped_column(String(300))
    brand_website: Mapped[str | None] = mapped_column(String(200))
    logo_png: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    logo_sha256: Mapped[str | None] = mapped_column(String(64))
    # Daily impound storage rate in cents (owner request 2026-12-20). Shown on the release
    # screen only, never invoiced; no legal limit is built in.
    impound_daily_rate_minor: Mapped[int | None] = mapped_column(BigInteger)

    memberships: Mapped[list[CompanyMembership]] = relationship(back_populates="company")
    roles: Mapped[list[Role]] = relationship(back_populates="company")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("email = lower(btrim(email))", name="ck_users_email_normalized"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    # Set when the user proves they control the address (a completed password reset or an
    # email verification link). PIN recovery codes go only to a verified address.
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = _created_at()

    memberships: Mapped[list[CompanyMembership]] = relationship(back_populates="user")

    @validates("email")
    def _normalize_email(self, _key: str, value: str) -> str:
        return normalize_email(value)


class CompanyMembership(Base):
    __tablename__ = "company_memberships"
    __table_args__ = (
        UniqueConstraint("company_id", "user_id", name="uq_membership_company_user"),
        # Target for composite tenant-consistency foreign keys.
        UniqueConstraint("id", "company_id", name="uq_membership_id_company"),
        CheckConstraint(
            f"status IN ({MEMBERSHIP_STATUS_VALUES})", name="ck_membership_status"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=text("'invited'::character varying"),
    )
    created_at: Mapped[datetime] = _created_at()

    company: Mapped[Company] = relationship(back_populates="memberships")
    user: Mapped[User] = relationship(back_populates="memberships")
    role_links: Mapped[list[MembershipRole]] = relationship(
        back_populates="membership", cascade="all, delete-orphan"
    )
    # Read-only convenience view; write role assignments through MembershipRole so the
    # company_id column (and its composite foreign keys) is always populated.
    roles: Mapped[list[Role]] = relationship(
        secondary="membership_roles", viewonly=True
    )


class RoleTemplate(Base):
    """Platform-owned built-in role definition, copied into companies at provisioning."""

    __tablename__ = "role_templates"

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default=text("''::character varying")
    )

    permissions: Mapped[list[Permission]] = relationship(secondary=role_template_permissions)


class Role(Base):
    __tablename__ = "roles"
    __table_args__ = (
        UniqueConstraint("company_id", "key", name="uq_role_company_key"),
        # Target for composite tenant-consistency foreign keys.
        UniqueConstraint("id", "company_id", name="uq_role_id_company"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("role_templates.id", ondelete="SET NULL"),
        nullable=True,
    )
    key: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)

    company: Mapped[Company] = relationship(back_populates="roles")
    template: Mapped[RoleTemplate | None] = relationship()
    permissions: Mapped[list[Permission]] = relationship(secondary=role_permissions)


class MembershipRole(Base):
    """Assignment of a company role to a company membership (same company enforced)."""

    __tablename__ = "membership_roles"
    __table_args__ = (
        PrimaryKeyConstraint("membership_id", "role_id", name="pk_membership_roles"),
        ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_membership_roles_membership_company",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["role_id", "company_id"],
            ["roles.id", "roles.company_id"],
            name="fk_membership_roles_role_company",
            ondelete="CASCADE",
        ),
        Index("ix_membership_roles_company_id", "company_id"),
        Index("ix_membership_roles_role_id", "role_id"),
    )

    company_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    membership_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = _created_at()

    membership: Mapped[CompanyMembership] = relationship(
        back_populates="role_links", overlaps="roles"
    )
    # Joined on role_id only: company_id is written via the membership side, and the
    # composite FK (role_id, company_id) makes PostgreSQL reject any mismatch.
    role: Mapped[Role] = relationship(
        primaryjoin="Role.id == foreign(MembershipRole.role_id)", overlaps="roles"
    )


class Permission(Base):
    __tablename__ = "permissions"
    __table_args__ = (
        UniqueConstraint("id", "scope", name="uq_permissions_id_scope"),
        CheckConstraint(f"scope IN ({PERMISSION_SCOPE_VALUES})", name="ck_permissions_scope"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)
    description: Mapped[str] = mapped_column(String(255), nullable=False)


class PlatformAdminAssignment(Base):
    __tablename__ = "platform_admin_assignments"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        unique=True,
        nullable=False,
    )
    role_key: Mapped[str] = mapped_column(String(80), nullable=False)
    granted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    created_at: Mapped[datetime] = _created_at()


class AuditEvent(Base):
    """Append-only audit record. UPDATE/DELETE/TRUNCATE are rejected by a DB trigger."""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_company_created", "company_id", "created_at"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("companies.id", ondelete="RESTRICT"),
        nullable=True,
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=True,
    )
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    target_type: Mapped[str] = mapped_column(String(100), nullable=False)
    target_id: Mapped[str] = mapped_column(String(100), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = _created_at()



class UserSession(Base):
    """Opaque server-side browser session; only secret/CSRF hashes are persisted."""

    __tablename__ = "user_sessions"
    __table_args__ = (
        CheckConstraint(
            "idle_expires_at <= absolute_expires_at",
            name="ck_user_sessions_idle_before_absolute",
        ),
        Index("ix_user_sessions_user_id", "user_id"),
        Index("ix_user_sessions_active_expiry", "idle_expires_at", "absolute_expires_at"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    csrf_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=NOW, nullable=False
    )
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoke_reason: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # Two-factor state. A *pending* session has passed the password step only: it is
    # short-lived and accepted solely by the verification endpoint (and logout). A session
    # created by a successful verification (or in which the user just enrolled) carries
    # ``mfa_verified_at``.
    mfa_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    mfa_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped[User] = relationship()


class UserTotp(Base):
    """A user's authenticator-app secret, encrypted (AES-GCM, bound to the user id).

    ``confirmed_at`` is null until the user proves the app works by entering a code.
    ``last_used_step`` is the TOTP time step of the last accepted code, so codes can't be
    replayed. The secret is user-level: one authenticator for every company the user is in.
    """

    __tablename__ = "user_totp"

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class MfaRecoveryCode(Base):
    """One-time recovery codes, stored only as keyed hashes (HMAC-SHA256)."""

    __tablename__ = "mfa_recovery_codes"
    __table_args__ = (Index("ix_mfa_recovery_codes_user_id", "user_id"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = _created_at()
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthRateLimit(Base):
    """Short-lived, privacy-preserving shared login rate-limit counters."""

    __tablename__ = "auth_rate_limits"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_auth_rate_limits_attempts_positive"),
        CheckConstraint("pending_attempts >= 0", name="ck_auth_rate_limits_pending_nonnegative"),
        Index("ix_auth_rate_limits_window_started_at", "window_started_at"),
    )

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(nullable=False)
    pending_attempts: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))


class CompanyInvite(Base):
    """A single-use invitation to join a company with one role (ADR: owner decision 2026-12-08).

    Only a SHA-256 hash of the random token is stored; the link is shown once to the person
    who created it, who shares it themselves (there is no email service). An invite is
    *pending* until it is accepted, revoked or expires; the partial unique index allows one
    pending invite per company and email.
    """

    __tablename__ = "company_invites"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_company_invites_token_hash"),
        ForeignKeyConstraint(
            ["role_id", "company_id"],
            ["roles.id", "roles.company_id"],
            name="fk_company_invites_role_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint("email = lower(btrim(email))", name="ck_company_invites_email_normalized"),
        CheckConstraint("char_length(token_hash) = 64", name="ck_company_invites_token_hash_len"),
        CheckConstraint("expires_at > created_at", name="ck_company_invites_expiry_after_creation"),
        CheckConstraint(
            "(accepted_at IS NULL) OR (revoked_at IS NULL)",
            name="ck_company_invites_not_accepted_and_revoked",
        ),
        CheckConstraint(
            "(accepted_at IS NULL) = (accepted_user_id IS NULL)",
            name="ck_company_invites_accepted_user_present",
        ),
        Index(
            "uq_company_invites_pending_email",
            "company_id",
            "email",
            unique=True,
            postgresql_where=text("accepted_at IS NULL AND revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    company_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("companies.id", ondelete="RESTRICT"), nullable=False,
        index=True,
    )
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    role_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = _created_at()
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=True
    )

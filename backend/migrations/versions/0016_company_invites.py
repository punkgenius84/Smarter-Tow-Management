"""Company invites: single-use links to join a company with one role (owner, 2026-12-08).

Additive: one new table. Only a SHA-256 hash of each invite token is stored. Downgrade drops
the table (pending invites are lost; accepted ones have already become memberships).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_company_invites"
down_revision: str | None = "0015_job_received_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "company_invites",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_user_id", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_user_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["role_id", "company_id"], ["roles.id", "roles.company_id"],
            name="fk_company_invites_role_company", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["accepted_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("token_hash", name="uq_company_invites_token_hash"),
        sa.CheckConstraint(
            "email = lower(btrim(email))", name="ck_company_invites_email_normalized"
        ),
        sa.CheckConstraint(
            "char_length(token_hash) = 64", name="ck_company_invites_token_hash_len"
        ),
        sa.CheckConstraint(
            "expires_at > created_at", name="ck_company_invites_expiry_after_creation"
        ),
        sa.CheckConstraint(
            "(accepted_at IS NULL) OR (revoked_at IS NULL)",
            name="ck_company_invites_not_accepted_and_revoked",
        ),
        sa.CheckConstraint(
            "(accepted_at IS NULL) = (accepted_user_id IS NULL)",
            name="ck_company_invites_accepted_user_present",
        ),
    )
    op.create_index("ix_company_invites_company_id", "company_invites", ["company_id"])
    op.create_index(
        "uq_company_invites_pending_email",
        "company_invites",
        ["company_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_company_invites_pending_email", table_name="company_invites")
    op.drop_index("ix_company_invites_company_id", table_name="company_invites")
    op.drop_table("company_invites")

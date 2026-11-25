"""Add shared, privacy-preserving authentication rate limits."""

import sqlalchemy as sa
from alembic import op

revision = "0003_auth_rate_limits"
down_revision = "0002_user_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "auth_rate_limits",
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("key_hash", name="pk_auth_rate_limits"),
        sa.CheckConstraint("attempts > 0", name="ck_auth_rate_limits_attempts_positive"),
    )
    op.add_column(
        "auth_rate_limits",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE auth_rate_limits SET last_attempt_at = window_started_at")
    op.alter_column("auth_rate_limits", "last_attempt_at", nullable=False)
    op.create_index(
        "ix_auth_rate_limits_window_started_at",
        "auth_rate_limits",
        ["window_started_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_auth_rate_limits_window_started_at", table_name="auth_rate_limits"
    )
    op.drop_column("auth_rate_limits", "last_attempt_at")
    op.drop_table("auth_rate_limits")

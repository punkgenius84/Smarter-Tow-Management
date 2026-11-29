"""Track failed and in-flight login attempts for atomic throttling."""

import sqlalchemy as sa
from alembic import op

revision = "0004_auth_last_attempt"
down_revision = "0003_auth_rate_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("auth_rate_limits", sa.Column(
        "last_attempt_at", sa.DateTime(timezone=True), nullable=True
    ))
    op.execute("UPDATE auth_rate_limits SET last_attempt_at = window_started_at")
    op.alter_column("auth_rate_limits", "last_attempt_at", nullable=False)
    op.add_column("auth_rate_limits", sa.Column(
        "pending_attempts", sa.Integer(), nullable=False, server_default=sa.text("0")
    ))
    op.drop_constraint("ck_auth_rate_limits_attempts_positive", "auth_rate_limits", type_="check")
    op.create_check_constraint(
        "ck_auth_rate_limits_attempts_positive", "auth_rate_limits", "attempts >= 0"
    )
    op.create_check_constraint(
        "ck_auth_rate_limits_pending_nonnegative", "auth_rate_limits", "pending_attempts >= 0"
    )


def downgrade() -> None:
    op.execute("DELETE FROM auth_rate_limits WHERE attempts = 0 AND pending_attempts = 0")
    op.drop_constraint("ck_auth_rate_limits_pending_nonnegative", "auth_rate_limits", type_="check")
    op.drop_column("auth_rate_limits", "pending_attempts")
    op.drop_constraint("ck_auth_rate_limits_attempts_positive", "auth_rate_limits", type_="check")
    op.create_check_constraint(
        "ck_auth_rate_limits_attempts_positive", "auth_rate_limits", "attempts > 0"
    )
    op.drop_column("auth_rate_limits", "last_attempt_at")

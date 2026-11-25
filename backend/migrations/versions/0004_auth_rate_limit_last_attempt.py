"""Track the latest failed login for progressive account throttling."""

import sqlalchemy as sa
from alembic import op

revision = "0004_auth_rate_limit_last_attempt"
down_revision = "0003_auth_rate_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "auth_rate_limits",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        "UPDATE auth_rate_limits SET last_attempt_at = window_started_at"
    )
    op.alter_column("auth_rate_limits", "last_attempt_at", nullable=False)


def downgrade() -> None:
    op.drop_column("auth_rate_limits", "last_attempt_at")

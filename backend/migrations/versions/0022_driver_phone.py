"""Driver phone number (owner request, 2026-12-15).

One nullable column on ``drivers``. The service normalizes it with the same rules as a
customer phone; the database only bounds its length.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_driver_phone"
down_revision: str | None = "0021_payments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("drivers", sa.Column("phone", sa.String(length=20), nullable=True))


def downgrade() -> None:
    op.drop_column("drivers", "phone")

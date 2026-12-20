"""Daily impound storage rate the owner sets (owner request 2026-12-20).

One optional per-day amount, in cents, on the ``companies`` row, so it is only ever read
through the company's own tenant context. The release screen multiplies it by the days
stored to show a storage total. It is shown only; it is never added to an invoice, and
no legal limit is built in: the owner sets the number and is responsible for it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027_impound_storage_rate"
down_revision: str | None = "0026_imported_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_DAILY_RATE_MINOR = 1_000_000  # $10,000 a day: a typo guard, not a legal limit


def upgrade() -> None:
    op.add_column(
        "companies", sa.Column("impound_daily_rate_minor", sa.BigInteger(), nullable=True)
    )
    op.create_check_constraint(
        "ck_companies_impound_daily_rate",
        "companies",
        "impound_daily_rate_minor IS NULL OR "
        f"(impound_daily_rate_minor > 0 AND impound_daily_rate_minor <= {MAX_DAILY_RATE_MINOR})",
    )


def downgrade() -> None:
    op.drop_constraint("ck_companies_impound_daily_rate", "companies", type_="check")
    op.drop_column("companies", "impound_daily_rate_minor")

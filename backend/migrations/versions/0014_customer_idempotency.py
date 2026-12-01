"""Idempotent customer creation (issue #52, ADR-0008 idempotency contract).

Customers have no job event to carry an idempotency key, so the key and its canonical
request hash live on the customer row itself, unique per company. Existing rows keep
NULLs. ``send_estimate`` and ``add_job_note`` store their keys on their job events, which
already have these columns, so they need no schema change.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_customer_idempotency"
down_revision: str | None = "0013_user_mfa"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("customers", sa.Column("idempotency_key", sa.String(length=80), nullable=True))
    op.add_column("customers", sa.Column("request_hash", sa.String(length=64), nullable=True))
    op.create_unique_constraint(
        "uq_customer_idempotency", "customers", ["company_id", "idempotency_key"]
    )
    op.create_check_constraint(
        "ck_customer_key_has_hash",
        "customers",
        "(idempotency_key IS NULL) = (request_hash IS NULL)",
    )
    op.create_check_constraint(
        "ck_customer_request_hash",
        "customers",
        "request_hash IS NULL OR request_hash ~ '^[0-9a-f]{64}$'",
    )


def downgrade() -> None:
    op.drop_constraint("ck_customer_request_hash", "customers", type_="check")
    op.drop_constraint("ck_customer_key_has_hash", "customers", type_="check")
    op.drop_constraint("uq_customer_idempotency", "customers", type_="unique")
    op.drop_column("customers", "request_hash")
    op.drop_column("customers", "idempotency_key")

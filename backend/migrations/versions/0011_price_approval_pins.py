"""Price-approval PINs (owner requirement 2026-11-29; follows 0010_measurement_corrections).

One personal PIN per company membership, stored only as an Argon2 hash. Throttling uses the
existing ``auth_rate_limits`` table; changes are audited in ``audit_events``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_price_approval_pins"
down_revision: str | None = "0010_measurement_corrections"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "price_approval_pins",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("pin_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "set_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.CheckConstraint("left(pin_hash, 1) = '$'", name="ck_approval_pin_is_a_hash"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_approval_pin_membership_company",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("membership_id", name="uq_approval_pin_membership"),
    )
    op.create_index(
        op.f("ix_price_approval_pins_company_id"), "price_approval_pins", ["company_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_price_approval_pins_company_id"), table_name="price_approval_pins")
    op.drop_table("price_approval_pins")

"""Live driver locations while on an active job (Milestone 3; owner decision 2026-12-08).

Additive. Rows are kept 30 days (``app.locations.purge_old``) and cascade away with the
driver or job. Downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_driver_locations"
down_revision: str | None = "0017_job_attachments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "driver_locations",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("driver_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("accuracy_m", sa.Integer(), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["driver_id", "company_id"], ["drivers.id", "drivers.company_id"],
            name="fk_driver_locations_driver_company", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_driver_locations_job_company", ondelete="CASCADE",
        ),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_driver_locations_lat"),
        sa.CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_driver_locations_lng"),
        sa.CheckConstraint(
            "accuracy_m IS NULL OR (accuracy_m >= 0 AND accuracy_m <= 100000)",
            name="ck_driver_locations_accuracy",
        ),
    )
    op.create_index(
        "ix_driver_locations_company_driver_time", "driver_locations",
        ["company_id", "driver_id", "received_at"],
    )
    op.create_index("ix_driver_locations_received_at", "driver_locations", ["received_at"])


def downgrade() -> None:
    op.drop_index("ix_driver_locations_received_at", table_name="driver_locations")
    op.drop_index("ix_driver_locations_company_driver_time", table_name="driver_locations")
    op.drop_table("driver_locations")

"""Fleet: trucks and driver profiles (dispatch step 1).

down_revision points at the latest merged migration. If another migration (e.g. PR #10's
0004) merges first, update down_revision to its ID so the chain stays linear.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005_dispatch_fleet"
down_revision = "0003_auth_rate_limits"
branch_labels = None
depends_on = None

NOW = sa.text("now()")
FALSE = sa.text("false")
TRUE = sa.text("true")


def upgrade() -> None:
    op.create_table(
        "trucks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("companies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("unit_number", sa.String(40), nullable=False),
        sa.Column("truck_class", sa.String(20), nullable=False),
        sa.Column("body_type", sa.String(30), nullable=False),
        sa.Column("has_winch", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("has_dollies", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("has_go_jacks", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("low_clearance_capable", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("max_tow_weight_lbs", sa.Integer()),
        sa.Column("plate", sa.String(20)),
        sa.Column("vin", sa.String(17)),
        sa.Column(
            "status",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'in_service'::character varying"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("company_id", "unit_number", name="uq_truck_company_unit"),
        sa.UniqueConstraint("id", "company_id", name="uq_truck_id_company"),
        sa.CheckConstraint("truck_class IN ('light', 'medium', 'heavy')", name="ck_truck_class"),
        sa.CheckConstraint(
            "body_type IN ('rollback', 'wheel_lift', 'integrated', 'heavy_wrecker', "
            "'service_vehicle')",
            name="ck_truck_body_type",
        ),
        sa.CheckConstraint("status IN ('in_service', 'out_of_service')", name="ck_truck_status"),
        sa.CheckConstraint(
            "max_tow_weight_lbs IS NULL OR max_tow_weight_lbs > 0",
            name="ck_truck_max_tow_weight_positive",
        ),
        sa.CheckConstraint("btrim(unit_number) <> ''", name="ck_truck_unit_number_present"),
    )
    op.create_index("ix_trucks_company_id", "trucks", ["company_id"])

    op.create_table(
        "drivers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "company_id",
            sa.Uuid(),
            sa.ForeignKey("companies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("license_class", sa.String(2)),
        sa.Column("license_expires_on", sa.Date()),
        sa.Column("can_operate_light", sa.Boolean(), nullable=False, server_default=TRUE),
        sa.Column("can_operate_medium", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("can_operate_heavy", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column(
            "duty_status",
            sa.String(20),
            nullable=False,
            server_default=sa.text("'off_duty'::character varying"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=NOW),
        sa.UniqueConstraint("membership_id", name="uq_driver_membership"),
        sa.UniqueConstraint("id", "company_id", name="uq_driver_id_company"),
        sa.ForeignKeyConstraint(
            ["membership_id", "company_id"],
            ["company_memberships.id", "company_memberships.company_id"],
            name="fk_driver_membership_company",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("duty_status IN ('on_duty', 'off_duty')", name="ck_driver_duty_status"),
        sa.CheckConstraint(
            "license_class IS NULL OR license_class IN ('A', 'B', 'C', 'E')",
            name="ck_driver_license_class",
        ),
    )
    op.create_index("ix_drivers_company_id", "drivers", ["company_id"])


def downgrade() -> None:
    op.drop_index("ix_drivers_company_id", table_name="drivers")
    op.drop_table("drivers")
    op.drop_index("ix_trucks_company_id", table_name="trucks")
    op.drop_table("trucks")

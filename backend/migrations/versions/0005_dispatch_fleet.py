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
    # Lifecycle invariant, enforced by the database for every write path (service, a
    # future suspension API, raw SQL): a driver profile can only be created for, and
    # only go on duty under, an ACTIVE membership; and a membership leaving ACTIVE
    # takes its driver off duty in the same transaction. Lock order is always
    # membership row → driver row (the service locks the membership FOR UPDATE first).
    op.execute(DRIVER_GUARD_SQL)
    op.execute(
        "CREATE TRIGGER drivers_require_active_membership "
        "BEFORE INSERT OR UPDATE OF duty_status, membership_id, company_id ON drivers "
        "FOR EACH ROW EXECUTE FUNCTION drivers_require_active_membership()"
    )
    op.execute(MEMBERSHIP_OFF_DUTY_SQL)
    op.execute(
        "CREATE TRIGGER memberships_inactive_driver_off_duty "
        "AFTER UPDATE OF status ON company_memberships "
        "FOR EACH ROW WHEN (NEW.status <> 'active') "
        "EXECUTE FUNCTION memberships_inactive_driver_off_duty()"
    )


DRIVER_GUARD_SQL = """
CREATE FUNCTION drivers_require_active_membership() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    member_status text;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.duty_status <> 'on_duty'
       AND NEW.membership_id = OLD.membership_id AND NEW.company_id = OLD.company_id THEN
        RETURN NEW;  -- going (or staying) off duty is always allowed
    END IF;
    -- FOR SHARE conflicts with a concurrent status UPDATE, so a suspension and this
    -- write serialize; the FK's own FOR KEY SHARE lock would not.
    SELECT status INTO member_status FROM company_memberships
     WHERE id = NEW.membership_id AND company_id = NEW.company_id
       FOR SHARE;
    IF member_status IS DISTINCT FROM 'active' THEN
        RAISE EXCEPTION 'driver requires an active company membership'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;
"""

MEMBERSHIP_OFF_DUTY_SQL = """
CREATE FUNCTION memberships_inactive_driver_off_duty() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE drivers SET duty_status = 'off_duty'
     WHERE membership_id = NEW.id AND company_id = NEW.company_id
       AND duty_status = 'on_duty';
    RETURN NULL;
END;
$$;
"""


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS memberships_inactive_driver_off_duty ON company_memberships"
    )
    op.execute("DROP FUNCTION IF EXISTS memberships_inactive_driver_off_duty()")
    op.execute("DROP TRIGGER IF EXISTS drivers_require_active_membership ON drivers")
    op.execute("DROP FUNCTION IF EXISTS drivers_require_active_membership()")
    op.drop_index("ix_drivers_company_id", table_name="drivers")
    op.drop_table("drivers")
    op.drop_index("ix_trucks_company_id", table_name="trucks")
    op.drop_table("trucks")

"""Truck inspections, defects, maintenance and documents (Milestone 4).

Additive. Five append-only tables, each tenant-owned and tied to its truck through
``(truck_id, company_id)``. A shared trigger function rejects UPDATE, DELETE and TRUNCATE, and
``db_roles grant`` revokes those privileges from the runtime role. A defect counts as open
until a row in ``truck_defect_resolutions`` exists for it. Downgrade drops the tables and
their history; take a backup first in any real environment.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019_fleet_upkeep"
down_revision: str | None = "0018_driver_locations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "truck_inspections", "truck_defects", "truck_defect_resolutions",
    "truck_maintenance", "truck_documents",
)


def _base(table: str, *, truck: bool = True) -> list:
    cols = [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
    ]
    if truck:
        cols.append(sa.Column("truck_id", sa.Uuid(), nullable=False))
    return cols


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True),
        server_default=sa.text("clock_timestamp()"), nullable=False,
    )


def _common(table: str, user_col: str, *, truck: bool = True) -> list:
    out = [
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint([user_col], ["users.id"], ondelete="RESTRICT"),
    ]
    if truck:
        out.append(sa.ForeignKeyConstraint(
            ["truck_id", "company_id"], ["trucks.id", "trucks.company_id"],
            name=f"fk_{table}_truck_company", ondelete="RESTRICT",
        ))
    return out


ODO = "{col} IS NULL OR ({col} >= 0 AND {col} <= 9999999)"


def upgrade() -> None:
    op.create_table(
        "truck_inspections",
        *_base("truck_inspections"),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("odometer", sa.Integer(), nullable=True),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("notes", sa.String(length=1000), nullable=True),
        sa.Column("inspected_by_user_id", sa.Uuid(), nullable=False),
        _created(),
        *_common("truck_inspections", "inspected_by_user_id"),
        sa.UniqueConstraint("id", "company_id", name="uq_truck_inspection_id_company"),
        sa.CheckConstraint("kind IN ('pre_trip', 'post_trip')", name="ck_truck_inspection_kind"),
        sa.CheckConstraint(ODO.format(col="odometer"), name="ck_truck_inspection_odometer"),
        sa.CheckConstraint("jsonb_typeof(items) = 'array'", name="ck_truck_inspection_items"),
    )
    op.create_index(
        "ix_truck_inspections_company_truck", "truck_inspections",
        ["company_id", "truck_id", "created_at"],
    )
    op.create_table(
        "truck_defects",
        *_base("truck_defects"),
        sa.Column("inspection_id", sa.Uuid(), nullable=True),
        sa.Column("item", sa.String(length=40), nullable=True),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("reported_by_user_id", sa.Uuid(), nullable=False),
        _created(),
        *_common("truck_defects", "reported_by_user_id"),
        sa.ForeignKeyConstraint(
            ["inspection_id", "company_id"],
            ["truck_inspections.id", "truck_inspections.company_id"],
            name="fk_truck_defects_inspection_company", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "company_id", name="uq_truck_defect_id_company"),
        sa.CheckConstraint(
            "severity IN ('minor', 'out_of_service')", name="ck_truck_defect_severity"
        ),
        sa.CheckConstraint("btrim(description) <> ''", name="ck_truck_defect_description"),
    )
    op.create_index(
        "ix_truck_defects_company_truck", "truck_defects", ["company_id", "truck_id", "created_at"]
    )
    op.create_table(
        "truck_defect_resolutions",
        *_base("truck_defect_resolutions", truck=False),
        sa.Column("defect_id", sa.Uuid(), nullable=False),
        sa.Column("note", sa.String(length=1000), nullable=False),
        sa.Column("resolved_by_user_id", sa.Uuid(), nullable=False),
        _created(),
        *_common("truck_defect_resolutions", "resolved_by_user_id", truck=False),
        sa.ForeignKeyConstraint(
            ["defect_id", "company_id"], ["truck_defects.id", "truck_defects.company_id"],
            name="fk_truck_defect_resolutions_defect_company", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("defect_id", name="uq_truck_defect_resolution_defect"),
        sa.CheckConstraint("btrim(note) <> ''", name="ck_truck_defect_resolution_note"),
    )
    op.create_table(
        "truck_maintenance",
        *_base("truck_maintenance"),
        sa.Column("performed_on", sa.Date(), nullable=False),
        sa.Column("work", sa.String(length=500), nullable=False),
        sa.Column("odometer", sa.Integer(), nullable=True),
        sa.Column("vendor", sa.String(length=160), nullable=True),
        sa.Column("cost_minor", sa.Integer(), nullable=True),
        sa.Column("notes", sa.String(length=1000), nullable=True),
        sa.Column("next_due_on", sa.Date(), nullable=True),
        sa.Column("next_due_odometer", sa.Integer(), nullable=True),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=False),
        _created(),
        *_common("truck_maintenance", "recorded_by_user_id"),
        sa.CheckConstraint("btrim(work) <> ''", name="ck_truck_maintenance_work"),
        sa.CheckConstraint(ODO.format(col="odometer"), name="ck_truck_maintenance_odometer"),
        sa.CheckConstraint(
            ODO.format(col="next_due_odometer"), name="ck_truck_maintenance_next_due_odometer"
        ),
        sa.CheckConstraint(
            "cost_minor IS NULL OR (cost_minor >= 0 AND cost_minor <= 100000000)",
            name="ck_truck_maintenance_cost",
        ),
    )
    op.create_index(
        "ix_truck_maintenance_company_truck", "truck_maintenance",
        ["company_id", "truck_id", "performed_on"],
    )
    op.create_table(
        "truck_documents",
        *_base("truck_documents"),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("reference", sa.String(length=160), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=True),
        sa.Column("expires_on", sa.Date(), nullable=False),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=False),
        _created(),
        *_common("truck_documents", "recorded_by_user_id"),
        sa.CheckConstraint(
            "kind IN ('insurance', 'registration', 'other')", name="ck_truck_document_kind"
        ),
        sa.CheckConstraint("btrim(reference) <> ''", name="ck_truck_document_reference"),
    )
    op.create_index(
        "ix_truck_documents_company_truck", "truck_documents",
        ["company_id", "truck_id", "kind", "created_at"],
    )
    op.execute(
        """
CREATE FUNCTION fleet_upkeep_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only (% rejected)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""
    )
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION fleet_upkeep_reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION fleet_upkeep_reject_mutation()"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS fleet_upkeep_reject_mutation()")
    op.drop_index("ix_truck_documents_company_truck", table_name="truck_documents")
    op.drop_table("truck_documents")
    op.drop_index("ix_truck_maintenance_company_truck", table_name="truck_maintenance")
    op.drop_table("truck_maintenance")
    op.drop_table("truck_defect_resolutions")
    op.drop_index("ix_truck_defects_company_truck", table_name="truck_defects")
    op.drop_table("truck_defects")
    op.drop_index("ix_truck_inspections_company_truck", table_name="truck_inspections")
    op.drop_table("truck_inspections")

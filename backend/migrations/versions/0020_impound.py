"""Impound custody and parties on a call (Milestone 5, issue #67).

Additive. Three append-only, tenant-owned tables: ``impound_records`` (intake, one per job),
``impound_events`` (moves, holds, lifts, notes, the single release) and ``job_parties``
(owner, lienholder, insurer or other party, changed only by superseding rows). A trigger
rejects UPDATE, DELETE and TRUNCATE, and ``db_roles grant`` revokes those privileges from the
runtime role. Downgrade drops the tables and their history; take a backup first in any real
environment.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

TABLES = ("impound_records", "job_parties", "impound_events")

revision: str = "0020_impound"
down_revision: str | None = "0019_fleet_upkeep"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "impound_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("location", sa.String(length=80), nullable=False),
        sa.Column("condition_notes", sa.String(length=2000), nullable=True),
        sa.Column("keys_present", sa.Boolean(), nullable=True),
        sa.Column("intake_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "intake_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(location) <> ''", name="ck_impound_record_location"),
        sa.CheckConstraint("jsonb_typeof(vehicle) = 'object'", name="ck_impound_record_vehicle"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["intake_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_impound_records_job_company",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "job_id", name="uq_impound_record_job"),
        sa.UniqueConstraint("id", "company_id", name="uq_impound_record_id_company"),
    )
    op.create_index(
        "ix_impound_records_company_intake",
        "impound_records",
        ["company_id", "intake_at"],
        unique=False,
    )
    op.create_table(
        "job_parties",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("supersedes_id", sa.Uuid(), nullable=True),
        sa.Column("withdrawn", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("change_reason", sa.String(length=500), nullable=True),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("address_line1", sa.String(length=160), nullable=True),
        sa.Column("address_line2", sa.String(length=160), nullable=True),
        sa.Column("city", sa.String(length=80), nullable=True),
        sa.Column("state", sa.String(length=2), nullable=True),
        sa.Column("postal_code", sa.String(length=10), nullable=True),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("source", sa.String(length=200), nullable=False),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="ck_job_party_name"),
        sa.CheckConstraint("btrim(source) <> ''", name="ck_job_party_source"),
        sa.CheckConstraint(
            "postal_code IS NULL OR postal_code ~ '^[0-9]{5}(-[0-9]{4})?$'",
            name="ck_job_party_postal_code",
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'lienholder', 'insurer', 'other')", name="ck_job_party_role"
        ),
        sa.CheckConstraint("state IS NULL OR state ~ '^[A-Z]{2}$'", name="ck_job_party_state"),
        sa.CheckConstraint(
            "supersedes_id IS NULL OR (change_reason IS NOT NULL AND btrim(change_reason) <> '')",
            name="ck_job_party_change_reason",
        ),
        sa.CheckConstraint(
            "(address_line1 IS NULL) = (city IS NULL) AND (city IS NULL) = (state IS NULL) "
            "AND (state IS NULL) = (postal_code IS NULL)",
            name="ck_job_party_address_complete",
        ),
        sa.CheckConstraint(
            "withdrawn = false OR supersedes_id IS NOT NULL",
            name="ck_job_party_withdrawal_supersedes",
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_job_parties_job_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["supersedes_id", "company_id"],
            ["job_parties.id", "job_parties.company_id"],
            name="fk_job_parties_supersedes_company",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "company_id", name="uq_job_party_id_company"),
        sa.UniqueConstraint("supersedes_id", name="uq_job_party_supersedes_once"),
    )
    op.create_index(
        "ix_job_parties_job", "job_parties", ["company_id", "job_id", "created_at"], unique=False
    )
    op.create_table(
        "impound_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("impound_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("lifts_hold_id", sa.Uuid(), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind = 'hold_lifted') = (lifts_hold_id IS NOT NULL)",
            name="ck_impound_event_lift_names_hold",
        ),
        sa.CheckConstraint("jsonb_typeof(details) = 'object'", name="ck_impound_event_details"),
        sa.CheckConstraint(
            "kind IN ('moved', 'hold_placed', 'hold_lifted', 'note', 'released')",
            name="ck_impound_event_kind",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["impound_id", "company_id"],
            ["impound_records.id", "impound_records.company_id"],
            name="fk_impound_events_record_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lifts_hold_id", "company_id"],
            ["impound_events.id", "impound_events.company_id"],
            name="fk_impound_events_lifted_hold_company",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "company_id", name="uq_impound_event_id_company"),
        sa.UniqueConstraint("lifts_hold_id", name="uq_impound_event_hold_lifted_once"),
    )
    op.create_index(
        "ix_impound_events_record",
        "impound_events",
        ["company_id", "impound_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "uq_impound_event_released_once",
        "impound_events",
        ["impound_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'released'"),
    )

    op.execute(
        """
CREATE FUNCTION impound_reject_mutation() RETURNS trigger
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
            "FOR EACH ROW EXECUTE FUNCTION impound_reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION impound_reject_mutation()"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS impound_reject_mutation()")
    op.drop_index(
        "uq_impound_event_released_once",
        table_name="impound_events",
        postgresql_where=sa.text("kind = 'released'"),
    )
    op.drop_index("ix_impound_events_record", table_name="impound_events")
    op.drop_table("impound_events")
    op.drop_index("ix_job_parties_job", table_name="job_parties")
    op.drop_table("job_parties")
    op.drop_index("ix_impound_records_company_intake", table_name="impound_records")
    op.drop_table("impound_records")

"""Notice and letter records (Milestone 6 groundwork).

Two append-only tables, ``notice_records`` and ``notice_events``. A notice names a party on
its own job (composite FK, so ``job_parties`` gains a unique key on id, company and job).
UPDATE, DELETE and TRUNCATE are rejected by trigger, and ``db_roles grant`` revokes them from
the runtime role. No wording, deadlines or mailing: records only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_notices"
down_revision: str | None = "0022_account_email"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("notice_records", "notice_events")


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_job_party_id_job", "job_parties", ["id", "company_id", "job_id"]
    )
    op.create_table(
        "notice_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("party_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("method", sa.String(length=20), nullable=False),
        sa.Column("subject", sa.String(length=160), nullable=False),
        sa.Column("reference", sa.String(length=80), nullable=True),
        sa.Column("recipient_role", sa.String(length=20), nullable=False),
        sa.Column("recipient_name", sa.String(length=160), nullable=False),
        sa.Column("address_line1", sa.String(length=160), nullable=False),
        sa.Column("address_line2", sa.String(length=160), nullable=True),
        sa.Column("city", sa.String(length=80), nullable=False),
        sa.Column("state", sa.String(length=2), nullable=False),
        sa.Column("postal_code", sa.String(length=10), nullable=False),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("prepared_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "btrim(address_line1) <> '' AND btrim(city) <> ''", name="ck_notice_record_address"
        ),
        sa.CheckConstraint("btrim(recipient_name) <> ''", name="ck_notice_record_recipient"),
        sa.CheckConstraint("btrim(subject) <> ''", name="ck_notice_record_subject"),
        sa.CheckConstraint("kind IN ('notice', 'letter')", name="ck_notice_record_kind"),
        sa.CheckConstraint(
            "method IN ('certified_mail', 'first_class_mail', 'hand_delivered', 'other')",
            name="ck_notice_record_method",
        ),
        sa.CheckConstraint(
            "postal_code ~ '^[0-9]{5}(-[0-9]{4})?$'", name="ck_notice_record_postal_code"
        ),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_notice_record_hash"),
        sa.CheckConstraint("state ~ '^[A-Z]{2}$'", name="ck_notice_record_state"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_notice_records_job_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["party_id", "company_id", "job_id"],
            ["job_parties.id", "job_parties.company_id", "job_parties.job_id"],
            name="fk_notice_records_party_job",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["prepared_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_notice_record_idempotency"),
        sa.UniqueConstraint("id", "company_id", name="uq_notice_record_id_company"),
    )
    op.create_index(
        "ix_notice_records_job", "notice_records", ["company_id", "job_id", "seq"], unique=False
    )
    op.create_table(
        "notice_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("notice_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=12), nullable=False),
        sa.Column("happened_on", sa.Date(), nullable=True),
        sa.Column("tracking_number", sa.String(length=40), nullable=True),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind IN ('mailed', 'delivered', 'returned')) = (happened_on IS NOT NULL)",
            name="ck_notice_event_date",
        ),
        sa.CheckConstraint(
            "NOT (kind IN ('returned', 'cancelled', 'note')) "
            "OR (note IS NOT NULL AND btrim(note) <> '')",
            name="ck_notice_event_reason",
        ),
        sa.CheckConstraint(
            "kind IN ('mailed', 'delivered', 'returned', 'cancelled', 'note')",
            name="ck_notice_event_kind",
        ),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_notice_event_hash"),
        sa.CheckConstraint(
            "tracking_number IS NULL OR kind = 'mailed'", name="ck_notice_event_tracking"
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["notice_id", "company_id"],
            ["notice_records.id", "notice_records.company_id"],
            name="fk_notice_events_notice_company",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_notice_event_idempotency"),
    )
    op.create_index("ix_notice_events_notice", "notice_events", ["notice_id", "seq"], unique=False)
    op.create_index(
        "uq_notice_event_ends_once",
        "notice_events",
        ["notice_id"],
        unique=True,
        postgresql_where=sa.text("kind IN ('delivered', 'returned', 'cancelled')"),
    )
    op.create_index(
        "uq_notice_event_mailed_once",
        "notice_events",
        ["notice_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'mailed'"),
    )
    op.execute(
        """
CREATE FUNCTION notices_reject_mutation() RETURNS trigger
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
            "FOR EACH ROW EXECUTE FUNCTION notices_reject_mutation()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION notices_reject_mutation()"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS notices_reject_mutation()")
    op.drop_index(
        "uq_notice_event_mailed_once",
        table_name="notice_events",
        postgresql_where=sa.text("kind = 'mailed'"),
    )
    op.drop_index(
        "uq_notice_event_ends_once",
        table_name="notice_events",
        postgresql_where=sa.text("kind IN ('delivered', 'returned', 'cancelled')"),
    )
    op.drop_index("ix_notice_events_notice", table_name="notice_events")
    op.drop_table("notice_events")
    op.drop_index("ix_notice_records_job", table_name="notice_records")
    op.drop_table("notice_records")
    op.drop_constraint("uq_job_party_id_job", "job_parties", type_="unique")

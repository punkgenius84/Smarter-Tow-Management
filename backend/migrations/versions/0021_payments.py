"""Recorded payments, refunds and voids (Milestone 7).

One append-only table, ``invoice_payments``. A void cancels one earlier entry on the same
invoice (composite self-FK, unique). UPDATE, DELETE and TRUNCATE are rejected by trigger,
and ``db_roles grant`` revokes them from the runtime role.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_payments"
down_revision: str | None = "0020_impound"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invoice_payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("seq", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("voids_id", sa.Uuid(), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default=sa.text("'USD'"), nullable=False),
        sa.Column("method", sa.String(length=20), nullable=True),
        sa.Column("reference", sa.String(length=80), nullable=True),
        sa.Column("payer_name", sa.String(length=120), nullable=True),
        sa.Column("received_on", sa.Date(), nullable=False),
        sa.Column("note", sa.String(length=1000), nullable=True),
        sa.Column("idempotency_key", sa.String(length=80), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("recorded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(kind = 'void' AND method IS NULL) OR (kind <> 'void' AND method IS NOT NULL AND "
            "method IN ('cash', 'check', 'card_terminal', 'ach', 'motor_club', 'account', "
            "'other'))",
            name="ck_invoice_payment_method",
        ),
        sa.CheckConstraint(
            "(kind = 'void') = (voids_id IS NOT NULL)", name="ck_invoice_payment_void"
        ),
        sa.CheckConstraint("currency = 'USD'", name="ck_invoice_payment_currency"),
        sa.CheckConstraint(
            "kind <> 'void' OR (note IS NOT NULL AND btrim(note) <> '')",
            name="ck_invoice_payment_void_reason",
        ),
        sa.CheckConstraint("kind IN ('payment', 'refund', 'void')", name="ck_invoice_payment_kind"),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_invoice_payment_hash"),
        sa.CheckConstraint("amount_minor > 0", name="ck_invoice_payment_amount_positive"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["invoice_id", "company_id", "job_id"],
            ["pricing_snapshots.id", "pricing_snapshots.company_id", "pricing_snapshots.job_id"],
            name="fk_invoice_payments_invoice_job",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["recorded_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["voids_id", "company_id", "invoice_id"],
            ["invoice_payments.id", "invoice_payments.company_id", "invoice_payments.invoice_id"],
            name="fk_invoice_payments_voids_same_invoice",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("company_id", "idempotency_key", name="uq_invoice_payment_idempotency"),
        sa.UniqueConstraint("id", "company_id", "invoice_id", name="uq_invoice_payment_id_invoice"),
        sa.UniqueConstraint("voids_id", name="uq_invoice_payment_voided_once"),
    )
    op.create_index(
        "ix_invoice_payments_company_received",
        "invoice_payments",
        ["company_id", "received_on"],
        unique=False,
    )
    op.create_index(
        "ix_invoice_payments_invoice", "invoice_payments", ["invoice_id", "seq"], unique=False
    )
    op.execute(
        """
CREATE FUNCTION payments_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% is append-only (% rejected)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""
    )
    op.execute(
        "CREATE TRIGGER invoice_payments_append_only BEFORE UPDATE OR DELETE ON invoice_payments "
        "FOR EACH ROW EXECUTE FUNCTION payments_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER invoice_payments_no_truncate BEFORE TRUNCATE ON invoice_payments "
        "FOR EACH STATEMENT EXECUTE FUNCTION payments_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS invoice_payments_no_truncate ON invoice_payments")
    op.execute("DROP TRIGGER IF EXISTS invoice_payments_append_only ON invoice_payments")
    op.execute("DROP FUNCTION IF EXISTS payments_reject_mutation()")
    op.drop_index("ix_invoice_payments_invoice", table_name="invoice_payments")
    op.drop_index("ix_invoice_payments_company_received", table_name="invoice_payments")
    op.drop_table("invoice_payments")

"""Job photos and customer signatures (Milestone 3): append-only ``job_attachments``.

Additive. Bytes are stored in the row (capped at 8 MiB, JPEG/PNG/WebP only) behind
``app.attachments``. Append-only like ``job_measurements``: a trigger rejects UPDATE,
DELETE and TRUNCATE, and the runtime role gets SELECT/INSERT only (``db_roles grant``).
Downgrade drops the table and its evidence; take a backup first in any real environment.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_job_attachments"
down_revision: str | None = "0016_company_invites"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_BYTES = 8 * 1024 * 1024


def upgrade() -> None:
    op.create_table(
        "job_attachments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("content_type", sa.String(length=40), nullable=False),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("caption", sa.String(length=500), nullable=True),
        sa.Column("job_status", sa.String(length=30), nullable=False),
        sa.Column("signer_name", sa.String(length=160), nullable=True),
        sa.Column("uploaded_by_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"), nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"], ["jobs.id", "jobs.company_id"],
            name="fk_job_attachments_job_company", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["uploaded_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("kind IN ('photo', 'signature')", name="ck_job_attachments_kind"),
        sa.CheckConstraint(
            "content_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="ck_job_attachments_content_type",
        ),
        sa.CheckConstraint(
            f"byte_size > 0 AND byte_size <= {MAX_BYTES} AND byte_size = octet_length(data)",
            name="ck_job_attachments_size",
        ),
        sa.CheckConstraint("char_length(sha256) = 64", name="ck_job_attachments_sha256"),
        sa.CheckConstraint(
            "(kind = 'signature') = (signer_name IS NOT NULL)",
            name="ck_job_attachments_signer_for_signatures",
        ),
    )
    op.create_index(
        "ix_job_attachments_company_job", "job_attachments", ["company_id", "job_id", "created_at"]
    )
    op.execute(
        """
CREATE FUNCTION job_attachments_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'job_attachments is append-only (% rejected)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$;
"""
    )
    op.execute(
        "CREATE TRIGGER job_attachments_append_only BEFORE UPDATE OR DELETE "
        "ON job_attachments FOR EACH ROW EXECUTE FUNCTION job_attachments_reject_mutation()"
    )
    op.execute(
        "CREATE TRIGGER job_attachments_no_truncate BEFORE TRUNCATE ON job_attachments "
        "FOR EACH STATEMENT EXECUTE FUNCTION job_attachments_reject_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS job_attachments_no_truncate ON job_attachments")
    op.execute("DROP TRIGGER IF EXISTS job_attachments_append_only ON job_attachments")
    op.execute("DROP FUNCTION IF EXISTS job_attachments_reject_mutation()")
    op.drop_index("ix_job_attachments_company_job", table_name="job_attachments")
    op.drop_table("job_attachments")

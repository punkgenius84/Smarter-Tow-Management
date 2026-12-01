"""Paper back-entry: when a call was received, and its run-sheet reference (issue #55).

``jobs.received_at`` is when the company received the call. Existing rows take their
``created_at`` (they were all entered live). ``jobs.paper_ref`` identifies a call taken
on the paper run sheet during an outage; it is unique per company so the same paper call
can't be entered twice. ``created_at`` and the append-only job events are unchanged.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_job_received_at"
down_revision: str | None = "0014_customer_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("received_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE jobs SET received_at = created_at")
    op.alter_column("jobs", "received_at", nullable=False, server_default=sa.text("now()"))
    op.add_column("jobs", sa.Column("paper_ref", sa.String(length=40), nullable=True))
    op.create_unique_constraint("uq_job_paper_ref", "jobs", ["company_id", "paper_ref"])
    op.create_check_constraint(
        "ck_job_paper_ref_present", "jobs", "paper_ref IS NULL OR btrim(paper_ref) <> ''"
    )
    op.create_check_constraint(
        "ck_job_received_not_future", "jobs", "received_at <= created_at + interval '5 minutes'"
    )
    op.create_index("ix_jobs_company_received", "jobs", ["company_id", "received_at"])


def downgrade() -> None:
    op.drop_index("ix_jobs_company_received", table_name="jobs")
    op.drop_constraint("ck_job_received_not_future", "jobs", type_="check")
    op.drop_constraint("ck_job_paper_ref_present", "jobs", type_="check")
    op.drop_constraint("uq_job_paper_ref", "jobs", type_="unique")
    op.drop_column("jobs", "paper_ref")
    op.drop_column("jobs", "received_at")

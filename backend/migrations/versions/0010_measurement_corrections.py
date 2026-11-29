"""Dispatch: odometer corrections (step 5b follow-up; owner decision 2026-11-29).

Follows 0009_dispatch_invoices.

A wrong odometer reading is never overwritten. A correction is a new append-only
``job_measurements`` row that supersedes the reading it fixes, with a reason:

- ``supersedes_id`` points at the corrected row of the **same job and kind** (composite FK);
  a row can be superseded at most once (unique), so the history is one chain;
- there's one original per job and kind (partial unique index);
- a correction must carry a reason, and routing estimates aren't corrected (CHECKs);
- ``job_events`` gains ``measurement_corrected``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_measurement_corrections"
down_revision: str | None = "0009_dispatch_invoices"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_EVENT_TYPES = (
    "'job_created', 'details_corrected', 'vehicle_added', 'vehicle_corrected', "
    "'note_added', 'status_changed', 'assignment_changed', 'estimate_sent', 'quote_accepted', "
    "'measurement_recorded', 'invoice_issued'"
)
NEW_EVENT_TYPES = OLD_EVENT_TYPES + ", 'measurement_corrected'"

CHECKS = (
    ("ck_measurement_correction_reason", "(supersedes_id IS NULL) = (correction_reason IS NULL)"),
    (
        "ck_measurement_correction_reason_present",
        "correction_reason IS NULL OR btrim(correction_reason) <> ''",
    ),
    (
        "ck_measurement_correction_odometer_only",
        "supersedes_id IS NULL OR kind <> 'routing_estimate'",
    ),
)


def _event_types(values: str) -> None:
    op.drop_constraint("ck_job_event_type", "job_events", type_="check")
    op.create_check_constraint("ck_job_event_type", "job_events", "event_type IN (" + values + ")")


def upgrade() -> None:
    op.add_column("job_measurements", sa.Column("supersedes_id", sa.Uuid(), nullable=True))
    op.add_column(
        "job_measurements", sa.Column("correction_reason", sa.String(length=500), nullable=True)
    )
    op.drop_constraint("uq_measurement_job_kind", "job_measurements", type_="unique")
    op.create_index(
        "uq_measurement_original_per_kind",
        "job_measurements",
        ["company_id", "job_id", "kind"],
        unique=True,
        postgresql_where=sa.text("supersedes_id IS NULL"),
    )
    op.create_unique_constraint(
        "uq_measurement_lineage_key", "job_measurements", ["id", "company_id", "job_id", "kind"]
    )
    op.create_foreign_key(
        "fk_measurement_supersedes_same_kind",
        "job_measurements",
        "job_measurements",
        ["supersedes_id", "company_id", "job_id", "kind"],
        ["id", "company_id", "job_id", "kind"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_measurement_superseded_once", "job_measurements", ["supersedes_id"]
    )
    for name, sql in CHECKS:
        op.create_check_constraint(name, "job_measurements", sql)
    _event_types(NEW_EVENT_TYPES)


def downgrade() -> None:
    # Fails if any correction exists (two rows of one kind): history is never discarded.
    _event_types(OLD_EVENT_TYPES)
    for name, _ in CHECKS:
        op.drop_constraint(name, "job_measurements", type_="check")
    op.drop_constraint("uq_measurement_superseded_once", "job_measurements", type_="unique")
    op.drop_constraint(
        "fk_measurement_supersedes_same_kind", "job_measurements", type_="foreignkey"
    )
    op.drop_constraint("uq_measurement_lineage_key", "job_measurements", type_="unique")
    op.drop_index(
        "uq_measurement_original_per_kind",
        table_name="job_measurements",
        postgresql_where=sa.text("supersedes_id IS NULL"),
    )
    op.create_unique_constraint(
        "uq_measurement_job_kind", "job_measurements", ["company_id", "job_id", "kind"]
    )
    op.drop_column("job_measurements", "correction_reason")
    op.drop_column("job_measurements", "supersedes_id")

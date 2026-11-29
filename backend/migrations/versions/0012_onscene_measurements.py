"""On-scene measurements (checkpoint 2; owner decision 2026-11-29). Follows 0011.

``job_measurements`` gains the actual add-on measurements used by the final invoice:
``deadhead_miles`` (dispatcher, with its ``source``), ``winch_feet`` and ``skates_dollies``
(reported by the job's driver: ``reported_by_user_id`` + ``report_method``). The entry
actor stays ``recorded_by_user_id``, so a dispatcher relaying the driver is never recorded
as the driver. Corrections remain odometer-only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_onscene_measurements"
down_revision: str | None = "0011_price_approval_pins"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = "'odometer_loaded', 'odometer_at_dest', 'routing_estimate'"
NEW_KINDS = OLD_KINDS + ", 'deadhead_miles', 'winch_feet', 'skates_dollies'"
REPLACED = (
    ("ck_measurement_kind", f"kind IN ({OLD_KINDS})", f"kind IN ({NEW_KINDS})"),
    (
        "ck_measurement_correction_odometer_only",
        "supersedes_id IS NULL OR kind <> 'routing_estimate'",
        "supersedes_id IS NULL OR kind IN ('odometer_loaded', 'odometer_at_dest')",
    ),
)
ADDED = (
    ("ck_measurement_source", "(kind = 'deadhead_miles') = (source IS NOT NULL)"),
    (
        "ck_measurement_source_values",
        "source IS NULL OR source IN ('dispatcher_entered', 'routing_estimate')",
    ),
    (
        "ck_measurement_driver_report",
        "(kind IN ('winch_feet', 'skates_dollies')) = "
        "(reported_by_user_id IS NOT NULL AND report_method IS NOT NULL)",
    ),
    (
        "ck_measurement_report_method",
        "report_method IS NULL OR report_method IN "
        "('driver_app', 'phone', 'radio', 'in_person')",
    ),
    (
        "ck_measurement_addon_values",
        "(kind <> 'deadhead_miles' OR value <= 2000)"
        " AND (kind <> 'winch_feet' OR value <= 5000)"
        " AND (kind <> 'skates_dollies' OR value IN (0, 1))",
    ),
)


def upgrade() -> None:
    op.add_column("job_measurements", sa.Column("source", sa.String(length=30), nullable=True))
    op.add_column("job_measurements", sa.Column("reported_by_user_id", sa.Uuid(), nullable=True))
    op.add_column(
        "job_measurements", sa.Column("report_method", sa.String(length=20), nullable=True)
    )
    op.create_foreign_key(
        "job_measurements_reported_by_user_id_fkey",
        "job_measurements",
        "users",
        ["reported_by_user_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    for name, old, new in REPLACED:
        op.drop_constraint(name, "job_measurements", type_="check")
        op.create_check_constraint(name, "job_measurements", new)
    for name, sql in ADDED:
        op.create_check_constraint(name, "job_measurements", sql)


def downgrade() -> None:
    # Fails if any add-on measurement exists: recorded history is never discarded.
    for name, _ in ADDED:
        op.drop_constraint(name, "job_measurements", type_="check")
    for name, old, _ in REPLACED:
        op.drop_constraint(name, "job_measurements", type_="check")
        op.create_check_constraint(name, "job_measurements", old)
    op.drop_constraint(
        "job_measurements_reported_by_user_id_fkey", "job_measurements", type_="foreignkey"
    )
    op.drop_column("job_measurements", "report_method")
    op.drop_column("job_measurements", "reported_by_user_id")
    op.drop_column("job_measurements", "source")

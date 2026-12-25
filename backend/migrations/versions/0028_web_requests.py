"""Website tow requests and the per-company intake key (owner request 2026-12-25).

Two new tables, nothing existing changes. ``web_requests`` is a review queue that sits in
front of the jobs table: a request becomes a job only when a dispatcher takes it as a call.
``web_intake`` keeps the sha256 of each company's website key and its alert address.

Rollback: ``downgrade`` drops both tables (and any queued website requests with them).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028_web_requests"
down_revision: str | None = "0027_impound_storage_rate"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SERVICES = (
    "tow", "transport", "accident_recovery", "jump_start", "lockout", "tire_change",
    "fuel_delivery", "winch_out",
)


def upgrade() -> None:
    op.create_table(
        "web_intake",
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=True),
        sa.Column("key_hint", sa.String(length=16), nullable=True),
        sa.Column("alert_email", sa.String(length=254), nullable=True),
        sa.Column("updated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(key_hash IS NULL) = (key_hint IS NULL)", name="ck_web_intake_key_pair"
        ),
        sa.CheckConstraint(
            "key_hash IS NULL OR key_hash ~ '^[0-9a-f]{64}$'", name="ck_web_intake_key_hash"
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("company_id"),
        sa.UniqueConstraint("key_hash"),
    )
    services = ", ".join(f"'{s}'" for s in _SERVICES)
    op.create_table(
        "web_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default=sa.text("'new'::character varying"),
            nullable=False,
        ),
        sa.Column("customer_name", sa.String(length=120), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("pickup_address", sa.Text(), nullable=False),
        sa.Column("pickup_lat", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("pickup_lng", sa.Numeric(precision=9, scale=6), nullable=True),
        sa.Column("destination_address", sa.Text(), nullable=True),
        sa.Column("service", sa.String(length=30), nullable=True),
        sa.Column("service_label", sa.String(length=60), nullable=True),
        sa.Column(
            "lead", sa.String(length=20), server_default=sa.text("'service'::character varying"),
            nullable=False,
        ),
        sa.Column("vehicle", sa.String(length=120), nullable=True),
        sa.Column("problem", sa.Text(), nullable=True),
        sa.Column("when_needed", sa.String(length=100), nullable=True),
        sa.Column("site_origin", sa.String(length=200), nullable=True),
        sa.Column("dedupe_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("reviewed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("dismiss_reason", sa.String(length=200), nullable=True),
        sa.CheckConstraint(
            "status IN ('new', 'accepted', 'dismissed')", name="ck_web_request_status"
        ),
        sa.CheckConstraint(
            f"service IS NULL OR service IN ({services})", name="ck_web_request_service"
        ),
        sa.CheckConstraint("btrim(customer_name) <> ''", name="ck_web_request_name"),
        sa.CheckConstraint("btrim(pickup_address) <> ''", name="ck_web_request_pickup"),
        sa.CheckConstraint("lead IN ('service', 'quote', 'shop')", name="ck_web_request_lead"),
        sa.CheckConstraint(
            "(pickup_lat IS NULL) = (pickup_lng IS NULL)", name="ck_web_request_latlng_pair"
        ),
        sa.CheckConstraint(
            "pickup_lat IS NULL OR pickup_lat BETWEEN -90 AND 90", name="ck_web_request_lat"
        ),
        sa.CheckConstraint(
            "pickup_lng IS NULL OR pickup_lng BETWEEN -180 AND 180", name="ck_web_request_lng"
        ),
        sa.CheckConstraint("dedupe_hash ~ '^[0-9a-f]{64}$'", name="ck_web_request_dedupe"),
        sa.CheckConstraint(
            "(status = 'accepted') = (job_id IS NOT NULL)", name="ck_web_request_job_iff_accepted"
        ),
        sa.CheckConstraint(
            "(status = 'new') = (reviewed_at IS NULL)", name="ck_web_request_reviewed_iff_closed"
        ),
        sa.ForeignKeyConstraint(["company_id"], ["companies.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["job_id", "company_id"],
            ["jobs.id", "jobs.company_id"],
            name="fk_web_request_job_company",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(["reviewed_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id", name="uq_web_request_job"),
    )
    op.create_index("ix_web_requests_company_id", "web_requests", ["company_id"])
    op.create_index(
        "ix_web_requests_company_status", "web_requests", ["company_id", "status", "received_at"]
    )
    op.create_index(
        "ix_web_requests_dedupe", "web_requests", ["company_id", "dedupe_hash", "received_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_web_requests_dedupe", table_name="web_requests")
    op.drop_index("ix_web_requests_company_status", table_name="web_requests")
    op.drop_index("ix_web_requests_company_id", table_name="web_requests")
    op.drop_table("web_requests")
    op.drop_table("web_intake")

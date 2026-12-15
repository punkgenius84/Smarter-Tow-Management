"""Company branding for printed documents (issue #69, owner request 2026-12-15).

Each company's own contact lines and logo, on the ``companies`` row, so one company's
branding can only ever be read through its own tenant context. All nullable: a company
with none set prints its name alone. The logo is stored re-encoded as PNG (no metadata)
and bounded by the service; the database bounds the text lengths and the logo size.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_company_branding"
down_revision: str | None = "0024_driver_phone"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MAX_LOGO_BYTES = 512 * 1024


def upgrade() -> None:
    op.add_column("companies", sa.Column("brand_phone", sa.String(length=20), nullable=True))
    op.add_column("companies", sa.Column("brand_email", sa.String(length=254), nullable=True))
    op.add_column("companies", sa.Column("brand_address", sa.String(length=300), nullable=True))
    op.add_column("companies", sa.Column("brand_website", sa.String(length=200), nullable=True))
    op.add_column("companies", sa.Column("logo_png", sa.LargeBinary(), nullable=True))
    op.add_column("companies", sa.Column("logo_sha256", sa.String(length=64), nullable=True))
    op.create_check_constraint(
        "ck_companies_logo_size", "companies",
        f"logo_png IS NULL OR octet_length(logo_png) <= {MAX_LOGO_BYTES}",
    )
    op.create_check_constraint(
        "ck_companies_logo_pair", "companies",
        "(logo_png IS NULL) = (logo_sha256 IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_companies_logo_pair", "companies", type_="check")
    op.drop_constraint("ck_companies_logo_size", "companies", type_="check")
    for column in ("logo_sha256", "logo_png", "brand_website", "brand_address",
                   "brand_email", "brand_phone"):
        op.drop_column("companies", column)

"""Past calls imported from another system's export (owner request, 2026-12-15).

History only: a separate table so imported calls never enter the dispatch board, the job
state machine or the invoice and payment ledger. Tenant-owned, with the customer link as a
composite foreign key like every other cross-table reference, and a per-company dedupe key
so importing the same call twice adds nothing.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = '0024_imported_calls'
down_revision: str | None = '0023_company_branding'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('imported_calls',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('company_id', sa.Uuid(), nullable=False),
    sa.Column('customer_id', sa.Uuid(), nullable=True),
    sa.Column('source_system', sa.String(length=40), nullable=False),
    sa.Column('call_ref', sa.String(length=60), nullable=True),
    sa.Column('call_date', sa.Date(), nullable=False),
    sa.Column('service', sa.String(length=80), nullable=True),
    sa.Column('pickup', sa.String(length=300), nullable=True),
    sa.Column('destination', sa.String(length=300), nullable=True),
    sa.Column('vehicle', sa.String(length=200), nullable=True),
    sa.Column('plate', sa.String(length=20), nullable=True),
    sa.Column('vin', sa.String(length=17), nullable=True),
    sa.Column('truck', sa.String(length=80), nullable=True),
    sa.Column('driver', sa.String(length=120), nullable=True),
    sa.Column('reason', sa.String(length=120), nullable=True),
    sa.Column('status', sa.String(length=60), nullable=True),
    sa.Column('total_minor', sa.BigInteger(), nullable=True),
    sa.Column('paid_minor', sa.BigInteger(), nullable=True),
    sa.Column('dedupe_key', sa.String(length=64), nullable=False),
    sa.Column('file_sha256', sa.String(length=64), nullable=False),
    sa.Column('imported_by_user_id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'),
              nullable=False),
    sa.CheckConstraint("dedupe_key ~ '^[0-9a-f]{64}$'", name='ck_imported_call_dedupe_key'),
    sa.CheckConstraint("btrim(source_system) <> ''", name='ck_imported_call_source'),
    sa.CheckConstraint("file_sha256 ~ '^[0-9a-f]{64}$'", name='ck_imported_call_file_sha'),
    sa.CheckConstraint('paid_minor IS NULL OR paid_minor BETWEEN 0 AND 1000000000',
                       name='ck_imported_call_paid'),
    sa.CheckConstraint('total_minor IS NULL OR total_minor BETWEEN 0 AND 1000000000',
                       name='ck_imported_call_total'),
    sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['customer_id', 'company_id'], ['customers.id', 'customers.company_id'],
                            name='fk_imported_call_customer_company', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['imported_by_user_id'], ['users.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('company_id', 'dedupe_key', name='uq_imported_call_dedupe')
    )
    op.create_index(op.f('ix_imported_calls_company_id'), 'imported_calls', ['company_id'],
                    unique=False)
    op.create_index('ix_imported_calls_customer', 'imported_calls',
                    ['company_id', 'customer_id', 'call_date'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_imported_calls_customer', table_name='imported_calls')
    op.drop_index(op.f('ix_imported_calls_company_id'), table_name='imported_calls')
    op.drop_table('imported_calls')

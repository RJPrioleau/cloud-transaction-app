"""Separate debt inventory and dated liability balances; no inferred records."""
from alembic import op
import sqlalchemy as sa

revision = '0014_debt_inventory'
down_revision = '0013_statement_balances'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('debt_accounts',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('request_key', sa.String(64), nullable=False, unique=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('debt_type', sa.String(24), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('apr_units', sa.BigInteger()),
        sa.Column('minimum_payment_cents', sa.BigInteger()),
        sa.Column('next_due_date', sa.Date()),
        sa.Column('original_amount_cents', sa.BigInteger()),
        sa.Column('remaining_term_months', sa.Integer()),
        sa.Column('promotional_apr_units', sa.BigInteger()),
        sa.Column('promotional_expiration', sa.Date()),
        sa.Column('prepayment_notes', sa.String(2000)),
        sa.Column('interest_method', sa.String(200)),
        sa.Column('new_purchases_expected', sa.Boolean()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('length(trim(name)) > 0', name='ck_debt_name'),
        sa.CheckConstraint("debt_type IN ('credit_card','vehicle_loan','personal_loan','other_installment','other_revolving')", name='ck_debt_type'),
        sa.CheckConstraint("status IN ('active','paid_off')", name='ck_debt_status'),
        sa.CheckConstraint('apr_units >= 0', name='ck_debt_apr'),
        sa.CheckConstraint('promotional_apr_units >= 0', name='ck_debt_promo_apr'),
        sa.CheckConstraint('minimum_payment_cents >= 0', name='ck_debt_minimum'),
        sa.CheckConstraint('original_amount_cents >= 0', name='ck_debt_original'),
        sa.CheckConstraint('remaining_term_months >= 0', name='ck_debt_term'),
        sa.CheckConstraint("debt_type = 'credit_card' OR new_purchases_expected IS NULL", name='ck_debt_purchase_assumption'))
    op.create_table('debt_balances',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('debt_id', sa.String(36), sa.ForeignKey('debt_accounts.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('request_key', sa.String(64), nullable=False, unique=True),
        sa.Column('balance_date', sa.Date(), nullable=False),
        sa.Column('amount_cents', sa.BigInteger(), nullable=False),
        sa.Column('note', sa.String(500), nullable=False),
        sa.Column('supersedes_id', sa.Integer(), sa.ForeignKey('debt_balances.id', ondelete='RESTRICT')),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('amount_cents >= 0', name='ck_debt_balance_amount'),
        sa.CheckConstraint('length(trim(note)) > 0', name='ck_debt_balance_note'),
        sa.CheckConstraint('supersedes_id IS NULL OR supersedes_id != id', name='ck_debt_balance_no_self'))


def downgrade():
    conn = op.get_bind()
    if any(conn.scalar(sa.text('SELECT count(*) FROM ' + table)) for table in ('debt_balances', 'debt_accounts')):
        raise RuntimeError('Restore a verified backup instead of discarding debt inventory/history.')
    op.drop_table('debt_balances')
    op.drop_table('debt_accounts')

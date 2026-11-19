"""Explicit recurring bill identity and stable debt payment planning baselines."""
from alembic import op
import sqlalchemy as sa

revision = '0015_debt_bill_links'
down_revision = '0014_debt_inventory'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('debt_bill_links',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('debt_id', sa.String(36), sa.ForeignKey('debt_accounts.id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('bill_schedule_id', sa.String(36), sa.ForeignKey('bill_schedules.id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('baseline_cents', sa.BigInteger(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('baseline_cents >= 0', name='ck_debt_link_baseline'))
    op.create_table('debt_bill_changes',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('link_id', sa.String(36), sa.ForeignKey('debt_bill_links.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('request_key', sa.String(64), nullable=False, unique=True),
        sa.Column('before_cents', sa.BigInteger()),
        sa.Column('after_cents', sa.BigInteger(), nullable=False),
        sa.Column('note', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint('after_cents >= 0', name='ck_debt_link_change_amount'))


def downgrade():
    conn = op.get_bind()
    if any(conn.scalar(sa.text('SELECT count(*) FROM ' + table)) for table in ('debt_bill_changes', 'debt_bill_links')):
        raise RuntimeError('Restore a verified backup instead of discarding debt/bill planning history.')
    op.drop_table('debt_bill_changes')
    op.drop_table('debt_bill_links')

"""Confirmed statement balance baselines, without inferring existing balances."""
from alembic import op
import sqlalchemy as sa

revision = '0013_statement_balances'
down_revision = '0012_saved_imports'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('statement_balances',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('batch_id', sa.String(36), sa.ForeignKey('import_batches.id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('row_id', sa.Integer(), sa.ForeignKey('import_rows.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('before_balance_id', sa.Integer(), sa.ForeignKey('account_balances.id', ondelete='RESTRICT')),
        sa.Column('after_balance_id', sa.Integer(), sa.ForeignKey('account_balances.id', ondelete='RESTRICT'), nullable=False, unique=True),
        sa.Column('protected_override', sa.Boolean(), nullable=False),
        sa.Column('protected_purpose', sa.String(200)),
        sa.Column('created_at', sa.DateTime(), nullable=False))


def downgrade():
    if op.get_bind().scalar(sa.text('SELECT count(*) FROM statement_balances')):
        raise RuntimeError('Restore a verified backup instead of discarding statement balance history.')
    op.drop_table('statement_balances')

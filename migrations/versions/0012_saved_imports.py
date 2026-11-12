"""Saved CSV reviews and exact-once confirmed balance effects."""
from alembic import op
import sqlalchemy as sa

revision = '0012_saved_imports'
down_revision = '0011_account_transfers'
branch_labels = None
depends_on = None


def account_column(name, nullable=False):
    return sa.Column(name, sa.String(36), sa.ForeignKey('payment_accounts.id', ondelete='RESTRICT'), nullable=nullable)


def balance_column(name, nullable=False):
    return sa.Column(name, sa.Integer(), sa.ForeignKey('account_balances.id', ondelete='RESTRICT'), nullable=nullable)


def upgrade():
    op.create_table('import_batches',
        sa.Column('id', sa.String(36), primary_key=True), account_column('account_id'),
        sa.Column('filename', sa.String(255), nullable=False), sa.Column('file_digest', sa.String(64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('account_id','file_digest',name='uq_import_account_file'))
    op.create_table('import_movements',
        sa.Column('id',sa.String(36),primary_key=True), sa.Column('kind',sa.String(16),nullable=False),
        sa.Column('movement_date',sa.Date(),nullable=False), sa.Column('amount_cents',sa.BigInteger(),nullable=False),
        account_column('account_id'), account_column('source_id',True), account_column('destination_id',True),
        sa.Column('manual_transfer_id',sa.Integer(),sa.ForeignKey('account_transfers.id',ondelete='RESTRICT'),unique=True),
        sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.CheckConstraint("kind IN ('transaction','transfer')",name='ck_import_movement_kind'),
        sa.CheckConstraint("kind != 'transfer' OR (source_id IS NOT NULL AND destination_id IS NOT NULL AND source_id != destination_id AND amount_cents > 0)",name='ck_import_transfer_ends'))
    op.create_table('import_rows',
        sa.Column('id',sa.Integer(),primary_key=True,autoincrement=True),
        sa.Column('batch_id',sa.String(36),sa.ForeignKey('import_batches.id',ondelete='RESTRICT'),nullable=False),
        sa.Column('row_number',sa.Integer(),nullable=False), sa.Column('fingerprint',sa.String(64),nullable=False),
        sa.Column('evidence_json',sa.Text(),nullable=False),
        sa.Column('bank_posted',sa.Boolean(),nullable=False),
        sa.Column('state',sa.String(16),nullable=False,server_default='pending'),
        sa.Column('movement_id',sa.String(36),sa.ForeignKey('import_movements.id',ondelete='RESTRICT')),
        sa.Column('duplicate_of_id',sa.Integer(),sa.ForeignKey('import_rows.id',ondelete='RESTRICT')),
        sa.Column('decision_json',sa.Text()), sa.Column('reviewed_at',sa.DateTime()),
        sa.UniqueConstraint('batch_id','row_number',name='uq_import_batch_row'),
        sa.CheckConstraint("state IN ('pending','applied','included','matched','duplicate')",name='ck_import_row_state'),
        sa.CheckConstraint("(state = 'pending' AND movement_id IS NULL AND reviewed_at IS NULL AND decision_json IS NULL AND duplicate_of_id IS NULL) OR (state != 'pending' AND movement_id IS NOT NULL AND reviewed_at IS NOT NULL AND decision_json IS NOT NULL)",name='ck_import_review_complete'),
        sa.CheckConstraint("(state = 'duplicate' AND duplicate_of_id IS NOT NULL AND duplicate_of_id != id) OR (state != 'duplicate' AND duplicate_of_id IS NULL)",name='ck_import_duplicate_link'))
    op.create_index('ix_import_rows_fingerprint','import_rows',['fingerprint'])
    op.create_table('import_effects',
        sa.Column('id',sa.Integer(),primary_key=True,autoincrement=True),
        sa.Column('movement_id',sa.String(36),sa.ForeignKey('import_movements.id',ondelete='RESTRICT'),nullable=False),
        account_column('account_id'), sa.Column('delta_cents',sa.BigInteger(),nullable=False),
        sa.Column('outcome',sa.String(16),nullable=False), balance_column('anchor_balance_id'),
        balance_column('before_balance_id'), balance_column('after_balance_id',True),
        sa.UniqueConstraint('movement_id','account_id',name='uq_import_movement_account'),
        sa.CheckConstraint("outcome IN ('applied','included')",name='ck_import_effect_outcome'),
        sa.CheckConstraint("(outcome = 'applied' AND after_balance_id IS NOT NULL AND delta_cents != 0) OR (outcome = 'included' AND after_balance_id IS NULL)",name='ck_import_effect_snapshot'))
    op.create_table('roundup_routing',
        sa.Column('id',sa.Integer(),primary_key=True,autoincrement=True),
        sa.Column('effective_date',sa.Date(),nullable=False,unique=True), account_column('account_id'),
        sa.Column('created_at',sa.DateTime(),nullable=False))


def downgrade():
    conn=op.get_bind()
    if any(conn.scalar(sa.text('SELECT count(*) FROM '+table)) for table in
           ('import_batches','import_rows','import_movements','import_effects','roundup_routing')):
        raise RuntimeError('Restore a verified backup instead of discarding saved import or routing history.')
    for table in ('roundup_routing','import_effects','import_rows','import_movements','import_batches'):
        op.drop_table(table)

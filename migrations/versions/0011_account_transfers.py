"""Confirmed account transfers with paired before/after balance references."""
from alembic import op
import sqlalchemy as sa

revision = "0011_account_transfers"
down_revision = "0010_account_protection"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("account_transfers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("request_key", sa.String(64), nullable=False, unique=True),
        sa.Column("source_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("destination_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("transfer_date", sa.Date(), nullable=False),
        sa.Column("source_before_id", sa.Integer(), sa.ForeignKey("account_balances.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("destination_before_id", sa.Integer(), sa.ForeignKey("account_balances.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source_after_id", sa.Integer(), sa.ForeignKey("account_balances.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("destination_after_id", sa.Integer(), sa.ForeignKey("account_balances.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("protection_overridden", sa.Boolean(), nullable=False),
        sa.Column("source_purpose", sa.String(200)),
        sa.Column("note", sa.String(200)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("source_id != destination_id", name="ck_transfer_distinct_accounts"),
        sa.CheckConstraint("amount_cents > 0", name="ck_transfer_positive"))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM account_transfers")):
        raise RuntimeError("Restore a verified backup instead of discarding confirmed transfer history.")
    op.drop_table("account_transfers")

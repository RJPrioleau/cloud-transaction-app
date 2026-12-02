"""Record bill funding by occurrence and destination."""
from alembic import op
import sqlalchemy as sa

revision = "0018_bill_set_asides"
down_revision = "0017_income_deposit_tags"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bill_set_asides",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bill_key", sa.String(100), nullable=False),
        sa.Column("bill_name", sa.String(200), nullable=False),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("kept_cents", sa.BigInteger(), nullable=False),
        sa.Column("transfer_id", sa.Integer(), sa.ForeignKey("account_transfers.id", ondelete="RESTRICT")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("released_at", sa.DateTime()),
        sa.CheckConstraint("amount_cents > 0 AND kept_cents >= 0 AND kept_cents <= amount_cents",
                           name="ck_bill_set_aside_amount"),
        sa.CheckConstraint("(transfer_id IS NULL AND kept_cents = amount_cents) OR "
                           "(transfer_id IS NOT NULL AND kept_cents < amount_cents)",
                           name="ck_bill_set_aside_transfer"),
    )
    op.create_index("ix_bill_set_asides_released", "bill_set_asides", ["released_at"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM bill_set_asides")):
        raise RuntimeError("Restore a verified backup to preserve bill funding history.")
    op.drop_index("ix_bill_set_asides_released", table_name="bill_set_asides")
    op.drop_table("bill_set_asides")

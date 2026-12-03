"""Record submitted bill payments pending bank clearance."""
from alembic import op
import sqlalchemy as sa

revision = "0019_sent_bill_payments"
down_revision = "0018_bill_set_asides"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "sent_bill_payments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bill_key", sa.String(100), nullable=False),
        sa.Column("active_key", sa.String(100), unique=True),
        sa.Column("occurrence_id", sa.String(36)),
        sa.Column("bill_name", sa.String(200), nullable=False),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("sent_date", sa.Date(), nullable=False),
        sa.Column("voided_at", sa.DateTime()),
        sa.CheckConstraint("amount_cents > 0", name="ck_sent_bill_payment_amount"),
        sa.CheckConstraint("(voided_at IS NULL AND active_key IS NOT NULL AND active_key = bill_key) OR "
                           "(voided_at IS NOT NULL AND active_key IS NULL)", name="ck_sent_bill_payment_active"),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM sent_bill_payments")):
        raise RuntimeError("Restore a verified backup to preserve sent bill payment history.")
    op.drop_table("sent_bill_payments")

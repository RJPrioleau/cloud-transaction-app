"""Track multiple already-posted withdrawals for a cleared bill."""
from alembic import op
import sqlalchemy as sa

revision = "0037_split_bill_withdrawals"
down_revision = "0036_import_review_reopens"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "split_bill_withdrawals",
        sa.Column("movement_id", sa.String(36), sa.ForeignKey("import_movements.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("payment_id", sa.Integer(), sa.ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"),
                  nullable=False),
    )
    op.create_index("ix_split_bill_withdrawals_payment_id", "split_bill_withdrawals", ["payment_id"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM split_bill_withdrawals")):
        raise RuntimeError("Restore a verified backup to preserve split clearances.")
    op.drop_table("split_bill_withdrawals")

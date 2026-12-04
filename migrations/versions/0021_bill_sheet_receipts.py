"""Record verified Sheets posting for cleared bill payments."""
from alembic import op
import sqlalchemy as sa

revision = "0021_bill_sheet_receipts"
down_revision = "0020_bill_payment_clearance"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "bill_payment_sheet_receipts",
        sa.Column("payment_id", sa.Integer(),
                  sa.ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("workbook", sa.String(255), nullable=False),
        sa.Column("worksheet", sa.String(16), nullable=False),
        sa.Column("category", sa.String(200), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM bill_payment_sheet_receipts")):
        raise RuntimeError("Restore a verified backup to preserve Sheets posting receipts.")
    op.drop_table("bill_payment_sheet_receipts")

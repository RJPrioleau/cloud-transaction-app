"""Preserve corrected bill matches and guard uncertain Sheets postings."""
from alembic import op
import sqlalchemy as sa

revision = "0022_bill_clearance_undo"
down_revision = "0021_bill_sheet_receipts"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sent_bill_payments", sa.Column("sheet_check_pending", sa.Boolean(),
                                                 nullable=False, server_default=sa.false()))
    op.create_table(
        "bill_clearance_undos",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("payment_id", sa.Integer(),
                  sa.ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("movement_id", sa.String(36),
                  sa.ForeignKey("import_movements.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("cleared_at", sa.DateTime(), nullable=False),
        sa.Column("undone_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    conn = op.get_bind()
    if (conn.scalar(sa.text("SELECT count(*) FROM bill_clearance_undos")) or
            conn.scalar(sa.text("SELECT count(*) FROM sent_bill_payments WHERE sheet_check_pending"))):
        raise RuntimeError("Restore a verified backup to preserve bill clearance and Sheets posting history.")
    op.drop_table("bill_clearance_undos")
    with op.batch_alter_table("sent_bill_payments") as batch:
        batch.drop_column("sheet_check_pending")

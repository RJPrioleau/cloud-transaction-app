"""Attach confirmed posted withdrawals to sent bill payments."""
from alembic import op
import sqlalchemy as sa

revision = "0020_bill_payment_clearance"
down_revision = "0019_sent_bill_payments"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("sent_bill_payments") as batch:
        batch.add_column(sa.Column("cleared_movement_id", sa.String(36)))
        batch.add_column(sa.Column("cleared_at", sa.DateTime()))
        batch.create_foreign_key("fk_sent_payment_movement", "import_movements",
                                 ["cleared_movement_id"], ["id"], ondelete="RESTRICT")
        batch.create_unique_constraint("uq_sent_payment_movement", ["cleared_movement_id"])
        batch.create_check_constraint("ck_sent_bill_payment_clearance",
            "(cleared_movement_id IS NULL AND cleared_at IS NULL) OR "
            "(cleared_movement_id IS NOT NULL AND cleared_at IS NOT NULL AND voided_at IS NULL)")


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM sent_bill_payments WHERE cleared_movement_id IS NOT NULL")):
        raise RuntimeError("Restore a verified backup to preserve cleared payments.")
    with op.batch_alter_table("sent_bill_payments") as batch:
        batch.drop_constraint("ck_sent_bill_payment_clearance", type_="check")
        batch.drop_constraint("uq_sent_payment_movement", type_="unique")
        batch.drop_constraint("fk_sent_payment_movement", type_="foreignkey")
        batch.drop_column("cleared_at")
        batch.drop_column("cleared_movement_id")

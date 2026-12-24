"""Preserve the agreed manual remainder when a debt autopay clears."""
from alembic import op
import sqlalchemy as sa

revision = "0046_autopay_extra"
down_revision = "0045_subscription_savings"


def upgrade():
    op.add_column("sent_bill_payments", sa.Column("manual_extra_cents", sa.BigInteger(),
                                                 nullable=False, server_default="0"))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM sent_bill_payments WHERE manual_extra_cents > 0")):
        raise RuntimeError("Two-step debt payments require the manual extra schema.")
    with op.batch_alter_table("sent_bill_payments") as batch:
        batch.drop_column("manual_extra_cents")

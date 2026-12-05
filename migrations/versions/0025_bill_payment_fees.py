"""Store bill defaults, one-payment overrides, and fees on sent payments."""
from alembic import op
import sqlalchemy as sa

revision = "0025_bill_payment_fees"
down_revision = "0024_debt_cycle_plans"
branch_labels = None
depends_on = None

FEE_COLUMNS = (
    ("bill_occurrences", "default_fee_cents"),
    ("bill_schedules", "default_fee_cents"),
    ("subscription_schedules", "default_fee_cents"),
    ("sent_bill_payments", "fee_cents"),
)


def upgrade():
    for table, column in FEE_COLUMNS:
        op.add_column(table, sa.Column(column, sa.BigInteger(), nullable=False, server_default="0"))
    op.create_table(
        "bill_payment_fee_overrides",
        sa.Column("bill_key", sa.String(100), primary_key=True),
        sa.Column("fee_cents", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("fee_cents >= 0", name="ck_bill_fee_override_amount"),
    )


def downgrade():
    conn = op.get_bind()
    if conn.scalar(sa.text("SELECT count(*) FROM bill_payment_fee_overrides")):
        raise RuntimeError("Restore a verified backup to preserve bill payment fees.")
    for table, column in FEE_COLUMNS:
        if conn.scalar(sa.text(f"SELECT count(*) FROM {table} WHERE {column} != 0")):
            raise RuntimeError("Restore a verified backup to preserve bill payment fees.")
    op.drop_table("bill_payment_fee_overrides")
    for table, column in reversed(FEE_COLUMNS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(column)

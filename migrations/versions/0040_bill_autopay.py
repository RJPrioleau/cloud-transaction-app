"""Store whether the lender automatically withdraws a bill payment."""
from alembic import op
import sqlalchemy as sa

revision = "0040_bill_autopay"
down_revision = "0039_biweekly_debt_payments"
branch_labels = None
depends_on = None

TABLES = ("bill_occurrences", "bill_schedules", "subscription_schedules")


def upgrade():
    for table in TABLES:
        op.add_column(table, sa.Column("autopay", sa.Boolean(), nullable=False, server_default="0"))


def downgrade():
    for table in reversed(TABLES):
        op.drop_column(table, "autopay")

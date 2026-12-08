"""Store an optional every-two-weeks debt payment schedule."""
from alembic import op
import sqlalchemy as sa

revision = "0039_biweekly_debt_payments"
down_revision = "0038_subscription_split_review"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("debt_accounts", sa.Column("biweekly_payment_cents", sa.BigInteger()))
    op.add_column("debt_accounts", sa.Column("biweekly_last_due_date", sa.Date()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM debt_accounts WHERE biweekly_payment_cents IS NOT NULL")):
        raise RuntimeError("Remove biweekly schedules or restore a backup before downgrading.")
    op.drop_column("debt_accounts", "biweekly_last_due_date")
    op.drop_column("debt_accounts", "biweekly_payment_cents")

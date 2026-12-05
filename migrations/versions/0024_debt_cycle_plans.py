"""Store lender-reported remaining due and planned extras by billing month."""
from alembic import op
import sqlalchemy as sa

revision = "0024_debt_cycle_plans"
down_revision = "0023_recurring_sheet_categories"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "debt_cycle_plans",
        sa.Column("link_id", sa.String(36), sa.ForeignKey("debt_bill_links.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("bill_month", sa.Date(), primary_key=True),
        sa.Column("remaining_cents", sa.BigInteger(), nullable=False),
        sa.Column("extra_cents", sa.BigInteger(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.CheckConstraint("remaining_cents >= 0 AND extra_cents >= 0", name="ck_debt_cycle_plan_amounts"),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM debt_cycle_plans")):
        raise RuntimeError("Restore a verified backup to preserve debt cycle plans.")
    op.drop_table("debt_cycle_plans")

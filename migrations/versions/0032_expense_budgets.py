"""Store reusable expense categories and monthly targets."""
from alembic import op
import sqlalchemy as sa

revision = "0032_expense_budgets"
down_revision = "0031_bill_schedule_end"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "expense_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("match_name", sa.String(200), nullable=False, unique=True),
        sa.Column("default_cents", sa.BigInteger(), nullable=False),
        sa.Column("starts_month", sa.Date(), nullable=False),
        sa.Column("retired_month", sa.Date()),
        sa.CheckConstraint("default_cents >= 0", name="ck_expense_default_nonnegative"),
    )
    op.create_table(
        "expense_targets",
        sa.Column("category_id", sa.Integer(), sa.ForeignKey("expense_categories.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("month", sa.Date(), primary_key=True),
        sa.Column("planned_cents", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("planned_cents >= 0", name="ck_expense_target_nonnegative"),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM expense_categories")):
        raise RuntimeError("Restore a verified backup to preserve expense budgets.")
    op.drop_table("expense_targets")
    op.drop_table("expense_categories")

"""Persist rules approved during upload category review."""
from alembic import op
import sqlalchemy as sa

revision = "0033_learned_category_rules"
down_revision = "0032_expense_budgets"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "learned_category_rules",
        sa.Column("prefix", sa.String(200), primary_key=True),
        sa.Column("category", sa.String(200), nullable=False),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM learned_category_rules")):
        raise RuntimeError("Restore a verified backup to preserve learned category rules.")
    op.drop_table("learned_category_rules")

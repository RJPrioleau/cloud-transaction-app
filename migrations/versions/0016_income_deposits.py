"""Link confirmed imported deposits to income sources."""
from alembic import op
import sqlalchemy as sa

revision = "0016_income_deposits"
down_revision = "0015_debt_bill_links"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "income_deposits",
        sa.Column("movement_id", sa.String(36),
                  sa.ForeignKey("import_movements.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("income_source_id", sa.String(36),
                  sa.ForeignKey("income_sources.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_income_deposits_income_source_id", "income_deposits", ["income_source_id"])


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM income_deposits")):
        raise RuntimeError("Restore a verified backup to preserve income deposit assignments.")
    op.drop_index("ix_income_deposits_income_source_id", table_name="income_deposits")
    op.drop_table("income_deposits")

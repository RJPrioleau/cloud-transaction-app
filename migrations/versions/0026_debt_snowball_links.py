"""Save manual links to Debt Snowball worksheet slots."""
from alembic import op
import sqlalchemy as sa

revision = "0026_debt_snowball_links"
down_revision = "0025_bill_payment_fees"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "debt_snowball_links",
        sa.Column("workbook_id", sa.String(128), primary_key=True),
        sa.Column("sheet_id", sa.BigInteger(), primary_key=True),
        sa.Column("debt_id", sa.String(36), sa.ForeignKey("debt_accounts.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("slot", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workbook_id", "sheet_id", "slot", name="uq_debt_snowball_slot"),
        sa.CheckConstraint("slot BETWEEN 1 AND 20", name="ck_debt_snowball_slot"),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM debt_snowball_links")):
        raise RuntimeError("Restore a verified backup to preserve Debt Snowball links.")
    op.drop_table("debt_snowball_links")

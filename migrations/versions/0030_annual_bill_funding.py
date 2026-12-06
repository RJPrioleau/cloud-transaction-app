"""Support yearly regular bills and monthly set-asides for annual renewals."""
from alembic import op
import sqlalchemy as sa

revision = "0030_annual_bill_funding"
down_revision = "0029_project_federal_wages"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bill_schedules", sa.Column("frequency", sa.String(16), nullable=False, server_default="monthly"))
    op.add_column("bill_set_asides", sa.Column("funding_month", sa.Date()))
    op.create_table(
        "annual_funding_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.CheckConstraint("id = 1", name="ck_annual_funding_singleton"),
    )


def downgrade():
    db = op.get_bind()
    for statement in (
        "SELECT count(*) FROM annual_funding_settings",
        "SELECT count(*) FROM bill_schedules WHERE frequency <> 'monthly'",
        "SELECT count(*) FROM bill_set_asides WHERE funding_month IS NOT NULL",
    ):
        if db.scalar(sa.text(statement)):
            raise RuntimeError("Restore a verified backup to preserve annual funding history.")
    op.drop_table("annual_funding_settings")
    with op.batch_alter_table("bill_set_asides") as table:
        table.drop_column("funding_month")
    with op.batch_alter_table("bill_schedules") as table:
        table.drop_column("frequency")

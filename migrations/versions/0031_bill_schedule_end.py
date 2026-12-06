"""Retain an inclusive last owed billing month on recurring regular bills."""
from alembic import op
import sqlalchemy as sa

revision = "0031_bill_schedule_end"
down_revision = "0030_annual_bill_funding"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bill_schedules", sa.Column("last_owed_month", sa.Date()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM bill_schedules WHERE last_owed_month IS NOT NULL")):
        raise RuntimeError("Restore a verified backup to preserve recurring bill stop dates.")
    with op.batch_alter_table("bill_schedules") as table:
        table.drop_column("last_owed_month")

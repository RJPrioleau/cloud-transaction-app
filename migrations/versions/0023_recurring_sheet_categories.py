"""Remember Sheets categories on recurring bill and subscription schedules."""
from alembic import op
import sqlalchemy as sa

revision = "0023_recurring_sheet_categories"
down_revision = "0022_bill_clearance_undo"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("bill_schedules", "subscription_schedules"):
        op.add_column(table, sa.Column("sheets_category", sa.String(200)))


def downgrade():
    conn = op.get_bind()
    for table in ("bill_schedules", "subscription_schedules"):
        if conn.scalar(sa.text(f"SELECT count(*) FROM {table} WHERE sheets_category IS NOT NULL")):
            raise RuntimeError("Restore a verified backup to preserve recurring Sheets categories.")
    for table in ("bill_schedules", "subscription_schedules"):
        with op.batch_alter_table(table) as batch:
            batch.drop_column("sheets_category")

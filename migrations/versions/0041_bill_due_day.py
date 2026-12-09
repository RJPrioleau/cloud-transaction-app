"""Allow the due day to change without changing the original billing month."""
from alembic import op
import sqlalchemy as sa

revision = "0041_bill_due_day"
down_revision = "0040_bill_autopay"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bill_schedules", sa.Column("due_day", sa.Integer()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM bill_schedules WHERE due_day IS NOT NULL")):
        raise RuntimeError("Restore a backup to preserve edited bill due days.")
    op.drop_column("bill_schedules", "due_day")

"""Permit one-time received deposits without creating a scheduled source."""
from alembic import op
import sqlalchemy as sa

revision = "0043_one_time_income"
down_revision = "0042_hybrid_plan"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("income_deposits") as batch:
        batch.add_column(sa.Column("one_time_label", sa.String(200)))
        batch.alter_column("income_source_id", existing_type=sa.String(36), nullable=True)


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM income_deposits WHERE income_source_id IS NULL")):
        raise RuntimeError("Standalone deposits require the one-time income schema.")
    with op.batch_alter_table("income_deposits") as batch:
        batch.alter_column("income_source_id", existing_type=sa.String(36), nullable=False)
        batch.drop_column("one_time_label")

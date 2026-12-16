"""Store the local hybrid payoff scenario."""
from alembic import op
import sqlalchemy as sa

revision = "0042_hybrid_plan"
down_revision = "0041_bill_due_day"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("hybrid_plan", sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("settings", sa.String(), nullable=False),
                    sa.Column("revision", sa.Integer(), nullable=False))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM hybrid_plan")):
        raise RuntimeError("Save the hybrid plan before removing its table.")
    op.drop_table("hybrid_plan")

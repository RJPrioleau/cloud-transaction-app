"""Add optional tags to received deposits."""
from alembic import op
import sqlalchemy as sa

revision = "0017_income_deposit_tags"
down_revision = "0016_income_deposits"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("reimbursement", "one_time"):
        op.add_column("income_deposits", sa.Column(name, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM income_deposits WHERE reimbursement OR one_time")):
        raise RuntimeError("Restore a verified backup to preserve deposit tags.")
    with op.batch_alter_table("income_deposits") as batch:
        batch.drop_column("one_time")
        batch.drop_column("reimbursement")

"""Account-specific confirmed duplicate relationships."""
from alembic import op
import sqlalchemy as sa

revision = "0044_duplicate_patterns"
down_revision = "0043_one_time_income"


def upgrade():
    op.create_table("duplicate_patterns",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("payment_accounts.id"), nullable=False),
        sa.Column("pair", sa.Text(), nullable=False),
        sa.UniqueConstraint("account_id", "pair", name="uq_duplicate_pair"))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM duplicate_patterns")):
        raise RuntimeError("Remove remembered duplicate patterns before downgrading.")
    op.drop_table("duplicate_patterns")

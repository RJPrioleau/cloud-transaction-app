"""Tag annual renewal money already held outside the payment account."""
from alembic import op
import sqlalchemy as sa

revision = "0035_renewal_reserve"
down_revision = "0034_saved_import_sheets"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("bill_set_asides", sa.Column("renewal_reserve", sa.Boolean(), nullable=False,
                                              server_default=sa.false()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM bill_set_asides WHERE renewal_reserve")):
        raise RuntimeError("Restore a verified backup to preserve renewal set-asides.")
    with op.batch_alter_table("bill_set_asides") as table:
        table.drop_column("renewal_reserve")

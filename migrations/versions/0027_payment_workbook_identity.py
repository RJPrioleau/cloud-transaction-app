"""Remember the resolved workbook before attempting a cleared payment write."""
from alembic import op
import sqlalchemy as sa

revision = "0027_payment_workbook_identity"
down_revision = "0026_debt_snowball_links"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("sent_bill_payments", sa.Column("sheets_workbook_id", sa.String(128)))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM sent_bill_payments WHERE sheets_workbook_id IS NOT NULL")):
        raise RuntimeError("Restore a verified backup to preserve payment workbook identities.")
    with op.batch_alter_table("sent_bill_payments") as batch:
        batch.drop_column("sheets_workbook_id")

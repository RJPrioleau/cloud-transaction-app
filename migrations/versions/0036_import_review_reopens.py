"""Retain the prior outcome when reopening a CSV review."""
from alembic import op
import sqlalchemy as sa

revision = "0036_import_review_reopens"
down_revision = "0035_renewal_reserve"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "import_review_reopens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("row_id", sa.Integer(), sa.ForeignKey("import_rows.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("previous_review_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM import_review_reopens")):
        raise RuntimeError("Restore a verified backup to preserve reopened import history.")
    op.drop_table("import_review_reopens")

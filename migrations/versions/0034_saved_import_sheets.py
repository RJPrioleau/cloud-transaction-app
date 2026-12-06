"""Track Sheets posting attempts for saved import movements."""
from alembic import op
import sqlalchemy as sa

revision = "0034_saved_import_sheets"
down_revision = "0033_learned_category_rules"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "saved_import_sheet_posts",
        sa.Column("movement_id", sa.String(36), sa.ForeignKey("import_movements.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("row_id", sa.Integer(), sa.ForeignKey("import_rows.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("workbook_id", sa.String(255), nullable=False),
        sa.Column("worksheet", sa.String(16), nullable=False),
        sa.Column("category", sa.String(200), nullable=False),
        sa.Column("outcome", sa.String(16)),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM saved_import_sheet_posts")):
        raise RuntimeError("Restore a verified backup to preserve saved import Sheets posting history.")
    op.drop_table("saved_import_sheet_posts")

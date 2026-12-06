"""Add optional federal withholding and percentage-based 401(k) inputs."""
from alembic import op
import sqlalchemy as sa

revision = "0029_project_federal_wages"
down_revision = "0028_project_income_plans"
branch_labels = None
depends_on = None

COLUMNS = ("stub_federal_taxable", "stub_federal_tax", "check_federal_exempt", "retirement_basis_points")


def upgrade():
    for column in COLUMNS:
        op.add_column("project_income_plans", sa.Column(column, sa.BigInteger()))


def downgrade():
    populated = " OR ".join(f"{column} IS NOT NULL" for column in COLUMNS)
    if op.get_bind().scalar(sa.text(f"SELECT count(*) FROM project_income_plans WHERE {populated}")):
        raise RuntimeError("Restore a verified backup to preserve federal tax forecast inputs.")
    with op.batch_alter_table("project_income_plans") as table:
        for column in COLUMNS:
            table.drop_column(column)

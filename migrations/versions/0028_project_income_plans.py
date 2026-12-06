"""Store dated wage assumptions, weekly per diem, and confirmed payday matches."""
import sqlalchemy as sa
from alembic import op

revision = "0028_project_income_plans"
down_revision = "0027_payment_workbook_identity"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("income_deposits") as table:
        table.add_column(sa.Column("payday_id", sa.String(36)))
        table.add_column(sa.Column("matched_expected_cents", sa.BigInteger()))
        table.create_foreign_key("fk_income_deposit_payday", "official_pay_dates", ["payday_id"], ["id"],
                                 ondelete="RESTRICT")
        table.create_unique_constraint("uq_income_deposit_payday", ["payday_id"])
    op.create_table(
        "project_income_plans",
        sa.Column("source_id", sa.String(36), sa.ForeignKey("income_sources.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("effective_from", sa.Date(), primary_key=True),
        *(sa.Column(name, sa.BigInteger(), nullable=False) for name in (
            "hourly_cents", "weekly_hour_hundredths", "stub_gross", "stub_taxes", "stub_benefits",
            "stub_other", "stub_net", "check_benefits", "check_other", "per_diem_daily", "per_diem_days")),
        sa.Column("per_diem_first_date", sa.Date()),
    )


def downgrade():
    conn = op.get_bind()
    if (conn.scalar(sa.text("SELECT count(*) FROM project_income_plans")) or
            conn.scalar(sa.text("SELECT count(*) FROM income_deposits WHERE payday_id IS NOT NULL"))):
        raise RuntimeError("Restore a verified backup to preserve income plans and payday links.")
    op.drop_table("project_income_plans")
    with op.batch_alter_table("income_deposits") as table:
        table.drop_constraint("uq_income_deposit_payday", type_="unique")
        table.drop_constraint("fk_income_deposit_payday", type_="foreignkey")
        table.drop_column("matched_expected_cents")
        table.drop_column("payday_id")

"""Explicit funding policies; vaults protected, ordinary accounts unreviewed."""
from alembic import op
import sqlalchemy as sa

revision = "0010_account_protection"
down_revision = "0009_account_balances"
branch_labels = None
depends_on = None


def upgrade():
    # Fill before adding checks so existing vaults never violate protection.
    with op.batch_alter_table("payment_accounts") as batch:
        batch.add_column(sa.Column("funding_policy", sa.String(16), nullable=False, server_default="unreviewed"))
    op.execute("UPDATE payment_accounts SET funding_policy='protected' WHERE kind='vault'")
    with op.batch_alter_table("payment_accounts") as batch:
        batch.create_check_constraint("ck_account_funding_policy", "funding_policy IN ('unreviewed','available','protected')")
        batch.create_check_constraint("ck_vault_protected", "kind != 'vault' OR funding_policy = 'protected'")
        batch.create_check_constraint("ck_protected_purpose", "funding_policy != 'protected' OR length(trim(coalesce(purpose, ''))) > 0")
    op.create_table("account_funding_changes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("payment_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("before_policy", sa.String(16), nullable=False),
        sa.Column("after_policy", sa.String(16), nullable=False),
        sa.Column("purpose", sa.String(200)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("before_policy IN ('unreviewed','available','protected')", name="ck_funding_before"),
        sa.CheckConstraint("after_policy IN ('unreviewed','available','protected')", name="ck_funding_after"))


def downgrade():
    conn = op.get_bind()
    if conn.scalar(sa.text("SELECT count(*) FROM account_funding_changes")) or conn.scalar(sa.text("SELECT count(*) FROM payment_accounts WHERE kind='account' AND funding_policy != 'unreviewed'")):
        raise RuntimeError("Restore a verified backup instead of discarding funding-policy history.")
    op.drop_table("account_funding_changes")
    with op.batch_alter_table("payment_accounts") as batch:
        for name in ("ck_account_funding_policy", "ck_vault_protected", "ck_protected_purpose"):
            batch.drop_constraint(name, type_="check")
        batch.drop_column("funding_policy")

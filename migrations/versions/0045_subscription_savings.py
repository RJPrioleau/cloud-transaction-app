"""Six-month subscriptions and an optional first out-of-pocket charge."""
from alembic import op
import sqlalchemy as sa

revision = "0045_subscription_savings"
down_revision = "0044_duplicate_patterns"


def upgrade():
    with op.batch_alter_table("subscription_schedules") as batch:
        batch.drop_constraint("ck_schedule_frequency", type_="check")
        batch.create_check_constraint("ck_schedule_frequency", "frequency IN ('monthly','semiannual','yearly')")
        batch.add_column(sa.Column("first_out_of_pocket", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT COUNT(*) FROM subscription_schedules WHERE frequency='semiannual' OR first_out_of_pocket")):
        raise RuntimeError("Subscription plans require the renewal savings schema.")
    with op.batch_alter_table("subscription_schedules") as batch:
        batch.drop_column("first_out_of_pocket")
        batch.drop_constraint("ck_schedule_frequency", type_="check")
        batch.create_check_constraint("ck_schedule_frequency", "frequency IN ('monthly','yearly')")

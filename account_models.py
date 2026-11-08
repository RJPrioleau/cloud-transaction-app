"""Named accounts/vaults and manually recorded balance snapshots."""
from datetime import date, datetime, timezone
from uuid import uuid4
from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from database import Base


class PaymentAccount(Base):
    __tablename__ = "payment_accounts"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="ck_accounts_name_not_blank"),
        CheckConstraint("kind IN ('account','vault')", name="ck_accounts_kind"),
        CheckConstraint("kind != 'vault' OR length(trim(coalesce(purpose, ''))) > 0", name="ck_vault_purpose"),
        CheckConstraint("funding_policy IN ('unreviewed','available','protected')", name="ck_account_funding_policy"),
        CheckConstraint("kind != 'vault' OR funding_policy = 'protected'", name="ck_vault_protected"),
        CheckConstraint("funding_policy != 'protected' OR length(trim(coalesce(purpose, ''))) > 0", name="ck_protected_purpose"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(16), default="account", server_default="account")
    purpose: Mapped[str | None] = mapped_column(String(200))
    funding_policy: Mapped[str] = mapped_column(String(16), default="unreviewed", server_default="unreviewed")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class AccountBalance(Base):
    """An absolute balance as of a date, not a transaction or a delta."""
    __tablename__ = "account_balances"
    __table_args__ = (CheckConstraint("amount_cents >= 0", name="ck_account_balance_nonnegative"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    balance_date: Mapped[date] = mapped_column(Date)
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class AccountFundingChange(Base):
    """Record explicit funding-policy changes without changing balance history."""
    __tablename__ = "account_funding_changes"
    __table_args__ = (
        CheckConstraint("before_policy IN ('unreviewed','available','protected')", name="ck_funding_before"),
        CheckConstraint("after_policy IN ('unreviewed','available','protected')", name="ck_funding_after"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    before_policy: Mapped[str] = mapped_column(String(16))
    after_policy: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))


class AccountTransfer(Base):
    """A confirmed move and its paired balance snapshots, never applied twice."""
    __tablename__ = "account_transfers"
    __table_args__ = (
        CheckConstraint("source_id != destination_id", name="ck_transfer_distinct_accounts"),
        CheckConstraint("amount_cents > 0", name="ck_transfer_positive"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    source_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    destination_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    transfer_date: Mapped[date] = mapped_column(Date)
    source_before_id: Mapped[int] = mapped_column(Integer, ForeignKey("account_balances.id", ondelete="RESTRICT"))
    destination_before_id: Mapped[int] = mapped_column(Integer, ForeignKey("account_balances.id", ondelete="RESTRICT"))
    source_after_id: Mapped[int] = mapped_column(Integer, ForeignKey("account_balances.id", ondelete="RESTRICT"))
    destination_after_id: Mapped[int] = mapped_column(Integer, ForeignKey("account_balances.id", ondelete="RESTRICT"))
    protection_overridden: Mapped[bool] = mapped_column(Boolean, default=False)
    source_purpose: Mapped[str | None] = mapped_column(String(200))
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))

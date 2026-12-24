"""Confirmed set-asides against individual bill occurrences."""
from datetime import date, datetime, timezone

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class BillSetAside(Base):
    __tablename__ = "bill_set_asides"
    __table_args__ = (
        CheckConstraint("amount_cents > 0 AND kept_cents >= 0 AND kept_cents <= amount_cents",
                        name="ck_bill_set_aside_amount"),
        CheckConstraint("(transfer_id IS NULL AND kept_cents = amount_cents) OR "
                        "(transfer_id IS NOT NULL AND kept_cents < amount_cents)",
                        name="ck_bill_set_aside_transfer"),
        Index("ix_bill_set_asides_released", "released_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bill_key: Mapped[str] = mapped_column(String(100))
    bill_name: Mapped[str] = mapped_column(String(200))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    funding_month: Mapped[date | None] = mapped_column(Date)
    renewal_reserve: Mapped[bool] = mapped_column(default=False, server_default=false())
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    kept_cents: Mapped[int] = mapped_column(BigInteger)
    transfer_id: Mapped[int | None] = mapped_column(ForeignKey("account_transfers.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )
    released_at: Mapped[datetime | None] = mapped_column(DateTime)


class AnnualFundingSettings(Base):
    __tablename__ = "annual_funding_settings"
    __table_args__ = (CheckConstraint("id = 1", name="ck_annual_funding_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))


class BillPaymentFeeOverride(Base):
    __tablename__ = "bill_payment_fee_overrides"
    __table_args__ = (CheckConstraint("fee_cents >= 0", name="ck_bill_fee_override_amount"),)

    bill_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    fee_cents: Mapped[int] = mapped_column(BigInteger)


class SentBillPayment(Base):
    __tablename__ = "sent_bill_payments"
    __table_args__ = (
        CheckConstraint("amount_cents > 0", name="ck_sent_bill_payment_amount"),
        CheckConstraint("(voided_at IS NULL AND active_key IS NOT NULL AND active_key = bill_key) OR "
                        "(voided_at IS NOT NULL AND active_key IS NULL)", name="ck_sent_bill_payment_active"),
        CheckConstraint("(cleared_movement_id IS NULL AND cleared_at IS NULL) OR "
                        "(cleared_movement_id IS NOT NULL AND cleared_at IS NOT NULL AND voided_at IS NULL)",
                        name="ck_sent_bill_payment_clearance"),
        UniqueConstraint("cleared_movement_id", name="uq_sent_payment_movement"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bill_key: Mapped[str] = mapped_column(String(100))
    active_key: Mapped[str | None] = mapped_column(String(100), unique=True)
    occurrence_id: Mapped[str | None] = mapped_column(String(36))
    bill_name: Mapped[str] = mapped_column(String(200))
    account_id: Mapped[str] = mapped_column(String(36), ForeignKey("payment_accounts.id", ondelete="RESTRICT"))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    fee_cents: Mapped[int] = mapped_column(BigInteger, server_default="0")
    manual_extra_cents: Mapped[int] = mapped_column(BigInteger, server_default="0")
    sent_date: Mapped[date] = mapped_column(Date)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime)
    cleared_movement_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("import_movements.id", name="fk_sent_payment_movement", ondelete="RESTRICT"),
    )
    cleared_at: Mapped[datetime | None] = mapped_column(DateTime)
    sheet_check_pending: Mapped[bool] = mapped_column(default=False, server_default=false())
    sheets_workbook_id: Mapped[str | None] = mapped_column(String(128))

    @property
    def payment_cents(self):
        return self.amount_cents - self.fee_cents


class BillClearanceUndo(Base):
    __tablename__ = "bill_clearance_undos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"))
    movement_id: Mapped[str] = mapped_column(String(36), ForeignKey("import_movements.id", ondelete="RESTRICT"))
    cleared_at: Mapped[datetime] = mapped_column(DateTime)
    undone_at: Mapped[datetime] = mapped_column(DateTime)


class SplitBillWithdrawal(Base):
    __tablename__ = "split_bill_withdrawals"

    movement_id: Mapped[str] = mapped_column(
        ForeignKey("import_movements.id", ondelete="RESTRICT"), primary_key=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"), index=True)


class BillPaymentSheetReceipt(Base):
    __tablename__ = "bill_payment_sheet_receipts"

    payment_id: Mapped[int] = mapped_column(
        ForeignKey("sent_bill_payments.id", ondelete="RESTRICT"), primary_key=True
    )
    workbook: Mapped[str] = mapped_column(String(255))
    worksheet: Mapped[str] = mapped_column(String(16))
    category: Mapped[str] = mapped_column(String(200))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None)
    )

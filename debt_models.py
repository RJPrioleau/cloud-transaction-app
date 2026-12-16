"""Liability inventory; debt snapshots never participate in asset balances."""
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database import Base


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class DebtAccount(Base):
    __tablename__ = 'debt_accounts'
    __table_args__ = (
        CheckConstraint('length(trim(name)) > 0', name='ck_debt_name'),
        CheckConstraint("debt_type IN ('credit_card','vehicle_loan','personal_loan','other_installment','other_revolving')", name='ck_debt_type'),
        CheckConstraint("status IN ('active','paid_off')", name='ck_debt_status'),
        CheckConstraint('apr_units >= 0', name='ck_debt_apr'),
        CheckConstraint('promotional_apr_units >= 0', name='ck_debt_promo_apr'),
        CheckConstraint('minimum_payment_cents >= 0', name='ck_debt_minimum'),
        CheckConstraint('original_amount_cents >= 0', name='ck_debt_original'),
        CheckConstraint('remaining_term_months >= 0', name='ck_debt_term'),
        CheckConstraint("debt_type = 'credit_card' OR new_purchases_expected IS NULL", name='ck_debt_purchase_assumption'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    debt_type: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16))
    apr_units: Mapped[int | None] = mapped_column(BigInteger)
    minimum_payment_cents: Mapped[int | None] = mapped_column(BigInteger)
    next_due_date: Mapped[date | None] = mapped_column(Date)
    biweekly_payment_cents: Mapped[int | None] = mapped_column(BigInteger)
    biweekly_last_due_date: Mapped[date | None] = mapped_column(Date)
    original_amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    remaining_term_months: Mapped[int | None] = mapped_column(Integer)
    promotional_apr_units: Mapped[int | None] = mapped_column(BigInteger)
    promotional_expiration: Mapped[date | None] = mapped_column(Date)
    prepayment_notes: Mapped[str | None] = mapped_column(String(2000))
    interest_method: Mapped[str | None] = mapped_column(String(200))
    new_purchases_expected: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class DebtBalance(Base):
    __tablename__ = 'debt_balances'
    __table_args__ = (
        CheckConstraint('amount_cents >= 0', name='ck_debt_balance_amount'),
        CheckConstraint('length(trim(note)) > 0', name='ck_debt_balance_note'),
        CheckConstraint('supersedes_id IS NULL OR supersedes_id != id', name='ck_debt_balance_no_self'),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    debt_id: Mapped[str] = mapped_column(String(36), ForeignKey('debt_accounts.id', ondelete='RESTRICT'))
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    balance_date: Mapped[date] = mapped_column(Date)
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    note: Mapped[str] = mapped_column(String(500))
    supersedes_id: Mapped[int | None] = mapped_column(Integer, ForeignKey('debt_balances.id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class DebtBillLink(Base):
    """One explicit identity link and user-controlled regular payment baseline."""
    __tablename__ = 'debt_bill_links'
    __table_args__ = (CheckConstraint('baseline_cents >= 0', name='ck_debt_link_baseline'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    debt_id: Mapped[str] = mapped_column(String(36), ForeignKey('debt_accounts.id', ondelete='RESTRICT'), unique=True)
    debt: Mapped[DebtAccount] = relationship(lazy='selectin')
    bill_schedule_id: Mapped[str] = mapped_column(String(36), ForeignKey('bill_schedules.id', ondelete='RESTRICT'), unique=True)
    baseline_cents: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class HybridPlan(Base):
    """One local payoff scenario. Only settings persist, never projected balances."""
    __tablename__ = 'hybrid_plan'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    settings: Mapped[str] = mapped_column(String)
    revision: Mapped[int] = mapped_column(Integer)


class DebtSnowballLink(Base):
    __tablename__ = 'debt_snowball_links'
    __table_args__ = (
        UniqueConstraint('workbook_id', 'sheet_id', 'slot', name='uq_debt_snowball_slot'),
        CheckConstraint('slot BETWEEN 1 AND 20', name='ck_debt_snowball_slot'),
    )

    workbook_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    sheet_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    debt_id: Mapped[str] = mapped_column(
        String(36), ForeignKey('debt_accounts.id', ondelete='RESTRICT'), primary_key=True)
    slot: Mapped[int] = mapped_column(Integer)


class DebtCyclePlan(Base):
    __tablename__ = 'debt_cycle_plans'
    __table_args__ = (
        CheckConstraint('remaining_cents >= 0 AND extra_cents >= 0', name='ck_debt_cycle_plan_amounts'),
    )

    link_id: Mapped[str] = mapped_column(
        String(36), ForeignKey('debt_bill_links.id', ondelete='RESTRICT'), primary_key=True)
    bill_month: Mapped[date] = mapped_column(Date, primary_key=True)
    remaining_cents: Mapped[int] = mapped_column(BigInteger)
    extra_cents: Mapped[int] = mapped_column(BigInteger)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class DebtBillChange(Base):
    __tablename__ = 'debt_bill_changes'
    __table_args__ = (CheckConstraint('after_cents >= 0', name='ck_debt_link_change_amount'),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    link_id: Mapped[str] = mapped_column(String(36), ForeignKey('debt_bill_links.id', ondelete='RESTRICT'))
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    before_cents: Mapped[int | None] = mapped_column(BigInteger)
    after_cents: Mapped[int] = mapped_column(BigInteger)
    note: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

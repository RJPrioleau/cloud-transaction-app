"""Income sources, calendar projections, and links to received deposits."""
from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, ForeignKey, Index, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


def new_id():
    return str(uuid4())


def utc_timestamp():
    # Store UTC consistently; SQLite does not preserve timezone offsets.
    return datetime.now(timezone.utc).replace(tzinfo=None)


class IncomeSource(Base):
    __tablename__ = "income_sources"
    __table_args__ = (
        CheckConstraint("length(trim(name)) > 0", name="ck_income_sources_name_not_blank"),
        CheckConstraint("expected_net_cents >= 0", name="ck_income_sources_expected_nonnegative"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_timestamp)
    expected_net_cents: Mapped[int | None] = mapped_column(BigInteger)


class OfficialPayDate(Base):
    __tablename__ = "official_pay_dates"
    __table_args__ = (
        CheckConstraint(
            "pay_period_start IS NULL OR pay_period_end IS NULL OR pay_period_start <= pay_period_end",
            name="ck_official_pay_dates_period_order",
        ),
        CheckConstraint("review_status = 'draft'", name="ck_official_pay_dates_draft_only"),
        CheckConstraint("expected_net_override_cents >= 0", name="ck_pay_dates_expected_nonnegative"),
        Index("ix_official_pay_dates_source_date", "income_source_id", "official_pay_date"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    income_source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("income_sources.id", ondelete="RESTRICT"), nullable=False
    )
    official_pay_date: Mapped[date] = mapped_column(Date)
    pay_period_start: Mapped[date | None] = mapped_column(Date)
    pay_period_end: Mapped[date | None] = mapped_column(Date)
    source_reference: Mapped[str | None] = mapped_column(String(500))
    expected_net_override_cents: Mapped[int | None] = mapped_column(BigInteger)
    review_status: Mapped[str] = mapped_column(String(16), default="draft", server_default="draft")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_timestamp)


class IncomeDeposit(Base):
    __tablename__ = "income_deposits"
    __table_args__ = (UniqueConstraint("payday_id", name="uq_income_deposit_payday"),)

    movement_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("import_movements.id", ondelete="RESTRICT"), primary_key=True
    )
    income_source_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("income_sources.id", ondelete="RESTRICT"), index=True
    )
    one_time_label: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_timestamp)
    reimbursement: Mapped[bool] = mapped_column(default=False, server_default=false())
    one_time: Mapped[bool] = mapped_column(default=False, server_default=false())
    payday_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("official_pay_dates.id", name="fk_income_deposit_payday", ondelete="RESTRICT"))
    matched_expected_cents: Mapped[int | None] = mapped_column(BigInteger)


class ProjectIncomePlan(Base):
    """One set of project assumptions from an explicitly chosen date."""
    __tablename__ = "project_income_plans"

    source_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("income_sources.id", ondelete="RESTRICT"), primary_key=True)
    effective_from: Mapped[date] = mapped_column(Date, primary_key=True)
    hourly_cents: Mapped[int] = mapped_column(BigInteger)
    weekly_hour_hundredths: Mapped[int] = mapped_column(BigInteger)
    stub_gross: Mapped[int] = mapped_column(BigInteger)
    stub_taxes: Mapped[int] = mapped_column(BigInteger)
    stub_benefits: Mapped[int] = mapped_column(BigInteger)
    stub_other: Mapped[int] = mapped_column(BigInteger)
    stub_net: Mapped[int] = mapped_column(BigInteger)
    check_benefits: Mapped[int] = mapped_column(BigInteger)
    check_other: Mapped[int] = mapped_column(BigInteger)
    per_diem_daily: Mapped[int] = mapped_column(BigInteger)
    per_diem_days: Mapped[int] = mapped_column(BigInteger)
    per_diem_first_date: Mapped[date | None] = mapped_column(Date)
    stub_federal_taxable: Mapped[int | None] = mapped_column(BigInteger)
    stub_federal_tax: Mapped[int | None] = mapped_column(BigInteger)
    check_federal_exempt: Mapped[int | None] = mapped_column(BigInteger)
    retirement_basis_points: Mapped[int | None] = mapped_column(BigInteger)

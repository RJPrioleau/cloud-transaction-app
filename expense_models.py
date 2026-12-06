"""Reusable expense defaults and saved targets for individual months."""
from datetime import date

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


class ExpenseCategory(Base):
    __tablename__ = "expense_categories"
    __table_args__ = (CheckConstraint("default_cents >= 0", name="ck_expense_default_nonnegative"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    match_name: Mapped[str] = mapped_column(String(200), unique=True)
    default_cents: Mapped[int] = mapped_column(BigInteger)
    starts_month: Mapped[date] = mapped_column(Date)
    retired_month: Mapped[date | None] = mapped_column(Date)


class ExpenseTarget(Base):
    __tablename__ = "expense_targets"
    __table_args__ = (CheckConstraint("planned_cents >= 0", name="ck_expense_target_nonnegative"),)

    category_id: Mapped[int] = mapped_column(ForeignKey("expense_categories.id", ondelete="RESTRICT"),
                                            primary_key=True)
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    planned_cents: Mapped[int] = mapped_column(BigInteger)

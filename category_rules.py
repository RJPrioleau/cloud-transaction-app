"""Local description rules added during upload review."""
from sqlalchemy import String, select
from sqlalchemy.orm import Mapped, mapped_column

from database import Base, create_database_engine, session_scope
from expense_models import ExpenseCategory


class LearnedCategoryRule(Base):
    __tablename__ = "learned_category_rules"

    prefix: Mapped[str] = mapped_column(String(200), primary_key=True)
    category: Mapped[str] = mapped_column(String(200))


def normalized_description(description):
    return " ".join(description.split()).casefold()


def load_rules(database_url):
    engine = create_database_engine(database_url)
    try:
        with session_scope(engine) as db:
            return sorted(db.scalars(select(LearnedCategoryRule)), key=lambda rule: (-len(rule.prefix), rule.prefix))
    finally:
        engine.dispose()


def category_choices(database_url):
    engine = create_database_engine(database_url)
    try:
        with session_scope(engine) as db:
            return set(db.scalars(select(ExpenseCategory.name).where(ExpenseCategory.retired_month.is_(None))))
    finally:
        engine.dispose()


def remember_rules(database_url, rules):
    if not rules:
        return
    engine = create_database_engine(database_url)
    try:
        with session_scope(engine) as db:
            for prefix, category in sorted(rules.items()):
                stored = db.get(LearnedCategoryRule, prefix)
                if stored is None:
                    db.add(LearnedCategoryRule(prefix=prefix, category=category))
                elif stored.category != category:
                    raise ValueError("That description prefix already has a different rule. Shorten or adjust the selection and retry.")
    finally:
        engine.dispose()

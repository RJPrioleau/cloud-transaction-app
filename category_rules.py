"""Local description rules added during upload review."""
from datetime import date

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


def save_review_choices(database_url, rules, new_categories):
    if not rules and not new_categories:
        return
    engine = create_database_engine(database_url)
    try:
        with session_scope(engine) as db:
            persist_review_choices(db, rules, new_categories)
    finally:
        engine.dispose()


def persist_review_choices(db, rules, new_categories):
    for prefix, category in sorted(rules.items()):
        stored = db.get(LearnedCategoryRule, prefix)
        if stored is None:
            db.add(LearnedCategoryRule(prefix=prefix, category=category))
        elif stored.category != category:
            raise ValueError("That description prefix already has a different rule. Shorten or adjust the selection and retry.")
    if new_categories:
        existing = set(db.scalars(select(ExpenseCategory.match_name).where(
            ExpenseCategory.match_name.in_(new_categories))))
        for key, name in new_categories.items():
            if key not in existing:
                db.add(ExpenseCategory(name=name, match_name=key, default_cents=0,
                                       starts_month=date.today().replace(day=1)))

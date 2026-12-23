"""Expense plan snapshots and the budget workbook's Expenses Summary."""
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json

from sqlalchemy import and_, or_, select

from expense_models import ExpenseCategory, ExpenseTarget


EXPENSE_HEADERS = ["DESCRIPTION", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]


def next_month(month):
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


def prior_months(month):
    for _ in range(3):
        month = (month - timedelta(days=1)).replace(day=1)
        yield month


def category_key(name):
    return name.strip().casefold()


def validate_expense_category(name):
    key = category_key(name)
    if (not name or len(name) > 200 or len(key) > 200 or any(c in name for c in "*?~\r\n")
            or name[0] in "=<>"):
        raise ValueError("Enter a category name of up to 200 characters without Sheets formula or wildcard symbols.")
    return key


def month_plan(db, month, current):
    saved = ExpenseTarget
    category = ExpenseCategory
    active = and_(category.starts_month <= month,
                  or_(category.retired_month.is_(None), category.retired_month > month))
    return db.execute(
        select(category, saved)
        .outerjoin(saved, and_(saved.category_id == category.id, saved.month == month))
        .where(or_(saved.category_id.is_not(None), active if month >= current else False))
        .order_by(category.id)
    ).all()


def read_expense_summary(sheet):
    headers = sheet.get("O18:S18")
    if not headers or list(headers[0]) != EXPENSE_HEADERS:
        raise ValueError("The Expenses Summary headers do not match the budget template.")


def expense_actuals(sheet):
    read_expense_summary(sheet)
    actuals = {}
    for row in sheet.get("O19:Q64", value_render_option="UNFORMATTED_VALUE"):
        if len(row) < 3 or not isinstance(row[0], str) or not row[0].strip():
            continue
        key, amount = category_key(row[0]), row[2]
        if key in actuals:
            actuals[key] = None
        elif type(amount) in (int, float):
            actuals[key] = int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        else:
            actuals[key] = None
    return actuals


def suggested_target(actuals, reduction):
    if len(actuals) != 3 or any(amount is None for amount in actuals):
        return None
    scaled = Decimal(sum(actuals)) * (100 - reduction) / 300
    return max(0, int(scaled.quantize(Decimal("1"), rounding=ROUND_HALF_UP)))


def expense_sheet_preview(sheet, plans, destination, *, preserve=False):
    read_expense_summary(sheet)
    stored = sheet.get("O19:P64", value_render_option="FORMULA")
    rows = [list(stored[i]) if i < len(stored) else [] for i in range(46)]
    rows = [(row + ["", ""])[:2] for row in rows]
    available = iter(i for i, (name, amount) in enumerate(rows, 19) if name == "" and amount == "")
    changes, display = [], []
    for category, target in plans:
        name = category.name
        cents = target.planned_cents if target is not None else category.default_cents
        planned_value = cents / 100 if cents else ""
        matches = [(i, label, value) for i, (label, value) in enumerate(rows, 19)
                   if isinstance(label, str) and not label.startswith("=")
                   and category_key(label) == category.match_name]
        if len(matches) > 1:
            raise ValueError(f"More than one Expenses Summary row matches {name}. Review the sheet first.")
        if matches:
            i, label, old = matches[0]
            if preserve and old not in (None, ""):
                continue
            if isinstance(old, str) and old.startswith("="):
                raise ValueError(f"The Planned cell for {name} contains a formula.")
            if old == planned_value:
                continue
            changes.append({"range": f"P{i}", "values": [[planned_value]]})
            display.append((i, label, old, cents))
        else:
            i = next(available, None)
            if i is None:
                raise ValueError("There are not enough open rows in this month's Expenses Summary.")
            changes.append({"range": f"O{i}:P{i}", "values": [[name, planned_value]]})
            display.append((i, name, None, cents))
    version = hashlib.sha256(json.dumps([destination, rows, changes]).encode()).hexdigest()
    return changes, display, version

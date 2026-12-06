"""Create/read operations; the caller owns the transaction via session_scope."""
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
import re

from sqlalchemy import select

from income_models import IncomeDeposit, IncomeSource, OfficialPayDate
from import_models import ImportMovement
from project_income import active_project, per_diem_rows, project_plans, wage_estimate


def parse_net_cents(value):
    """Blank means unknown/inherit; zero is an explicit zero estimate."""
    value = value.strip()
    if not value:
        return None
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value) or len(value) > 22:
        raise ValueError("Enter a nonnegative dollar amount with at most two decimal places, without commas.")
    cents = int(Decimal(value) * 100)
    if cents > 9223372036854775807:
        raise ValueError("Expected pay amount is too large.")
    return cents


def net_amount_text(cents):
    return "" if cents is None else f"{cents // 100}.{cents % 100:02d}"


def expected_net_cents(source, payday, plans=()):
    if payday.expected_net_override_cents is not None:
        return payday.expected_net_override_cents
    plan = active_project(plans, payday.official_pay_date) if plans else None
    return wage_estimate(plan)["net"] if plan else source.expected_net_cents


def income_forecast(session, start, days=90):
    """Project saved occurrences for an inclusive 1–365 day window."""
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("Choose a whole number of days from 1 to 365.")
    end = start + timedelta(days=days)
    query = (
        select(IncomeSource, OfficialPayDate, IncomeDeposit, ImportMovement)
        .join(OfficialPayDate, OfficialPayDate.income_source_id == IncomeSource.id)
        .outerjoin(IncomeDeposit, IncomeDeposit.payday_id == OfficialPayDate.id)
        .outerjoin(ImportMovement, ImportMovement.id == IncomeDeposit.movement_id)
        .where(OfficialPayDate.official_pay_date >= start, OfficialPayDate.official_pay_date < end)
        .order_by(OfficialPayDate.official_pay_date, IncomeSource.name, OfficialPayDate.id)
    )
    rows = []
    plans = defaultdict(list)
    for plan in project_plans(session):
        plans[plan.source_id].append(plan)
    for source, payday, assignment, deposit in session.execute(query):
        current = plans.get(source.id, ())
        amount = assignment.matched_expected_cents if assignment else expected_net_cents(source, payday, current)
        rows.append({"source_id": source.id, "source_name": source.name,
                     "date": payday.official_pay_date, "amount": amount,
                     "received": deposit.amount_cents if deposit else None,
                     "posted_date": deposit.movement_date if deposit else None,
                     "kind": "project_wages" if active_project(current, payday.official_pay_date) else "paycheck",
                     "override": payday.expected_net_override_cents is not None})
    undated = []
    for source in session.scalars(select(IncomeSource).where(IncomeSource.id.in_(plans))):
        weekly, missing_date = per_diem_rows(source, plans[source.id], start, end)
        rows.extend(weekly)
        if missing_date:
            undated.append(source.name)
    rows.sort(key=lambda row: (row["date"], row["source_name"], row["source_id"]))
    return {"start": start, "last_day": end - timedelta(days=1), "rows": rows,
            "total": sum(row["amount"] or 0 for row in rows),
            "unknown": sum(row["amount"] is None for row in rows), "days": days,
            "undated_per_diem": sorted(undated)}


def create_income_source(session, name):
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        raise ValueError("Income source name must contain 1–200 characters.")
    record = IncomeSource(name=name.strip())
    session.add(record)
    session.flush()
    return record


def list_income_sources(session):
    return list(session.scalars(select(IncomeSource).order_by(IncomeSource.name, IncomeSource.id)))


def create_official_pay_date(
    session, income_source_id, official_pay_date,
    pay_period_start=None, pay_period_end=None, source_reference=None,
):
    if not isinstance(income_source_id, str) or not income_source_id.strip():
        raise ValueError("An income source ID is required.")
    for value, required in ((official_pay_date, True), (pay_period_start, False), (pay_period_end, False)):
        if value is None and not required:
            continue
        if not isinstance(value, date) or isinstance(value, datetime):
            raise ValueError("Payday and pay-period values must be calendar dates.")
    if pay_period_start and pay_period_end and pay_period_start > pay_period_end:
        raise ValueError("Pay-period start must not follow its end.")
    if source_reference is not None:
        if not isinstance(source_reference, str) or len(source_reference.strip()) > 500:
            raise ValueError("Source reference must be text of at most 500 characters.")
        source_reference = source_reference.strip() or None
    record = OfficialPayDate(
        income_source_id=income_source_id,
        official_pay_date=official_pay_date,
        pay_period_start=pay_period_start,
        pay_period_end=pay_period_end,
        source_reference=source_reference,
    )
    session.add(record)
    session.flush()
    return record


def list_official_pay_dates(session, income_source_id):
    query = select(OfficialPayDate).where(OfficialPayDate.income_source_id == income_source_id)
    return list(session.scalars(query.order_by(OfficialPayDate.official_pay_date, OfficialPayDate.id)))

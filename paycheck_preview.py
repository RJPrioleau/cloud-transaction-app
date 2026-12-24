"""Read-only funding recommendations in integer cents."""
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import select

from account_repository import latest_balances
from bill_funding_lab import annual_monthly_target, annual_savings_account_id, payment_keys
from bill_funding_models import BillSetAside, SentBillPayment
from funding_checklist import checklist
from income_repository import income_forecast


SPLIT_TRIGGER_CENTS = 10_000


def contributions(eligible, amount):
    """Use the checks with the most remaining capacity to fund one bill."""
    ranked = sorted(eligible, key=lambda pay: (-pay["left"], pay["date"], pay["source_name"]))
    if not ranked or not amount:
        return []
    first, *others = ranked
    if not others:
        return [(first, min(first["left"], amount))]
    second = others[0]
    if first["left"] >= amount:
        # Compare what the two checks would retain if the first covered everything.
        gap = second["left"] - (first["left"] - amount)
        if gap < SPLIT_TRIGGER_CENTS:
            return [(first, amount)]
        second_share = min(second["left"], gap // 2)
        return [(first, amount - second_share), (second, second_share)]
    if first["left"] + second["left"] >= amount:
        second_share = (amount - (first["left"] - second["left"])) // 2
        return [(first, amount - second_share), (second, second_share)]
    result = [(first, first["left"]), (second, second["left"])]
    remainder = amount - first["left"] - second["left"]
    if len(others) > 1 and others[1]["left"] >= remainder:
        result.append((others[1], remainder))
    return result


def annual_forecast_entries(bill, start, end):
    renewal_deadline = bill["deadline"]
    month = start.replace(day=1)
    while month <= end and month < renewal_deadline.replace(day=1):
        next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        deadline = next_month - timedelta(days=1)
        if deadline > end:
            break
        yield dict(bill, deadline=deadline, annual_month=month)
        month = next_month
    if renewal_deadline <= end:
        yield dict(bill, annual_month=None)


def latest_annual_gaps(reviews, through):
    latest = []
    for attempts in reviews.values():
        eligible = [row for row in attempts if row["deadline"] <= through]
        if eligible and (eligible[-1]["gap"] or eligible[-1]["conflict"]):
            latest.append(eligible[-1])
    return latest


def paycheck_preview(db, today=None, days=90):
    today = today or date.today()
    forecast = income_forecast(db, today, days)
    last_day = forecast["last_day"]
    annual_account_id = annual_savings_account_id(db)
    bills = checklist(db, today, window=(today, last_day), include_past_due=True,
                      annual_month=last_day.replace(day=1) if annual_account_id else None)
    paychecks = [dict(row, left=row["amount"] if row["received"] is None else None, allocations=[])
                 for row in forecast["rows"]]

    settled = set()
    manual_due = {}
    for payment in db.scalars(select(SentBillPayment).where(SentBillPayment.voided_at.is_(None))):
        if payment.manual_extra_cents and payment.cleared_at:
            manual_due.update({key: payment.manual_extra_cents for key in payment_keys(payment)})
        else:
            settled.update(payment_keys(payment))
    by_bill, reserved = defaultdict(list), defaultdict(int)
    for item in db.scalars(select(BillSetAside).where(BillSetAside.released_at.is_(None))):
        by_bill[item.bill_key].append(item)
        reserved[item.account_id] += item.amount_cents

    outstanding = []
    for bill in bills["rows"]:
        keys = {bill["key"]}
        if bill["occurrence_id"]:
            keys.add(f'bill:{bill["occurrence_id"]}')
        if keys & settled:
            continue
        annual_plan = bool(bill["annual"] and annual_account_id)
        account_id = annual_account_id if annual_plan else bill["account_id"]
        saved = [item for key in keys for item in by_bill.get(key, ())]
        assigned_accounts = {item.account_id for item in saved}
        if account_id is None and len(assigned_accounts) == 1:
            account_id = next(iter(assigned_accounts))
        assigned_items = [item for item in saved if item.account_id == account_id
                          or (annual_plan and item.renewal_reserve)]
        assigned = sum(item.amount_cents for item in assigned_items)
        amount = bill["confirmed_amount"]
        if amount is None:
            amount = bill["amount_cents"]
        amount = manual_due.get(bill["key"], amount)
        remaining = max(0, amount - assigned)
        conflict = len(assigned_items) != len(saved)
        if remaining or conflict:
            row = dict(bill, amount_cents=amount, remaining=remaining, conflict=conflict, annual_plan=annual_plan)
            if annual_plan:
                outstanding.extend(annual_forecast_entries(
                    dict(row, assigned_items=assigned_items, renewal_deadline=bill["deadline"]), today, last_day))
            else:
                outstanding.append(row)

    gaps, annual_reviews, annual_planned = [], defaultdict(list), defaultdict(int)
    for bill in sorted(outstanding, key=lambda row: (
            row["deadline"], bool(row.get("annual_month")), -row["remaining"], row["key"])):
        month = bill.get("annual_month")
        name = bill["name"]
        remaining = bill["remaining"]
        if bill["annual_plan"]:
            already_planned = annual_planned[bill["key"]]
            remaining -= already_planned
            if month:
                monthly = annual_monthly_target(
                    dict(bill, deadline=bill["renewal_deadline"], renewal_remaining=remaining),
                    bill["assigned_items"], month, bill["deadline"], forecast_before=already_planned)
                if monthly is None:
                    continue
                remaining = monthly["remaining"]
                name += " monthly set-aside"
            else:
                name += " renewal"
        required = remaining
        eligible = [pay for pay in paychecks if pay["left"] and pay["date"] <= bill["deadline"]
                    and (month is None or pay["date"] >= month)]
        if not bill["conflict"]:
            for pay, amount in contributions(eligible, remaining):
                if amount:
                    pay["left"] -= amount
                    pay["allocations"].append((name, bill["deadline"], amount))
                    remaining -= amount
        if bill["annual_plan"]:
            annual_planned[bill["key"]] += required - remaining
            annual_reviews[bill["key"]].append(dict(key=bill["key"], name=name, deadline=bill["deadline"],
                                                   gap=remaining, conflict=bill["conflict"], annual_plan=True))
        elif remaining or bill["conflict"]:
            gaps.append(dict(bill, gap=remaining))
    gaps.extend(latest_annual_gaps(annual_reviews, last_day))
    gaps.sort(key=lambda bill: (bill["deadline"], bill["name"], bill["key"]))

    cash = []
    first_payday = next((pay["date"] for pay in paychecks if pay["received"] is None), None)
    if any(row["gap"] and (first_payday is None or row["deadline"] < first_payday) for row in gaps):
        balances = latest_balances(db)
        for account in bills["accounts"]:
            balance = balances.get(account.id)
            if account.funding_policy == "available" and balance:
                available = balance.amount_cents - reserved[account.id]
                if available > 0:
                    cash.append((account.name, available, balance.balance_date))
    return dict(forecast, paychecks=paychecks, gaps=gaps, cash=cash, annual_reviews=annual_reviews)


def debt_funding_window(db, month, today=None):
    today = today or date.today()
    if month < today.replace(day=1) or month > today + timedelta(days=270):
        raise ValueError("Choose a month within the upcoming forecast.")
    end = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    preview = paycheck_preview(db, today, max(90, (end - today).days))
    planned_bills = checklist(db, today, window=(month, end - timedelta(days=1)))["rows"]
    regular_coverage = defaultdict(int)
    for bill in planned_bills:
        if bill["debt_link_id"] and bill["due_date"] < end:
            amount = bill["confirmed_amount"] if bill["confirmed_amount"] is not None else bill["amount_cents"]
            regular_coverage[bill["debt_link_id"]] += max(0, amount - bill["fee_cents"])
    return dict(month=month, left=sum(pay["left"] or 0 for pay in preview["paychecks"]
                                     if month <= pay["date"] < end),
                gaps=any(bill["deadline"] < end and not bill["annual_plan"] for bill in preview["gaps"]) or
                bool(latest_annual_gaps(preview["annual_reviews"], end - timedelta(days=1))),
                regular_coverage=regular_coverage)


def forecast_extra_limit(window, payments, links):
    if window["gaps"]:
        return 0
    reserved = 0
    for debt_id, amount in payments:
        link = links.get(debt_id)
        funded = window["regular_coverage"].get(link.id, 0) if link else 0
        reserved += max(0, amount - funded)
    return max(0, window["left"] - reserved)

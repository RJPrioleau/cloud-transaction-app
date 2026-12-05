"""Read-only funding recommendations in integer cents."""
from collections import defaultdict
from datetime import date

from sqlalchemy import select

from account_repository import latest_balances
from bill_funding_lab import payment_keys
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


def paycheck_preview(db, today=None, days=90):
    today = today or date.today()
    forecast = income_forecast(db, today, days)
    bills = checklist(db, today, window=(today, forecast["last_day"]), include_past_due=True)
    paychecks = [dict(row, left=row["amount"], allocations=[]) for row in forecast["rows"]]

    settled = set()
    for payment in db.scalars(select(SentBillPayment).where(SentBillPayment.voided_at.is_(None))):
        settled.update(payment_keys(payment))
    by_bill, reserved = defaultdict(int), defaultdict(int)
    for item in db.scalars(select(BillSetAside).where(BillSetAside.released_at.is_(None))):
        by_bill[item.bill_key, item.account_id] += item.amount_cents
        reserved[item.account_id] += item.amount_cents

    outstanding = []
    for bill in bills["rows"]:
        keys = {bill["key"]}
        if bill["occurrence_id"]:
            keys.add(f'bill:{bill["occurrence_id"]}')
        if keys & settled:
            continue
        account_id = bill["account_id"]
        assigned_accounts = {account for key, account in by_bill if key in keys}
        if account_id is None and len(assigned_accounts) == 1:
            account_id = next(iter(assigned_accounts))
        assigned = sum(by_bill.get((key, account_id), 0) for key in keys)
        amount = bill["confirmed_amount"]
        if amount is None:
            amount = bill["amount_cents"]
        remaining = max(0, amount - assigned)
        conflict = bool(assigned_accounts - {account_id})
        if remaining or conflict:
            outstanding.append(dict(bill, remaining=remaining, conflict=conflict))

    gaps = []
    for bill in sorted(outstanding, key=lambda row: (row["deadline"], -row["remaining"], row["key"])):
        eligible = [pay for pay in paychecks if pay["left"] and pay["date"] <= bill["deadline"]]
        remaining = bill["remaining"]
        if not bill["conflict"]:
            for pay, amount in contributions(eligible, remaining):
                if amount:
                    pay["left"] -= amount
                    pay["allocations"].append((bill["name"], bill["deadline"], amount))
                    remaining -= amount
        if remaining or bill["conflict"]:
            gaps.append(dict(bill, gap=remaining))

    cash = []
    first_payday = paychecks[0]["date"] if paychecks else None
    if any(row["gap"] and (first_payday is None or row["deadline"] < first_payday) for row in gaps):
        balances = latest_balances(db)
        for account in bills["accounts"]:
            balance = balances.get(account.id)
            if account.funding_policy == "available" and balance:
                available = balance.amount_cents - reserved[account.id]
                if available > 0:
                    cash.append((account.name, available, balance.balance_date))
    return dict(forecast, paychecks=paychecks, gaps=gaps, cash=cash)

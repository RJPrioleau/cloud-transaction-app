"""Preview planned bills and subscriptions in the corresponding monthly sections."""
import hashlib
import json
from datetime import date

from sqlalchemy import select

from account_models import PaymentAccount
from bill_models import BillSchedule, SubscriptionSchedule
from debt_models import DebtAccount, DebtBillLink, DebtCyclePlan, HybridPlan
from debt_repository import latest_debt_balances
from hybrid_plan import rollover_plan

DATE_EPOCH = date(1899, 12, 30)


SECTIONS = {
    "bill": ("Bills", 18, 19, 46, "H", "J", "N", True),
    "subscription": ("Subscriptions", 51, 52, 64, "H", "J", "N", True),
    "debt": ("Debt", 18, 19, 37, "U", "V", "Y", False),
    "savings": ("Savings", 42, 43, 64, "U", "V", "Y", False),
}


def bill_summary_preview(sheet, forecast, destination):
    changes, entries, snapshots = [], [], []
    debts = {row["name"].casefold() for row in forecast if row["kind"] == "debt"}
    if debts:
        bill_names = {row["name"].casefold() for row in forecast if row["kind"] == "bill"}
        bill_names.update(row[0].strip().casefold() for row in sheet.get("H19:H46")
                          if row and isinstance(row[0], str))
        if debts & bill_names:
            raise ValueError("A debt category already appears in Bills. Review that category in Sheets before filling Debt Summary.")
    for kind, (section, header, first, last, left, planned, right, dated) in SECTIONS.items():
        candidates = [row for row in forecast if row["kind"] == kind]
        if not candidates:
            continue
        headers = sheet.get(f"{left}{header}:{right}{header}")
        expected = ["DESCRIPTION", "DUE", "PLANNED", "ACTUAL", "DIFF."] if dated else [
            "DESCRIPTION", "PLANNED", "ACTUAL", "DIFF."]
        if not headers or list(headers[0][:len(expected)]) != expected:
            raise ValueError(f"The {section} Summary headers do not match the budget template.")
        stored = sheet.get(f"{left}{first}:{planned}{last}", value_render_option="FORMULA")
        width = 3 if dated else 2
        rows = [(list(stored[i] if i < len(stored) else []) + [""] * width)[:width]
                for i in range(last - first + 1)]
        snapshots.append(rows)
        available = iter(i for i, row in enumerate(rows, first) if all(value in ("", None) for value in row))
        for bill in candidates:
            name, due, cents = bill["name"], bill["date"], bill["amount"]
            matching = [(number, row) for number, row in enumerate(rows, first)
                        if isinstance(row[0], str) and row[0].strip().casefold() == name.casefold()]
            if matching:
                if (bill.get("biweekly") or bill.get("rollover")) and cents is not None and len(matching) == 1:
                    number, row = matching[0]
                    if row[-1] in ("", None):
                        changes.append({"range": f"{planned}{number}", "values": [[cents / 100]]})
                        entries.append((section, number, name, due, cents))
                        row[-1] = cents / 100
                continue
            number = next(available, None)
            if number is None:
                raise ValueError(f"The {section} Summary has no room for all planned rows.")
            values = [name, (due - DATE_EPOCH).days] if dated else [name]
            values.append("" if cents is None else cents / 100)
            changes.append({"range": f"{left}{number}:{planned}{number}", "values": [values]})
            entries.append((section, number, name, due, cents))
            rows[number - first] = values
    version = hashlib.sha256(json.dumps([destination, snapshots, changes]).encode()).hexdigest()
    return entries, changes, version


def planned_bill_rows(db, obligations):
    """Group same-category monthly charges so each Sheets Actual is counted once."""
    rows = {}
    for bill in obligations:
        if not bill.charge_is_owed or bill.debt_plan or bill.after_last_owed_month:
            continue
        schedule = bill.bill_schedule or (db.get(SubscriptionSchedule, bill.subscription_schedule_id)
                                          if bill.subscription_schedule_id else None)
        name = (schedule.sheets_category if schedule else None) or bill.name
        key = (bill.kind, name.casefold())
        row = rows.setdefault(key, dict(kind=bill.kind, name=name, date=bill.due_date, amount=0))
        row["date"] = min(row["date"], bill.due_date)
        row["amount"] += bill.funding_needed_cents
    return list(rows.values())


def planned_debt_rows(db, obligations, start, end):
    hybrid = db.get(HybridPlan, 1)
    settings = json.loads(hybrid.settings) if hybrid else {}
    balances = latest_debt_balances(db) if settings.get('biweekly_rollovers') else {}
    active_debts = db.execute(
        select(DebtAccount, BillSchedule)
        .outerjoin(DebtBillLink, DebtBillLink.debt_id == DebtAccount.id)
        .outerjoin(BillSchedule, BillSchedule.id == DebtBillLink.bill_schedule_id)
        .where(DebtAccount.status == "active")
        .order_by(DebtAccount.name, DebtAccount.id)
    )
    rows = {}
    for debt, schedule in active_debts:
        name = (schedule.sheets_category or schedule.name) if schedule else debt.name
        due = debt.next_due_date
        has_required_payment = schedule is None and due is not None and start <= due < end
        rows[debt.id] = dict(kind="debt", name=name, date=due if has_required_payment else None,
                             amount=debt.minimum_payment_cents if has_required_payment else None)
        if schedule is None and debt.biweekly_payment_cents is not None and due is not None:
            anchor = due.toordinal()
            first = anchor + max(0, (start.toordinal() - anchor + 13) // 14) * 14
            last = end.toordinal() - 1
            if debt.biweekly_last_due_date:
                last = min(last, debt.biweekly_last_due_date.toordinal())
            if first <= last:
                count = (last - first) // 14 + 1
                rows[debt.id].update(date=date.fromordinal(first), amount=count * debt.biweekly_payment_cents,
                                     biweekly=True)
    for bill in obligations:
        link = bill.debt_plan
        if not link or link.debt_id not in rows or not bill.charge_is_owed or bill.after_last_owed_month:
            continue
        cycle = db.get(DebtCyclePlan, (link.id, bill.bill_month))
        required = (cycle.remaining_cents if cycle else
                    bill.amount_cents if bill.amount_confirmed_at else link.baseline_cents)
        directed = rollover_plan(settings, link.debt_id, bill.bill_month,
                                 cycle.remaining_cents if cycle else link.baseline_cents,
                                 balances.get(link.debt_id))
        if directed:
            required = directed['remaining'] + directed['rollover'] + (cycle.extra_cents if cycle else 0)
            rows[link.debt_id].update(rollover=directed['rollover'], source=directed['source'])
        rows[link.debt_id].update(date=bill.due_date, amount=required)
    return list(rows.values())


def tracked_savings_rows(db):
    if db.scalar(select(PaymentAccount.id).where(PaymentAccount.name.ilike("52-week plan")).limit(1)):
        return [dict(kind="savings", name="52-week Plan", date=None, amount=None)]
    return []

"""Build a pay-cycle view and atomically record confirmed funding."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import secrets
import json

from sqlalchemy import select, update, union

from account_models import PaymentAccount
from account_repository import latest_balances
from bill_models import BillSchedule, BillOccurrence, SubscriptionSchedule
from bill_funding_models import (
    AnnualFundingSettings, BillClearanceUndo, BillPaymentFeeOverride, BillPaymentSheetReceipt,
    BillSetAside, SentBillPayment, SplitBillWithdrawal,
)
from debt_models import DebtAccount, DebtBillLink, DebtCyclePlan, HybridPlan
from funding_checklist import checklist
from income_models import OfficialPayDate
from income_repository import net_amount_text
from import_models import ImportMovement, ImportRow, SavedImportSheetPost, StatementBalance
from import_repository import evidence
from movement_review import MAX_CENTS
from monthly_bill_repository import confirm_month_amount
from transfer_repository import record_transfer


def annual_savings_account_id(db):
    setting = db.get(AnnualFundingSettings, 1)
    account = db.get(PaymentAccount, setting.account_id) if setting else None
    return account.id if account and account.kind == "account" else None


def annual_monthly_target(row, allocations, month, cutoff, *, forecast_before=0):
    deadline = row["deadline"]
    months = (deadline.year - month.year) * 12 + deadline.month - month.month + 1
    if months > row.get("renewal_months", 12) and deadline > cutoff:
        return None
    if deadline <= cutoff:
        return dict(month=month, target=row["renewal_remaining"], contributed=0, due_now=True,
                    remaining=row["renewal_remaining"])
    contributed_before, contributed_now = forecast_before, 0
    for item in allocations:
        funding_month = item.funding_month or item.created_at.date().replace(day=1)
        if funding_month < month:
            contributed_before += item.amount_cents
        elif funding_month == month:
            contributed_now += item.amount_cents
    target = (max(0, row["amount_cents"] - contributed_before) + months - 1) // months
    return dict(month=month, target=target, contributed=contributed_now, due_now=False,
                remaining=min(row["renewal_remaining"], max(0, target - contributed_now)))


def debt_payment_steps(row, regular, manual, posted_day):
    """Keep one funding key while tracking two distinct bank withdrawals."""
    if regular:
        row.update(regular_payment=regular, manual_extra=regular.manual_extra_cents,
                   automatic_amount=regular.amount_cents, manual_after=posted_day,
                   confirmed_amount=None, fee_cents=0, debt_plan=None)
        if regular.cleared_at:
            row.update(autopay=False, sent=manual, amount_cents=regular.manual_extra_cents)
        else:
            row.update(sent=regular, amount_cents=regular.amount_cents + regular.manual_extra_cents)
        return
    plan = row["debt_plan"]
    if row["autopay"] and row["debt_link_id"] and plan and not row["sent"]:
        extra = plan.get("rollover", 0) + plan["extra"]
        if extra and plan["remaining"] > 0:
            row.update(manual_extra=extra, automatic_amount=row["amount_cents"] - extra)
        elif extra:
            row["autopay"] = False


def expected_amount(row):
    return row["automatic_amount"] if row.get("manual_extra") and not row.get("regular_payment") else row["amount_cents"]


def funding_plan(db, cycle, default_id, today=None):
    today = today or date.today()
    pay_date = OfficialPayDate.official_pay_date
    upcoming = list(db.scalars(select(pay_date).where(pay_date > today).distinct().order_by(pay_date).limit(2)))
    if cycle == "next":
        payday, cutoff = (upcoming + [None, None])[:2]
    elif cycle == "previous":
        recent = list(db.scalars(select(pay_date).where(pay_date <= today)
                                 .distinct().order_by(pay_date.desc()).limit(2)))
        payday, cutoff = reversed(recent) if len(recent) == 2 else (None, None)
    else:
        payday = db.scalar(select(pay_date).where(pay_date <= today).order_by(pay_date.desc()).limit(1))
        cutoff = upcoming[0] if upcoming else None
    annual_account_id = annual_savings_account_id(db)
    plan_month = (payday if cycle == "next" and payday else today).replace(day=1)
    active = list(db.scalars(select(BillSetAside).where(BillSetAside.released_at.is_(None)).order_by(BillSetAside.id)))
    payments = list(db.scalars(select(SentBillPayment).where(SentBillPayment.voided_at.is_(None))
                               .order_by(SentBillPayment.sent_date.desc(), SentBillPayment.id.desc())))
    by_key = {payment.bill_key: payment for payment in payments}
    regulars = {p.bill_key.removeprefix("autopay:"): p for p in payments if p.manual_extra_cents}
    open_manual = {key for key in regulars if key not in by_key or not by_key[key].cleared_at}
    posted_days = dict(db.execute(select(ImportMovement.id, ImportMovement.movement_date).where(
        ImportMovement.id.in_([p.cleared_movement_id for p in regulars.values()]))).all()) if regulars else {}
    preview = checklist(db, today, window=(payday, cutoff if payday else None),
                        open_manual=open_manual if cycle == "current" else (),
                        annual_month=plan_month if annual_account_id and cycle != "previous" else None,
                        active_annual_keys={item.bill_key for item in active} if annual_account_id else (),
                        autopay_since=plan_month if cycle == "current" else None)
    accounts = {account.id: account for account in preview["accounts"]}
    balances = latest_balances(db)
    pending = [payment for payment in payments if payment.cleared_at is None]
    receipts = {receipt.payment_id: receipt for receipt in db.scalars(select(BillPaymentSheetReceipt))}
    cleared = sorted((payment for payment in payments if payment.cleared_at),
                     key=lambda payment: (payment.cleared_at, payment.id), reverse=True)
    by_occurrence = {p.occurrence_id: p for p in payments if p.occurrence_id and not p.manual_extra_cents}
    locked_keys = {key for payment in pending for key in payment_keys(payment)}
    for key in open_manual:
        locked_keys.update(payment_keys(regulars[key]))
    by_bill, reserved = defaultdict(list), defaultdict(int)
    for item in active:
        by_bill[item.bill_key].append(item)
        reserved[item.account_id] += item.amount_cents

    hybrid = db.get(HybridPlan, 1)
    settings = json.loads(hybrid.settings) if hybrid else {}
    links = {link.id: link.debt_id for link in db.scalars(select(DebtBillLink))}
    groups, unassigned = {}, []
    for row in preview["rows"]:
        earlier = row["deadline"] <= payday
        if earlier and cycle in ("previous", "next"):
            continue
        saved = list(by_bill[row["key"]])
        if row["occurrence_id"] and not row["key"].startswith("bill:"):
            saved.extend(by_bill[f"bill:{row['occurrence_id']}"])
        row["sent"] = by_key.get(row["key"]) or by_occurrence.get(row["occurrence_id"])
        if not row["sent"] and row["debt_link_id"]:
            apply_hybrid_minimum(row, links[row["debt_link_id"]], settings)
        regular = regulars.get(row["key"])
        debt_payment_steps(row, regular, row["sent"], posted_days.get(regular.cleared_movement_id) if regular else None)
        target = row["account_id"] or (saved[0].account_id if saved else
                                      row["sent"].account_id if row["sent"] else default_id)
        if row["annual"] and annual_account_id:
            if row["sent"]:
                target = row["sent"].account_id
            elif not (row["use_payment_account"] and row["account_id"] and row["deadline"] <= cutoff):
                target = annual_account_id
        row["earlier"] = earlier
        row["needs_review"] = earlier or row["past_due"]
        assigned = [item for item in saved if item.account_id == target or (row["annual"] and
                    (item.renewal_reserve or (row["use_payment_account"] and item.account_id == annual_account_id)))]
        row["off_account_reserves"] = [item for item in assigned if item.account_id != target]
        row["assigned"] = sum(item.amount_cents for item in assigned)
        row["conflict"] = len(assigned) != len(saved)
        if row["confirmed_amount"] is not None:
            row["amount_cents"] = row["confirmed_amount"]
        row["remaining"] = max(0, row["amount_cents"] - row["assigned"])
        row["renewal_remaining"] = row["remaining"]
        row["annual_target"] = None
        if row["annual"] and annual_account_id:
            if row["sent"] and row["deadline"] > cutoff:
                continue
            monthly = annual_monthly_target(row, assigned, plan_month, cutoff)
            if monthly is None:
                continue
            row["annual_target"] = monthly
            row["remaining"] = monthly["remaining"]
        row["excess"] = max(0, row["assigned"] - row["amount_cents"]) if row["debt_plan"] else 0
        row["debt_plan_editable"] = bool(cycle in ("current", "next") and row["debt_link_id"]
                                         and not regular and not row["sent"])
        if row["debt_plan_editable"]:
            row["lender_due"] = (row["debt_plan"]["remaining"] if row["debt_plan"] else
                                 row["amount_cents"] - row["fee_cents"])
        if row["key"] in open_manual or (row["sent"] and row["sent"].cleared_at is None):
            locked_keys.update(item.bill_key for item in saved)
        if target in accounts:
            groups.setdefault(target, []).append(row)
        else:
            unassigned.append(row)

    csv_posted = set(db.scalars(select(SavedImportSheetPost.movement_id).where(
        SavedImportSheetPost.outcome.in_(("added", "existing")),
        SavedImportSheetPost.movement_id.in_([p.cleared_movement_id for p in cleared]))))
    posted_ids = set(receipts) | {p.id for p in cleared if p.cleared_movement_id in csv_posted}
    fingerprint = (
        preview["version"], hybrid.revision if hybrid else None, today, cycle, default_id, annual_account_id,
        [(account.id, account.funding_policy, account.purpose) for account in accounts.values()],
        [(key, balance.id) for key, balance in sorted(balances.items())],
        [item.id for item in active],
        [(payment.id, payment.cleared_movement_id, payment.cleared_at) for payment in payments],
    )
    plan = dict(posted_ids=posted_ids, payday=payday, cutoff=preview["cutoff"], today=today, accounts=accounts,
                balances=balances, active=active, reserved=reserved, groups=groups,
                unassigned=unassigned, pending=pending, locked_keys=locked_keys, annual_account_id=annual_account_id,
                needs_sheets=[payment for payment in cleared if payment.id not in receipts],
                posted_sheets=[(payment, receipts[payment.id]) for payment in cleared if payment.id in receipts][:20],
                version=sha256(repr(fingerprint).encode()).hexdigest())
    if cycle == "previous":
        plan["history"] = [r for r in preview["rows"] if payday < r["deadline"] <= cutoff
                           and (r["sent"] or r["amount_cents"])]
    else:
        plan["coverage"] = account_coverage(plan)
    return plan


def account_coverage(plan):
    """Partition obligations without consuming a set-aside twice."""
    held = defaultdict(int)
    for item in plan["active"]:
        held[item.account_id, item.bill_key] += item.amount_cents
    outstanding = defaultdict(int)
    sent = defaultdict(int)
    for payment in plan["pending"]:
        # A payment may predate materialization of its recurring occurrence.
        covered = sum(held.pop((payment.account_id, key), 0) for key in payment_keys(payment))
        sent[payment.account_id] += payment.amount_cents
        outstanding[payment.account_id] += max(0, payment.amount_cents - covered)

    rows = []
    for key, account in plan["accounts"].items():
        balance = plan["balances"].get(key)
        reserved = plan["reserved"].get(key, 0)
        committed = reserved + outstanding[key]
        unpaid = [r for r in plan["groups"].get(key, []) if not r["sent"]]
        needed = sum(r["remaining"] for r in unpaid if not r["earlier"])
        earlier = sum(r["remaining"] for r in unpaid if r["earlier"])
        elsewhere = [(r["name"], item.amount_cents, plan["accounts"][item.account_id].name)
                     for r in unpaid for item in r["off_account_reserves"]]
        cushion = 10000 if account.name.strip().casefold() == "sofi savings (bill pay)" else 0
        obligations = committed + needed + earlier
        required = obligations + cushion
        status, replenish, surplus = "Unknown", None, None
        if balance and plan["payday"] and plan["cutoff"]:
            difference = balance.amount_cents - required
            replenish, surplus = max(0, -difference), max(0, difference)
            if balance.amount_cents < obligations:
                status = "Underfunded"
            elif replenish:
                status = "Cushion depleted"
            else:
                status = "Covered"
        rows.append(dict(id=key, account=account, balance=balance, reserved=reserved,
                         sent=sent[key], outstanding=outstanding[key], committed=committed, needed=needed,
                         earlier=earlier, elsewhere=elsewhere, cushion=cushion, required=required,
                         status=status, replenish=replenish, surplus=surplus,
                         conflict=any(r["conflict"] for r in unpaid)))
    return dict(rows=rows, unassigned=sum(r["remaining"] for r in plan["unassigned"] if not r["sent"]))


def apply_hybrid_minimum(row, debt_id, settings):
    period = row["bill_month"].isoformat()[:7]
    minimum = settings.get("minimums", {}).get(period, {}).get(debt_id)
    if minimum is None:
        return
    posted = sum(p["amount"] for p in settings.get("posted", {}).get(debt_id, [])
                 if p["day"][:7] == period)
    remaining = max(0, minimum - posted)
    plan = row["debt_plan"] or dict(extra=0, revision=0)
    plan.update(remaining=remaining, hybrid=True, minimum=minimum, posted=posted)
    amount = remaining + plan.get("rollover", 0) + plan["extra"]
    fee = row["default_fee"] if row["fee_override"] is None else row["fee_override"]
    row.update(debt_plan=plan, confirmed_amount=None, amount_cents=amount + fee if amount else 0,
               fee_cents=fee if amount else 0, basis="Hybrid minimum less posted payments plus Lab extra")


def cycle_progress(plan):
    counts = dict(needs_action=0, sent=0, autopay=0, posted=0, earlier=0, needs_funding=0)
    synced = 0
    counts['earlier_bills'] = []
    counts['steps'] = []
    for row in [*plan['unassigned'], *(row for group in plan['groups'].values() for row in group)]:
        payment = row['sent']
        if row.get("manual_extra"):
            counts['steps'].append(row)
        monthly_target = row['annual_target']
        if monthly_target and not monthly_target['due_now']:
            continue
        if not payment and not row['amount_cents']:
            continue
        if row['earlier']:
            if payment is None or payment.cleared_at is None:
                counts['earlier'] += 1
                counts['earlier_bills'].append(row)
        elif (payment is None and row.get('autopay') and not row['remaining']
              and not row.get('off_account_reserves') and not row['conflict'] and not row['past_due']):
            counts['autopay'] += 1
        elif payment is None:
            counts['needs_action'] += 1
            counts['needs_funding'] += int(row['remaining'] > 0)
        elif payment.cleared_at is None:
            counts['sent'] += 1
        else:
            counts['posted'] += 1
            posted_ids = plan.get('posted_ids', ())
            synced += int(getattr(payment, 'id', None) in posted_ids and
                          (not row.get("regular_payment") or row["regular_payment"].id in posted_ids))
    counts['total'] = counts['needs_action'] + counts['sent'] + counts['autopay'] + counts['posted']
    counts['complete'] = bool(plan.get('payday') and plan.get('cutoff') and synced
                              and synced == counts['total'] and not counts['earlier'])
    return counts


def confirm_funding(db, *, cycle, default_id, version, destination, selected, kept, transfer_amount,
                    source, transfer_date, confirmed, override, today=None, annual_amounts=None):
    if not confirmed:
        raise ValueError("Confirm the reviewed balances and funding before saving.")
    plan = locked_plan(db, cycle, default_id, version, today)
    keys = set(selected)
    rows = [row for row in plan["groups"].get(destination, [])
            if row["key"] in keys and row["remaining"] and not row["conflict"] and not row["sent"]]
    if not keys or keys != {row["key"] for row in rows}:
        raise ValueError("Select bills with a remaining amount in this destination.")
    amounts = {}
    for row in rows:
        amount = (annual_amounts or {}).get(row["key"], row["remaining"]) if row["annual_target"] else row["remaining"]
        if amount is None or not 0 < amount <= row["remaining"]:
            raise ValueError("Enter a positive annual set-aside up to the remaining amount shown.")
        amounts[row["key"]] = amount
    required = sum(amounts.values())
    if required > 9223372036854775807:
        raise ValueError("The selected funding total exceeds the supported amount.")
    if kept < 0 or kept > required or transfer_amount != required - kept:
        raise ValueError("Review the amount to keep and the resulting transfer total again.")
    balances, reserved = plan["balances"], plan["reserved"]
    dest_balance = balances.get(destination)
    if dest_balance is None or kept > dest_balance.amount_cents - reserved[destination]:
        raise ValueError("Confirm the destination balance. It must cover existing set-asides plus the amount to keep.")
    if kept and plan["accounts"][destination].funding_policy == "protected" and not override:
        raise ValueError("Confirm use of protected money before setting it aside.")
    transfer = None
    if transfer_amount:
        if source not in plan["accounts"] or source == destination:
            raise ValueError("Choose a different account to transfer from.")
        source_name = plan["accounts"][source].name
        source_balance = balances.get(source)
        if source_balance is None:
            raise ValueError(f"{source_name} has no recorded balance. Record its current balance first.")
        available = max(0, source_balance.amount_cents - reserved[source])
        if transfer_amount > available:
            raise ValueError(
                f"{source_name} can cover ${net_amount_text(available)} after existing set-asides. "
                f"This transfer needs ${net_amount_text(transfer_amount)}. "
                "Choose another source or update the balance if it has changed."
            )
        transfer = record_transfer(db, source, destination, transfer_amount, transfer_date, secrets.token_hex(32),
                                   source_balance.id, dest_balance.id, confirmed=True, override_protection=override,
                                   note="Confirmed in Bill Pay Lab", today=plan["today"])
    for row in rows:
        amount = amounts[row["key"]]
        existing = min(kept, amount)
        kept -= existing
        db.add(BillSetAside(bill_key=row["key"], bill_name=row["name"], account_id=destination,
                           amount_cents=amount, kept_cents=existing,
                           funding_month=row["annual_target"]["month"] if row["annual_target"] else None,
                           transfer_id=transfer.id if existing < amount else None))


def save_annual_savings_account(db, *, cycle, default_id, version, account_id):
    plan = locked_plan(db, cycle, default_id, version)
    account = plan["accounts"].get(account_id)
    if account is None or account.kind != "account":
        raise ValueError("Choose the existing account you use as main savings.")
    setting = db.get(AnnualFundingSettings, 1)
    if setting:
        setting.account_id = account.id
    else:
        db.add(AnnualFundingSettings(id=1, account_id=account.id))


def locked_plan(db, cycle, default_id, version, today=None):
    # Serialize with local balance and transfer writers before comparing the review.
    db.execute(update(PaymentAccount).values(name=PaymentAccount.name))
    plan = funding_plan(db, cycle, default_id, today)
    if version != plan["version"]:
        raise ValueError("This plan was out of date. The latest bills, balances, and payment activity are shown below. Review them before trying again.")
    return plan


def bill_amount_review_rows(plan):
    rows = plan["unassigned"] + [row for group in plan["groups"].values() for row in group]
    return sorted((row for row in rows if row["bill_schedule_id"] and not row["statement_confirmed"]
                   and not row["sent"] and not row.get("regular_payment") and row["deadline"] <= plan["cutoff"]),
                  key=lambda row: (row["deadline"], row["due_date"], row["name"], row["key"]))


def confirm_cycle_bill_amounts(db, *, cycle, default_id, version, amounts, confirmed):
    if not confirmed:
        raise ValueError("Confirm that you checked the entered amounts against your statements.")
    plan = locked_plan(db, cycle, default_id, version)
    eligible = {row["key"]: row for row in bill_amount_review_rows(plan)}
    if not amounts.keys() <= eligible.keys():
        raise ValueError("Choose only unconfirmed bill amounts from the current review.")
    for key, amount in amounts.items():
        row = eligible[key]
        schedule = db.get(BillSchedule, row["bill_schedule_id"])
        confirm_month_amount(db, schedule, row["bill_month"], amount, confirmed=True, today=plan["today"])
    return len(amounts)


def release_funding(db, *, cycle, default_id, version, allocation_id):
    plan = locked_plan(db, cycle, default_id, version)
    item = next((item for item in plan["active"] if str(item.id) == allocation_id), None)
    if item is None:
        raise ValueError("Choose an active set-aside to release.")
    if item.bill_key in plan["locked_keys"]:
        raise ValueError("This set-aside covers a payment marked Sent. Correct the sent entry before releasing it.")
    item.released_at = datetime.now(timezone.utc).replace(tzinfo=None)


def reserve_annual_renewal(db, *, cycle, default_id, version, bill_key, account_id, confirmed, override):
    if not confirmed:
        raise ValueError("Confirm the existing money to reserve for this renewal.")
    plan = locked_plan(db, cycle, default_id, version)
    renewal = next(((destination, row) for destination, rows in plan["groups"].items() for row in rows
                    if row["key"] == bill_key and row["annual_target"] and not row["sent"]
                    and not row["conflict"] and row["renewal_remaining"]), None)
    if renewal is None:
        raise ValueError("Choose an unpaid annual renewal with funding still needed.")
    destination, row = renewal
    account = plan["accounts"].get(account_id)
    balance = plan["balances"].get(account_id)
    amount = row["renewal_remaining"]
    if not account or account_id == destination:
        raise ValueError("Choose the other account already holding the renewal money.")
    if not balance or balance.amount_cents - plan["reserved"][account_id] < amount:
        raise ValueError("The selected account's recorded balance after other set-asides must cover the renewal.")
    if account.funding_policy == "protected" and not override:
        raise ValueError("Confirm use of protected money for this renewal.")
    db.add(BillSetAside(bill_key=bill_key, bill_name=row["name"], account_id=account_id,
                        amount_cents=amount, kept_cents=amount, renewal_reserve=True,
                        funding_month=plan["today"].replace(day=1)))


def save_debt_cycle_plan(db, *, cycle, default_id, version, bill_key, remaining, extra):
    plan = locked_plan(db, cycle, default_id, version)
    rows = plan["unassigned"] + [row for group in plan["groups"].values() for row in group]
    row = next((row for row in rows if row["key"] == bill_key and row["debt_plan_editable"]), None)
    if row is None:
        raise ValueError("Choose an unsent linked debt in the current or next pay cycle.")
    fee = row["default_fee"] if row["fee_override"] is None else row["fee_override"]
    rollover = (row["debt_plan"] or {}).get("rollover", 0)
    if (remaining is None or remaining < 0 or extra < 0 or
            remaining + rollover + extra + fee > 9223372036854775807):
        raise ValueError("Enter the lender's remaining due, including zero, and a valid optional extra.")
    if (row["debt_plan"] or {}).get("hybrid") and remaining != row["debt_plan"]["remaining"]:
        raise ValueError("Update this month's confirmed minimum in the Hybrid payoff plan.")
    identity = (row["debt_link_id"], row["bill_month"])
    entry = db.get(DebtCyclePlan, identity)
    if entry is None:
        db.add(DebtCyclePlan(link_id=identity[0], bill_month=identity[1],
                             remaining_cents=remaining, extra_cents=extra))
    else:
        entry.remaining_cents = remaining
        entry.extra_cents = extra
        entry.revision += 1


def debt_extra_options(db, month, today=None):
    active_links = {link.id: debt for link, debt in db.execute(
        select(DebtBillLink, DebtAccount).join(DebtAccount, DebtAccount.id == DebtBillLink.debt_id)
        .where(DebtAccount.status == "active"))}
    options = {}
    for cycle in ("current", "next"):
        plan = funding_plan(db, cycle, "", today)
        rows = plan["unassigned"] + [row for group in plan["groups"].values() for row in group]
        for row in rows:
            debt = active_links.get(row["debt_link_id"])
            if debt is None or not row["debt_plan_editable"] or row["bill_month"] != month:
                continue
            options.setdefault(row["key"], dict(
                value=f'{cycle}|{row["key"]}|{plan["version"]}',
                debt_id=debt.id, debt_name=debt.name, due_date=row["due_date"], key=row["key"],
                cycle=cycle, version=plan["version"],
                remaining=row["debt_plan"]["remaining"] if row["debt_plan"] else None,
                current_extra=row["debt_plan"]["extra"] if row["debt_plan"] else None,
            ))
    return sorted(options.values(), key=lambda option: (option["due_date"], option["debt_name"].casefold()))


def save_payment_fee_override(db, *, cycle, default_id, version, bill_key, fee):
    plan = locked_plan(db, cycle, default_id, version)
    rows = plan["unassigned"] + [row for group in plan["groups"].values() for row in group]
    row = next((row for row in rows if row["key"] == bill_key and not row["sent"]
                and not row.get("regular_payment")), None)
    if row is None:
        raise ValueError("Choose an unsent bill from this plan.")
    payment = row["amount_cents"] - row["fee_cents"]
    effective = row["default_fee"] if fee is None else fee
    if payment and payment + effective > 9223372036854775807:
        raise ValueError("The payment and fee exceed the supported amount.")
    if row["occurrence_id"] and bill_key != f'bill:{row["occurrence_id"]}':
        old = db.get(BillPaymentFeeOverride, f'bill:{row["occurrence_id"]}')
        if old:
            db.delete(old)
    existing = db.get(BillPaymentFeeOverride, bill_key)
    if fee is not None:
        if existing:
            existing.fee_cents = fee
        else:
            db.add(BillPaymentFeeOverride(bill_key=bill_key, fee_cents=fee))
    elif existing:
        db.delete(existing)


def allocation_part(item, amount, kept, released_at=None):
    return BillSetAside(bill_key=item.bill_key, bill_name=item.bill_name, account_id=item.account_id,
                        amount_cents=amount, kept_cents=kept,
                        transfer_id=item.transfer_id if kept < amount else None,
                        created_at=item.created_at, released_at=released_at, funding_month=item.funding_month)


def release_debt_excess(db, *, cycle, default_id, version, destination, bill_key):
    plan = locked_plan(db, cycle, default_id, version)
    row = next((row for row in plan["groups"].get(destination, []) if row["key"] == bill_key), None)
    if not row or row["sent"] or not row["excess"]:
        raise ValueError("Choose an unsent debt payment with an excess set-aside.")
    keys = {bill_key, f'bill:{row["occurrence_id"]}'}
    remaining = row["excess"]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for item in reversed(plan["active"]):
        if item.account_id != destination or item.bill_key not in keys:
            continue
        item.released_at = now
        retained = item.amount_cents - remaining
        if retained > 0:
            db.add(allocation_part(item, retained, min(item.kept_cents, retained)))
        remaining -= min(remaining, item.amount_cents)
        if not remaining:
            break


def mark_payment_sent(db, *, cycle, default_id, version, destination, bill_key, amount, sent_date):
    plan = locked_plan(db, cycle, default_id, version)
    row = next((row for row in plan["groups"].get(destination, []) if row["key"] == bill_key), None)
    if not row or row["sent"] or row["conflict"] or row["renewal_remaining"] or not row["assigned"]:
        raise ValueError("Choose a funded bill without a payment already marked Sent.")
    if row["requires_two_withdrawals"]:
        raise ValueError("Review both withdrawals before clearing this subscription.")
    if row["autopay"]:
        raise ValueError("Confirm the posted withdrawal for this autopay bill.")
    if row["off_account_reserves"]:
        raise ValueError("Reserve the renewal in the payment account before marking it Sent.")
    if not amount or amount > row["assigned"]:
        raise ValueError("Enter a positive payment amount no higher than the amount set aside for this bill.")
    if row.get("regular_payment") and (amount != row["manual_extra"] or sent_date < row["manual_after"]):
        raise ValueError("Record the full manual extra only after the regular withdrawal posts.")
    if row["debt_plan"] and amount != row["amount_cents"]:
        raise ValueError("The amount sent must equal the combined debt plan. Review the plan first.")
    if row["fee_cents"] and amount != row["amount_cents"]:
        raise ValueError("The amount sent must include the planned fee. Review the payment amount first.")
    if row["annual"] and amount != row["amount_cents"]:
        raise ValueError("Record the full annual renewal as one payment.")
    if sent_date > plan["today"]:
        raise ValueError("Enter the date you sent the payment, today or earlier.")
    db.add(SentBillPayment(bill_key=bill_key, active_key=bill_key, occurrence_id=row["occurrence_id"],
                           bill_name=row["name"], account_id=destination, amount_cents=amount,
                           fee_cents=row["fee_cents"], sent_date=sent_date))


def undo_payment_sent(db, *, cycle, default_id, version, payment_id):
    plan = locked_plan(db, cycle, default_id, version)
    payment = next((payment for payment in plan["pending"] if str(payment.id) == payment_id), None)
    if payment is None:
        raise ValueError("Choose a payment awaiting clearance.")
    if payment.manual_extra_cents:
        raise ValueError("Match the original autopay again before recording the manual extra.")
    payment.active_key = None
    payment.voided_at = datetime.now(timezone.utc).replace(tzinfo=None)


def payment_keys(payment):
    keys = {payment.bill_key.removeprefix("autopay:")}
    if payment.occurrence_id:
        keys.add(f"bill:{payment.occurrence_id}")
    return keys


def used_withdrawals():
    return union(select(SentBillPayment.cleared_movement_id).where(SentBillPayment.cleared_movement_id.is_not(None)),
                 select(SplitBillWithdrawal.movement_id))


def withdrawal_query(payment):
    return (select(ImportMovement, ImportRow).join(ImportRow, ImportRow.movement_id == ImportMovement.id)
            .where(ImportMovement.kind == "transaction", ImportMovement.account_id == payment.account_id,
                   ImportMovement.amount_cents == -payment.amount_cents,
                   ImportMovement.movement_date >= payment.sent_date,
                   ImportRow.bank_posted.is_(True), ImportRow.state.in_(("applied", "included")),
                   ImportMovement.id.not_in(used_withdrawals())))


def split_withdrawal_options(db, plan):
    receipts = db.execute(select(ImportMovement, SavedImportSheetPost)
        .join(SavedImportSheetPost, SavedImportSheetPost.movement_id == ImportMovement.id)
        .where(ImportMovement.kind == "transaction", ImportMovement.amount_cents < 0,
               ImportMovement.movement_date <= plan["today"],
               SavedImportSheetPost.outcome.in_(("added", "existing")),
               ImportMovement.id.not_in(used_withdrawals()))
        .order_by(ImportMovement.movement_date, ImportMovement.id)).all()
    by_bill = defaultdict(list)
    for movement, receipt in receipts:
        by_bill[movement.account_id, movement.movement_date.replace(day=1),
                receipt.category.strip().casefold()].append((movement, receipt))
    options = {}
    for account_id, rows in plan["groups"].items():
        for row in rows:
            if row["sent"] or row["conflict"] or row["annual"] or row["debt_link_id"] or not row["occurrence_id"]:
                continue
            candidates = by_bill[account_id, row["due_date"].replace(day=1), row["name"].strip().casefold()]
            if len(candidates) >= 2 or row["requires_two_withdrawals"]:
                options[row["key"]] = candidates
    return options


def clear_posted_split(db, *, cycle, default_id, version, destination, bill_key, movement_ids, confirmed):
    if not confirmed:
        raise ValueError("Confirm that the selected withdrawals fully settled this bill.")
    if len(movement_ids) < 2 or len(set(movement_ids)) != len(movement_ids):
        raise ValueError("Choose at least two different withdrawals.")
    plan = locked_plan(db, cycle, default_id, version)
    row = next((row for row in plan["groups"].get(destination, []) if row["key"] == bill_key), None)
    if row and row["requires_two_withdrawals"] and len(movement_ids) != 2:
        raise ValueError("Choose exactly two withdrawals for this subscription.")
    candidates = split_withdrawal_options(db, plan).get(bill_key, ())
    selected = [(movement, receipt) for movement, receipt in candidates if movement.id in movement_ids]
    if row is None or len(selected) != len(movement_ids):
        raise ValueError("Choose unused withdrawals already in Sheets for this bill and payment account.")
    destinations = {(receipt.workbook_id, receipt.worksheet, receipt.category) for _, receipt in selected}
    if len(destinations) != 1:
        raise ValueError("Choose withdrawals posted to the same worksheet and Budget Name.")
    workbook, worksheet, category = destinations.pop()
    total = sum(-movement.amount_cents for movement, _ in selected)
    if total > MAX_CENTS:
        raise ValueError("The selected withdrawals exceed the supported amount.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    payment = SentBillPayment(bill_key=bill_key, active_key=bill_key, occurrence_id=row["occurrence_id"],
        bill_name=row["name"], account_id=destination, amount_cents=total, sent_date=selected[0][0].movement_date,
        cleared_movement_id=selected[-1][0].id, cleared_at=now, sheets_workbook_id=workbook)
    db.add(payment)
    db.flush()
    for movement, _ in selected:
        db.add(SplitBillWithdrawal(payment_id=payment.id, movement_id=movement.id))
    year = 2027 if worksheet == "DEC 26" else selected[0][0].movement_date.year
    db.add(BillPaymentSheetReceipt(payment_id=payment.id, workbook=f"{year} budget workbook",
                                   worksheet=worksheet, category=category))
    for allocation in plan["active"]:
        if allocation.account_id == destination and allocation.bill_key in payment_keys(payment):
            allocation.released_at = now


def payment_matches(db, payment):
    return [
        dict(movement=movement, row=row, description=evidence(row)["description"],
             included=db.scalar(select(StatementBalance.id).where(StatementBalance.batch_id == row.batch_id)) is not None)
        for movement, row in db.execute(withdrawal_query(payment).order_by(
            ImportMovement.movement_date, ImportRow.id))
    ]


def withdrawal_suggestions(db, plan):
    for rows in plan["groups"].values():
        for row in rows:
            payment = row["sent"]
            if payment and not payment.cleared_at:
                payment.adjusted = adjusted_withdrawal(db, row, payment, plan["today"])
    return {
        payment.id: payment_matches(db, payment) for payment in plan["pending"]
    }


def expected_autopay(row, account_id, today):
    if (not row["autopay"] or row["sent"] or row["conflict"] or row["requires_two_withdrawals"]
            or not row["amount_cents"] or row["due_date"] > today):
        return None
    return SentBillPayment(
        bill_key=row["key"], active_key=row["key"], occurrence_id=row["occurrence_id"],
        bill_name=row["name"], account_id=account_id, amount_cents=expected_amount(row),
        fee_cents=row["fee_cents"], sent_date=row["due_date"],
    )


def adjusted_withdrawal(db, row, payment, today):
    """Only a single unused receipt for this bill can suggest a different amount."""
    if row["annual"] or row["debt_link_id"] or row["requires_two_withdrawals"] or payment.fee_cents:
        return None
    query = (select(ImportMovement, ImportRow, SavedImportSheetPost)
             .join(SavedImportSheetPost, SavedImportSheetPost.movement_id == ImportMovement.id)
             .join(ImportRow, ImportRow.id == SavedImportSheetPost.row_id)
             .where(ImportMovement.kind == "transaction", ImportMovement.account_id == payment.account_id,
                    ImportMovement.amount_cents < 0, ImportMovement.id.not_in(used_withdrawals()),
                    ImportMovement.movement_date >= row["due_date"].replace(day=1),
                    ImportMovement.movement_date <= today, ImportRow.bank_posted.is_(True),
                    ImportRow.movement_id == ImportMovement.id, ImportRow.state.in_(("included", "applied")),
                    SavedImportSheetPost.outcome.in_(("added", "existing"))))
    matches = [(m, r, p) for m, r, p in db.execute(query)
               if m.movement_date.replace(day=1) == row["due_date"].replace(day=1)
               and (p.category or "").strip().casefold() == row["name"].strip().casefold()]
    if len(matches) != 1:
        return None
    movement, bank_row, receipt = matches[0]
    if movement.movement_date < payment.sent_date or -movement.amount_cents == payment.amount_cents:
        return None
    return dict(movement=movement, description=evidence(bank_row)["description"], category=receipt.category,
                included=db.scalar(select(StatementBalance.id).where(StatementBalance.batch_id == bank_row.batch_id)) is not None)


def autopay_suggestions(db, plan):
    for account_id, rows in plan["groups"].items():
        for row in rows:
            payment = expected_autopay(row, account_id, plan["today"])
            if payment:
                row["adjusted"] = adjusted_withdrawal(db, row, payment, plan["today"])
    return {
        row["key"]: payment_matches(db, payment)
        for account_id, rows in plan["groups"].items()
        for row in rows
        if (payment := expected_autopay(row, account_id, plan["today"])) is not None
    }


def clear_autopay(db, *, cycle, default_id, version, destination, bill_key, movement_id, confirmed, adjusted_amount=None, remember=False):
    if not confirmed or cycle != "current":
        raise ValueError("Confirm the bank withdrawal for an autopay bill in the current cycle.")
    plan = locked_plan(db, cycle, default_id, version)
    row = next((row for row in plan["groups"].get(destination, []) if row["key"] == bill_key), None)
    payment = expected_autopay(row, destination, plan["today"]) if row else None
    if payment is None:
        raise ValueError("Choose an autopay bill awaiting bank confirmation.")
    apply_adjustment(db, plan, row, payment, movement_id, adjusted_amount, remember)
    confirm_payment_withdrawal(db, plan, payment, movement_id)
    db.add(payment)


def apply_adjustment(db, plan, row, payment, movement_id, adjusted_amount, remember):
    if adjusted_amount is not None:
        match = adjusted_withdrawal(db, row, payment, plan["today"])
        if (not match or str(match["movement"].id) != movement_id or
                str(-match["movement"].amount_cents) != adjusted_amount):
            raise ValueError("Review the updated withdrawal amount before confirming.")
        payment.amount_cents = -match["movement"].amount_cents
        if remember:
            from category_rules import normalized_description, persist_review_choices
            prefix = normalized_description(match["description"])
            if not prefix or len(prefix) > 200:
                raise ValueError("Choose a valid description before remembering a category.")
            persist_review_choices(db, {prefix: match["category"]}, {})


def clear_sent_payment(db, *, cycle, default_id, version, payment_id, movement_id,
                       adjusted_amount=None, confirmed=False, remember=False):
    plan = locked_plan(db, cycle, default_id, version)
    payment = next((payment for payment in plan["pending"] if str(payment.id) == payment_id), None)
    if payment is None:
        raise ValueError("Choose a payment awaiting clearance.")
    if adjusted_amount is not None:
        row = next((r for rows in plan["groups"].values() for r in rows if r["sent"] is payment), None)
        if not confirmed or not row:
            raise ValueError("Confirm that the different amount fully paid this bill.")
        apply_adjustment(db, plan, row, payment, movement_id, adjusted_amount, remember)
    confirm_payment_withdrawal(db, plan, payment, movement_id)


def confirm_payment_withdrawal(db, plan, payment, movement_id, *, reserved_account=None):
    match = db.execute(withdrawal_query(payment).where(ImportMovement.id == movement_id)).first()
    if match is None:
        raise ValueError("Choose an unused confirmed posted withdrawal with the same account and amount.")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    payment.cleared_movement_id = match[0].id
    payment.cleared_at = now
    keys = payment_keys(payment)
    # A retained surplus on an explicitly planned debt stays set aside after clearance.
    to_release = None
    funding_key = payment.bill_key.removeprefix("autopay:")
    step = next((r for group in plan["groups"].values() for r in group
                 if r["key"] == funding_key and r.get("manual_extra")), None)
    if step or payment.manual_extra_cents:
        to_release = payment.amount_cents
        if step and not step.get("regular_payment") and not payment.manual_extra_cents:
            if payment.amount_cents != step["automatic_amount"]:
                raise ValueError("Confirm the regular autopay amount first.")
            payment.manual_extra_cents = step["manual_extra"]
            payment.bill_key = payment.active_key = "autopay:" + funding_key
    elif payment.bill_key.startswith("monthly:"):
        _, schedule_id, month = payment.bill_key.split(":")
        link_id = db.scalar(select(DebtBillLink.id).where(DebtBillLink.bill_schedule_id == schedule_id))
        hybrid = db.get(HybridPlan, 1)
        minimums = json.loads(hybrid.settings).get("minimums", {}) if hybrid else {}
        if link_id and (db.get(DebtCyclePlan, (link_id, date.fromisoformat(month))) or
                        db.get(DebtBillLink, link_id).debt_id in minimums.get(month[:7], {})):
            to_release = payment.amount_cents
    for allocation in plan["active"]:
        if allocation.account_id == (reserved_account or payment.account_id) and allocation.bill_key in keys:
            if to_release is None:
                allocation.released_at = now
            elif to_release >= allocation.amount_cents:
                allocation.released_at = now
                to_release -= allocation.amount_cents
            elif to_release:
                allocation.released_at = now - timedelta(microseconds=1)
                kept = min(allocation.kept_cents, to_release)
                db.add(allocation_part(allocation, to_release, kept, now))
                db.add(allocation_part(allocation, allocation.amount_cents - to_release,
                                       allocation.kept_cents - kept))
                to_release = 0


def undo_clearance(db, *, cycle, default_id, version, payment_id):
    plan = locked_plan(db, cycle, default_id, version)
    payment = next((payment for payment in plan["needs_sheets"] if str(payment.id) == payment_id), None)
    if payment is None:
        raise ValueError("Choose a cleared payment that has not been posted to Sheets.")
    if payment.manual_extra_cents and db.scalar(select(SentBillPayment.id).where(
            SentBillPayment.active_key == payment.bill_key.removeprefix("autopay:"))):
        raise ValueError("Correct the manual extra before undoing the regular autopay.")
    if payment.sheet_check_pending:
        raise ValueError("Check the result of the previous Sheets posting attempt before undoing clearance.")
    allocations = list(db.scalars(select(BillSetAside).where(
        BillSetAside.bill_key.in_(payment_keys(payment)),
        BillSetAside.account_id == payment.account_id,
        BillSetAside.released_at == payment.cleared_at,
    )))
    if not allocations:
        raise ValueError("The original set-asides could not be found. The clearance is still in place.")
    db.add(BillClearanceUndo(payment_id=payment.id, movement_id=payment.cleared_movement_id,
                             cleared_at=payment.cleared_at, undone_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    for allocation in allocations:
        allocation.released_at = None
    payment.cleared_movement_id = None
    payment.cleared_at = None
    payment.sheets_workbook_id = None


def csv_bill_choices(db, plan, movement):
    """Require an explicit override when the payment account differs."""
    if (not movement or movement.kind != "transaction" or movement.amount_cents >= 0
            or movement.movement_date > plan["today"]
            or db.get(SavedImportSheetPost, movement.id)
            or db.scalar(select(ImportMovement.id).where(ImportMovement.id == movement.id,
                                                         ImportMovement.id.in_(used_withdrawals())))):
        return []
    choices = []
    for account_id, row in ((a,r) for a,rows in plan["groups"].items() for r in rows):
        different = account_id != movement.account_id
        sent = row["sent"]
        if (row["conflict"] or row["requires_two_withdrawals"] or row["annual"]
                or (sent and (sent.cleared_at or sent.sent_date > movement.movement_date))
                or (not sent and row["due_date"].replace(day=1) != movement.movement_date.replace(day=1))):
            continue
        if row.get("manual_extra") and movement.movement_date < (row.get("manual_after") or row["due_date"]):
            continue
        expected = sent.amount_cents if sent else expected_amount(row)
        fee = sent.fee_cents if sent else row["fee_cents"]
        if (row["debt_link_id"] or fee) and expected != -movement.amount_cents:
            continue
        if different and (expected != -movement.amount_cents or
                          row["due_date"].replace(day=1) != movement.movement_date.replace(day=1)):
            continue
        choices.append(dict(row=row, expected=expected, different=different, planned=account_id,
                            recurring=row["key"].startswith(("monthly:", "subscription:")),
                            account=plan["accounts"][account_id].name, difference=-movement.amount_cents-expected,
                            estimate=bool(row["bill_schedule_id"] and not row["debt_link_id"]
                                          and not fee and not row["statement_confirmed"])))
    return choices


def apply_csv_bill(db, entry, form):
    from category_rules import normalized_description, persist_review_choices
    from cleared_payment_sheet import payment_schedule
    bank = entry["row"]
    suffix = str(bank.id)
    if not entry["can_apply_bill"] or form.get("settled_"+suffix) != "yes":
        raise ValueError("Confirm that the withdrawal covers the selected payment.")
    plan = locked_plan(db, "current", "", form.get("lab_version"))
    movement = db.get(ImportMovement, bank.movement_id)
    choice = next((c for c in csv_bill_choices(db, plan, movement)
                   if c["row"]["key"] == form.get("bill_"+suffix)), None)
    if not choice:
        raise ValueError("Select an available bill on the withdrawal account.")
    row = choice["row"]
    amount = -movement.amount_cents
    payment = row["sent"] or SentBillPayment(
        bill_key=row["key"], active_key=row["key"], occurrence_id=row["occurrence_id"],
        bill_name=row["name"], account_id=movement.account_id, fee_cents=row["fee_cents"],
        sent_date=movement.movement_date)
    payment.amount_cents = amount
    if form.get("estimate_"+suffix) == "yes":
        if not choice["estimate"]:
            raise ValueError("This bill cannot use the withdrawal for future estimates.")
        confirm_month_amount(db, db.get(BillSchedule, row["bill_schedule_id"]),
                             row["bill_month"], amount, confirmed=True, today=plan["today"])
    schedule = payment_schedule(db, payment)
    category = (schedule.sheets_category if schedule else None) or payment.bill_name
    if form.get("learn_bill_"+suffix) == "yes":
        prefix = normalized_description(evidence(bank)["description"])
        if not prefix or len(prefix) > 200:
            raise ValueError("Use Category options to choose a shorter description.")
        persist_review_choices(db, {prefix: category}, {})
    if choice["different"]:
        if form.get("other_account_"+suffix) != "yes":
            raise ValueError("Confirm the different payment account.")
        payment.account_id = movement.account_id
        if form.get("change_default_"+suffix) == "yes":
            change_future_account(db, plan, row, movement.account_id)
    confirm_payment_withdrawal(db, plan, payment, movement.id, reserved_account=choice["planned"])
    db.add(payment)
    return payment.bill_name


def change_future_account(db, plan, row, account_id):
    kind, schedule_id, *_ = row["key"].split(":")
    if kind not in ("monthly", "subscription"):
        raise ValueError("Only a recurring bill can change its default account.")
    monthly = kind == "monthly"
    schedule = db.get(BillSchedule if monthly else SubscriptionSchedule, schedule_id)
    if not schedule or schedule.payment_account_id != row["account_id"]:
        raise ValueError("Review the updated recurring payment account.")
    link = BillOccurrence.bill_schedule_id if monthly else BillOccurrence.subscription_schedule_id
    protected = {item.bill_key for item in plan["active"]}
    protected.update(db.scalars(select(SentBillPayment.bill_key).where(SentBillPayment.voided_at.is_(None))))
    for charge in db.scalars(select(BillOccurrence).where(link == schedule_id,
            BillOccurrence.due_date > max(plan["today"], row["due_date"]))):
        key = f"{kind}:{schedule_id}:{charge.bill_month if monthly else charge.due_date}"
        if key not in protected and f"bill:{charge.id}" not in protected and charge.payment_account_id == schedule.payment_account_id:
            charge.payment_account_id = account_id
    schedule.payment_account_id = account_id


def other_account_matches(db, plan):
    from cleared_payment_sheet import payment_schedule
    receipts = db.execute(select(ImportMovement, SavedImportSheetPost)
        .join(SavedImportSheetPost, SavedImportSheetPost.movement_id == ImportMovement.id)
        .join(ImportRow, ImportRow.id == SavedImportSheetPost.row_id)
        .where(ImportMovement.kind == "transaction", ImportMovement.amount_cents < 0,
               ImportRow.movement_id == ImportMovement.id, ImportRow.bank_posted.is_(True),
               ImportRow.state.in_(("included","applied")), ImportMovement.movement_date <= plan["today"],
               SavedImportSheetPost.outcome.in_(("added","existing")),
               ImportMovement.id.not_in(used_withdrawals()))).all()
    matches = {}
    for account_id, rows in plan["groups"].items():
        for row in rows:
            sent = row["sent"]
            if (row["conflict"] or row["annual"] or row["requires_two_withdrawals"]
                    or (sent and sent.cleared_at)):
                continue
            payment = sent or SentBillPayment(bill_key=row["key"], occurrence_id=row["occurrence_id"])
            schedule = payment_schedule(db, payment)
            category = (schedule.sheets_category if schedule else None) or row["name"]
            amount = sent.amount_cents if sent else expected_amount(row)
            for movement, receipt in receipts:
                if (movement.account_id != account_id and movement.account_id in plan["accounts"]
                        and -movement.amount_cents == amount
                        and (not row.get("manual_extra") or movement.movement_date >= (row.get("manual_after") or row["due_date"]))
                        and movement.movement_date.replace(day=1) == row["due_date"].replace(day=1)
                        and (not sent or movement.movement_date >= sent.sent_date)
                        and receipt.category.strip().casefold() == category.strip().casefold()):
                    matches.setdefault(row["key"], []).append(dict(row=row, movement=movement, receipt=receipt,
                        actual=plan["accounts"][movement.account_id], expected=plan["accounts"][account_id],
                        recurring=schedule is not None))
    return matches


def clear_other_account(db, *, cycle, default_id, version, bill_key, movement_id, confirmed, change_default):
    if not confirmed:
        raise ValueError("Confirm the account that actually paid this bill.")
    plan = locked_plan(db, cycle, default_id, version)
    match = next((m for m in other_account_matches(db, plan).get(bill_key, [])
                  if m["movement"].id == movement_id), None)
    if not match:
        raise ValueError("This payment is no longer available. Review the current bill.")
    row, movement, receipt = match["row"], match["movement"], match["receipt"]
    payment = row["sent"] or SentBillPayment(bill_key=bill_key, active_key=bill_key,
        occurrence_id=row["occurrence_id"], bill_name=row["name"], amount_cents=-movement.amount_cents,
        fee_cents=row["fee_cents"], sent_date=movement.movement_date)
    if change_default:
        change_future_account(db, plan, row, movement.account_id)
    payment.account_id = movement.account_id
    payment.sheets_workbook_id = receipt.workbook_id
    confirm_payment_withdrawal(db, plan, payment, movement_id, reserved_account=match["expected"].id)
    db.add(payment)
    db.flush()
    year = 2027 if receipt.worksheet == "DEC 26" else movement.movement_date.year
    db.add(BillPaymentSheetReceipt(payment_id=payment.id, workbook=f"{year} budget workbook",
                                   worksheet=receipt.worksheet, category=receipt.category))

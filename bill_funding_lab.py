"""Build a pay-cycle view and atomically record confirmed funding."""
from collections import defaultdict
from datetime import date, datetime, timezone
from hashlib import sha256
import secrets

from sqlalchemy import select, update

from account_models import PaymentAccount
from account_repository import latest_balances
from bill_funding_models import BillSetAside
from funding_checklist import checklist
from income_models import OfficialPayDate
from income_repository import net_amount_text
from transfer_repository import record_transfer


def funding_plan(db, cycle, default_id, today=None):
    today = today or date.today()
    pay_date = OfficialPayDate.official_pay_date
    upcoming = list(db.scalars(select(pay_date).where(pay_date > today).distinct().order_by(pay_date).limit(2)))
    if cycle == "next":
        payday, cutoff = (upcoming + [None, None])[:2]
    else:
        payday = db.scalar(select(pay_date).where(pay_date <= today).order_by(pay_date.desc()).limit(1))
        cutoff = upcoming[0] if upcoming else None
    preview = checklist(db, today, window=(payday, cutoff if payday else None))
    accounts = {account.id: account for account in preview["accounts"]}
    balances = latest_balances(db)
    active = list(db.scalars(select(BillSetAside).where(BillSetAside.released_at.is_(None)).order_by(BillSetAside.id)))
    by_bill, reserved = defaultdict(list), defaultdict(int)
    for item in active:
        by_bill[item.bill_key].append(item)
        reserved[item.account_id] += item.amount_cents

    groups, unassigned = {}, []
    for row in preview["rows"]:
        earlier = row["deadline"] <= payday
        if earlier and cycle == "next":
            continue
        saved = list(by_bill[row["key"]])
        if row["occurrence_id"] and not row["key"].startswith("bill:"):
            saved.extend(by_bill[f"bill:{row['occurrence_id']}"])
        target = row["account_id"] or (saved[0].account_id if saved else default_id)
        row["earlier"] = earlier
        row["needs_review"] = earlier or row["past_due"]
        row["assigned"] = sum(item.amount_cents for item in saved if item.account_id == target)
        row["conflict"] = any(item.account_id != target for item in saved)
        if row["confirmed_amount"] is not None:
            row["amount_cents"] = row["confirmed_amount"]
        row["remaining"] = max(0, row["amount_cents"] - row["assigned"])
        if target in accounts:
            groups.setdefault(target, []).append(row)
        else:
            unassigned.append(row)

    fingerprint = (
        preview["version"], today, cycle, default_id,
        [(account.id, account.funding_policy, account.purpose) for account in accounts.values()],
        [(key, balance.id) for key, balance in sorted(balances.items())],
        [item.id for item in active],
    )
    return dict(payday=payday, cutoff=preview["cutoff"], today=today, accounts=accounts,
                balances=balances, active=active, reserved=reserved, groups=groups,
                unassigned=unassigned, version=sha256(repr(fingerprint).encode()).hexdigest())


def confirm_funding(db, *, cycle, default_id, version, destination, selected, kept, transfer_amount,
                    source, transfer_date, confirmed, override, today=None):
    if not confirmed:
        raise ValueError("Confirm the reviewed balances and funding before saving.")
    plan = locked_plan(db, cycle, default_id, version, today)
    keys = set(selected)
    rows = [row for row in plan["groups"].get(destination, [])
            if row["key"] in keys and row["remaining"] and not row["conflict"]]
    if not keys or keys != {row["key"] for row in rows}:
        raise ValueError("Select bills with a remaining amount in this destination.")
    required = sum(row["remaining"] for row in rows)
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
        amount = row["remaining"]
        existing = min(kept, amount)
        kept -= existing
        db.add(BillSetAside(bill_key=row["key"], bill_name=row["name"], account_id=destination,
                           amount_cents=amount, kept_cents=existing,
                           transfer_id=transfer.id if existing < amount else None))


def locked_plan(db, cycle, default_id, version, today=None):
    # Serialize with local balance and transfer writers before comparing the review.
    db.execute(update(PaymentAccount).values(name=PaymentAccount.name))
    plan = funding_plan(db, cycle, default_id, today)
    if version != plan["version"]:
        raise ValueError("This plan was out of date. The latest bills, balances, and set-asides are shown below. Review them before trying again.")
    return plan


def release_funding(db, *, cycle, default_id, version, allocation_id):
    plan = locked_plan(db, cycle, default_id, version)
    item = next((item for item in plan["active"] if str(item.id) == allocation_id), None)
    if item is None:
        raise ValueError("Choose an active set-aside to release.")
    item.released_at = datetime.now(timezone.utc).replace(tzinfo=None)

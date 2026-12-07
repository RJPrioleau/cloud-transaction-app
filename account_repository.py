from datetime import date, datetime
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from account_models import PaymentAccount, AccountBalance, AccountFundingChange
from bill_funding_models import BillSetAside


def account_name(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
        raise ValueError("Account name must contain 1–200 characters.")
    return value.strip()


def account_details(kind, purpose):
    if kind not in ("account", "vault"):
        raise ValueError("Choose Account or Vault.")
    if purpose is not None and not isinstance(purpose, str):
        raise ValueError("Enter a purpose with at most 200 characters.")
    purpose = (purpose or "").strip() or None
    if purpose and len(purpose) > 200:
        raise ValueError("Enter a purpose with at most 200 characters.")
    if kind == "vault" and not purpose:
        raise ValueError("Enter this vault's intended purpose.")
    return purpose


def create_account(db, name, kind="account", purpose=None):
    purpose = account_details(kind, purpose)
    record = PaymentAccount(name=account_name(name), kind=kind, purpose=purpose,
                            funding_policy="protected" if kind == "vault" else "unreviewed")
    db.add(record)
    db.flush()
    return record


def rename_account(db, record, name):
    record.name = account_name(name)
    db.flush()


def delete_account(db, account, *, confirmed=False):
    if not confirmed:
        raise ValueError("Confirm that you want to delete this account and its balance history.")
    try:
        # Restrictive foreign keys block deletion if another workflow uses this account.
        db.execute(delete(AccountBalance).where(AccountBalance.account_id == account.id))
        db.execute(delete(AccountFundingChange).where(AccountFundingChange.account_id == account.id))
        db.delete(account)
        db.flush()
    except IntegrityError as linked:
        raise ValueError("This account is linked to other records and cannot be deleted.") from linked


def list_accounts(db):
    return list(db.scalars(select(PaymentAccount).order_by(PaymentAccount.name, PaymentAccount.id)))


def update_account(db, record, name, kind, purpose=None):
    purpose = account_details(kind, purpose)
    if record.funding_policy == "protected" and not purpose:
        raise ValueError("Protected money needs a purpose. Change its funding policy before clearing the purpose.")
    record.name, record.kind, record.purpose = account_name(name), kind, purpose
    if kind == "vault" and record.funding_policy != "protected":
        change_funding_policy(db, record, "protected", confirmed=True)
    db.flush()


def record_balance(db, account, amount_cents, balance_date, note=None, today=None):
    if type(amount_cents) is not int or not 0 <= amount_cents <= 9223372036854775807:
        raise ValueError("Enter a nonnegative balance in whole cents.")
    if not isinstance(balance_date, date) or isinstance(balance_date, datetime):
        raise ValueError("Enter a valid balance date.")
    if balance_date > (today or date.today()):
        raise ValueError("A recorded balance cannot have a future date.")
    if note is not None and (not isinstance(note, str) or len(note.strip()) > 200):
        raise ValueError("Balance note must contain at most 200 characters.")
    record = AccountBalance(account_id=account.id, amount_cents=amount_cents,
                            balance_date=balance_date, note=(note or "").strip() or None)
    db.add(record)
    db.flush()
    return record


def balance_history(db, account_id):
    return list(db.scalars(select(AccountBalance).where(AccountBalance.account_id == account_id)
                           .order_by(AccountBalance.balance_date.desc(), AccountBalance.id.desc())))


def latest_balances(db, before=None):
    """Newest as-of date wins; the latest entry wins corrections on that date."""
    result = {}
    query = select(AccountBalance)
    if before is not None:
        query = query.where(AccountBalance.balance_date < before)
    for record in db.scalars(query.order_by(AccountBalance.balance_date.desc(), AccountBalance.id.desc())):
        result.setdefault(record.account_id, record)
    return result


def change_funding_policy(db, account, policy, confirmed=False):
    if policy not in ("unreviewed", "available", "protected"):
        raise ValueError("Choose a valid funding policy.")
    if not confirmed:
        raise ValueError("Confirm the change to how this money may be used.")
    if account.kind == "vault" and policy != "protected":
        raise ValueError("Vault money stays protected for its purpose. Transfers with explicit overrides come in a later slice.")
    if policy == "protected" and not account.purpose:
        raise ValueError("Save an intended purpose before protecting this account.")
    if policy != account.funding_policy:
        db.add(AccountFundingChange(account_id=account.id, before_policy=account.funding_policy,
                                     after_policy=policy, purpose=account.purpose))
        account.funding_policy = policy
    db.flush()


def set_aside_totals(db):
    return dict(db.execute(select(BillSetAside.account_id, func.sum(BillSetAside.amount_cents))
                           .where(BillSetAside.released_at.is_(None))
                           .group_by(BillSetAside.account_id)).all())


def active_bill_commitments(db, account_id=None):
    query = (select(BillSetAside, PaymentAccount.name)
             .join(PaymentAccount, PaymentAccount.id == BillSetAside.account_id)
             .where(BillSetAside.released_at.is_(None)).order_by(BillSetAside.id.desc()))
    if account_id is not None:
        query = query.where(BillSetAside.account_id == account_id)
    grouped = {}
    for allocation, account_name in db.execute(query):
        key = allocation.account_id, allocation.bill_key
        row = grouped.setdefault(key, dict(account=account_name, bill=allocation.bill_name, cents=0))
        row["cents"] += allocation.amount_cents
    return sorted(grouped.values(), key=lambda row: (row["account"].casefold(), row["bill"].casefold()))


def funding_overview(accounts, balances, set_asides=None):
    """Partition each latest known snapshot once; unknown is never zero."""
    set_asides = set_asides or {}
    result = dict(recorded=0, available=0, protected=0, unreviewed=0, unknown=0, dates=set(),
                  set_aside=sum(set_asides.values()), available_uncommitted=0, uncommitted={})
    for account in accounts:
        balance = balances.get(account.id)
        if balance is None:
            result["unknown"] += 1
            continue
        result["recorded"] += balance.amount_cents
        result[account.funding_policy] += balance.amount_cents
        result["dates"].add(balance.balance_date)
        remaining = max(0, balance.amount_cents - set_asides.get(account.id, 0))
        result["uncommitted"][account.id] = remaining
        if account.funding_policy == "available":
            result["available_uncommitted"] += remaining
    return result

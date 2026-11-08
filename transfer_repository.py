"""Record completed moves atomically using absolute snapshots as the balance truth."""
from datetime import date, datetime

from sqlalchemy import select, update

from account_models import PaymentAccount, AccountTransfer
from account_repository import latest_balances, record_balance


def record_transfer(db, source_id, destination_id, amount_cents, transfer_date, request_key,
                    source_balance_id, destination_balance_id, confirmed=False,
                    override_protection=False, note=None, today=None):
    if not confirmed:
        raise ValueError("Confirm that this move is completed and not already included in the displayed balances.")
    if not isinstance(request_key, str) or len(request_key) != 64:
        raise ValueError("Reopen Transfers to start a new entry.")
    if db.scalar(select(AccountTransfer.id).where(AccountTransfer.request_key == request_key)):
        raise ValueError("This transfer submission was already recorded.")
    if source_id == destination_id:
        raise ValueError("Choose two different accounts or vaults.")
    # Acquire SQLite's writer lock before reading either starting snapshot.
    # Values stay unchanged; another local writer must finish before validation.
    db.execute(update(PaymentAccount).where(PaymentAccount.id.in_([source_id, destination_id]))
               .values(name=PaymentAccount.name))
    source = db.get(PaymentAccount, source_id)
    destination = db.get(PaymentAccount, destination_id)
    if source is None or destination is None:
        raise ValueError("Choose existing From and To accounts.")
    if type(amount_cents) is not int or not 0 < amount_cents <= 9223372036854775807:
        raise ValueError("Enter a positive transfer amount in whole cents.")
    if not isinstance(transfer_date, date) or isinstance(transfer_date, datetime):
        raise ValueError("Enter a valid transfer date.")
    today = today or date.today()
    if transfer_date > today:
        raise ValueError("Record only completed transfers, dated today or earlier.")
    if note is not None and (not isinstance(note, str) or len(note.strip()) > 200):
        raise ValueError("Transfer note must contain at most 200 characters.")
    balances = latest_balances(db)
    before_source, before_destination = balances.get(source_id), balances.get(destination_id)
    if before_source is None or before_destination is None:
        raise ValueError("Record a starting balance for both accounts first; zero is allowed, unknown is not.")
    if (before_source.id != source_balance_id or before_destination.id != destination_balance_id):
        raise ValueError("Starting balances changed. Review the displayed balances and confirm again.")
    if transfer_date < max(before_source.balance_date, before_destination.balance_date):
        raise ValueError("The transfer date must be on or after both starting balance dates. Earlier moves may already be included.")
    if source.funding_policy == "unreviewed":
        raise ValueError("Review the source account's funding policy in Details first.")
    protected = source.funding_policy == "protected"
    if protected and not override_protection:
        raise ValueError("Explicitly confirm use of protected source funds for this transfer.")
    if amount_cents > before_source.amount_cents:
        raise ValueError("The source account does not have enough recorded money for this move.")
    destination_amount = before_destination.amount_cents + amount_cents
    if destination_amount > 9223372036854775807:
        raise ValueError("The destination balance would exceed the supported amount.")
    after_source = record_balance(db, source, before_source.amount_cents - amount_cents,
                                  transfer_date, "Confirmed transfer out", today=today)
    after_destination = record_balance(db, destination, destination_amount,
                                       transfer_date, "Confirmed transfer in", today=today)
    result = AccountTransfer(request_key=request_key, source_id=source_id, destination_id=destination_id,
                             amount_cents=amount_cents, transfer_date=transfer_date,
                             source_before_id=before_source.id, destination_before_id=before_destination.id,
                             source_after_id=after_source.id, destination_after_id=after_destination.id,
                             protection_overridden=protected, source_purpose=source.purpose,
                             note=(note or "").strip() or None)
    db.add(result)
    db.flush()
    return result

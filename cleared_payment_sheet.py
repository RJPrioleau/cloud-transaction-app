"""Build a Sheets transaction from an already reconciled bank withdrawal."""
import re

from sqlalchemy import select

from account_models import PaymentAccount
from bill_funding_models import SentBillPayment
from bill_models import BillOccurrence, BillSchedule, SubscriptionSchedule
from import_models import ImportBatch, ImportMovement, ImportRow
from import_repository import evidence
from movement_review import account_candidates
from transaction_processor import CATEGORY_RULES, MONTH_CHOICES, detect_account_from_filename, detect_budget_name


def payment_schedule(db, payment):
    kind, _, remainder = payment.bill_key.removeprefix("autopay:").partition(":")
    schedule_id = remainder.split(":", 1)[0]
    if kind in ("monthly", "yearly"):
        return db.get(BillSchedule, schedule_id)
    if kind == "subscription":
        return db.get(SubscriptionSchedule, schedule_id)
    occurrence = db.get(BillOccurrence, payment.occurrence_id) if payment.occurrence_id else None
    if occurrence and occurrence.bill_schedule_id:
        return db.get(BillSchedule, occurrence.bill_schedule_id)
    if occurrence and occurrence.subscription_schedule_id:
        return db.get(SubscriptionSchedule, occurrence.subscription_schedule_id)
    return None


def suggest_sheet_category(bill_name, description, amount):
    legacy = detect_budget_name(description, amount)
    if legacy != "MISC":
        return legacy
    # Use a known category label matching this bill's name only when it also
    # appears as a whole keyword in the bank description.
    name = bill_name.casefold()
    known = next((label for _, label in CATEGORY_RULES if label.casefold() == name), None)
    if known and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", description.casefold()):
        return known
    return ""


def cleared_sheet_entry(db, payment_id):
    match = db.execute(
        select(SentBillPayment, ImportMovement, ImportRow, ImportBatch, PaymentAccount)
        .join(ImportMovement, ImportMovement.id == SentBillPayment.cleared_movement_id)
        .join(ImportRow, ImportRow.movement_id == ImportMovement.id)
        .join(ImportBatch, ImportBatch.id == ImportRow.batch_id)
        .join(PaymentAccount, PaymentAccount.id == ImportMovement.account_id)
        .where(SentBillPayment.id == payment_id, ImportRow.state.in_(("applied", "included")),
               ImportRow.bank_posted.is_(True))
    ).first()
    if match is None:
        return None
    payment, movement, row, batch, account = match
    account_label = detect_account_from_filename(batch.filename)
    if account_label and not account_candidates(account_label, [account]):
        raise ValueError("The export filename and saved payment account imply different Sheets labels. Review the withdrawal before posting.")
    item = evidence(row)
    if item.get("invalid_posted_date"):
        raise ValueError("The posted date in the export is invalid. Review the withdrawal before posting.")
    posted_date = item.get("posted_date") or movement.movement_date
    description = item["description"]
    amount = abs(movement.amount_cents) / 100
    schedule = payment_schedule(db, payment)
    suggestion = (schedule.sheets_category if schedule else None) or suggest_sheet_category(
        payment.bill_name, description, amount
    )
    transaction = dict(date=posted_date, amount=amount, account=account_label or account.name,
                       description=description, budget_name=suggestion)
    clearance = f"{movement.id}:{payment.cleared_at.isoformat()}"
    return dict(payment=payment, transaction=transaction, clearance=clearance, schedule=schedule,
                worksheet=MONTH_CHOICES[posted_date.month - 1])

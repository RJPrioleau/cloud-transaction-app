"""Build a Sheets transaction from an already reconciled bank withdrawal."""
from sqlalchemy import select

from account_models import PaymentAccount
from bill_funding_models import SentBillPayment
from import_models import ImportBatch, ImportMovement, ImportRow
from import_repository import evidence
from movement_review import account_candidates
from transaction_processor import MONTH_CHOICES, detect_account_from_filename, detect_budget_name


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
    description = evidence(row)["description"]
    amount = abs(movement.amount_cents) / 100
    suggestion = detect_budget_name(description, amount)
    transaction = dict(date=movement.movement_date, amount=amount, account=account_label or account.name,
                       description=description, budget_name="" if suggestion == "MISC" else suggestion)
    clearance = f"{movement.id}:{payment.cleared_at.isoformat()}"
    return dict(payment=payment, transaction=transaction, clearance=clearance,
                worksheet=MONTH_CHOICES[movement.movement_date.month - 1])

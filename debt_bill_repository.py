"""Explicit links; regular payment baselines never follow lender minimum changes."""
from sqlalchemy import select, update

from bill_models import BillSchedule
from debt_models import DebtAccount, DebtBillLink, DebtBillChange
from monthly_bill_repository import refresh_estimates


def save_debt_bill_link(db, debt_id, schedule_id, baseline_cents, *, expected_revision,
                       request_key, note, confirmed=False, today=None):
    if not confirmed:
        raise ValueError('Confirm the bill identity and regular monthly payment baseline.')
    if type(baseline_cents) is not int or not 0 <= baseline_cents <= 9223372036854775807:
        raise ValueError('Enter a known nonnegative regular payment in whole cents.')
    if not isinstance(note, str) or not note.strip() or len(note.strip()) > 500:
        raise ValueError('Provide a reason/source of 1–500 characters for this decision.')
    if not isinstance(request_key, str) or not 1 <= len(request_key) <= 64:
        raise ValueError('Refresh this form before confirming.')
    db.execute(update(DebtAccount).values(name=DebtAccount.name))
    db.expire_all()
    debt, schedule = db.get(DebtAccount, debt_id), db.get(BillSchedule, schedule_id)
    if debt is None or schedule is None or schedule.frequency != 'monthly':
        raise ValueError('Choose an existing debt and recurring monthly Bill.')
    if debt.biweekly_payment_cents is not None:
        raise ValueError('This debt already uses an every-two-weeks payment schedule.')
    if db.scalar(select(DebtBillChange.id).where(DebtBillChange.request_key == request_key)):
        raise ValueError('This decision was already saved. Refresh the page.')
    link = db.scalar(select(DebtBillLink).where(DebtBillLink.debt_id == debt_id))
    if expected_revision != (link.revision if link else 0):
        raise ValueError('The link or baseline changed. Review the refreshed form.')
    if link and link.bill_schedule_id != schedule_id:
        raise ValueError('This debt already has a linked bill. Relinking is not part of this workflow.')
    other = db.scalar(select(DebtBillLink).where(DebtBillLink.bill_schedule_id == schedule_id))
    if other and (not link or other.id != link.id):
        raise ValueError('That recurring bill is already linked to another debt.')
    before = link.baseline_cents if link else None
    if link is None:
        link = DebtBillLink(debt_id=debt_id, bill_schedule_id=schedule_id, baseline_cents=baseline_cents)
        db.add(link)
        db.flush()
    else:
        link.baseline_cents = baseline_cents
        link.revision += 1
    db.add(DebtBillChange(link_id=link.id, request_key=request_key, before_cents=before,
                          after_cents=baseline_cents, note=note.strip()))
    db.flush()
    refresh_estimates(db, schedule, today=today)
    return link

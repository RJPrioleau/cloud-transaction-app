"""Explicit debt facts and append-only dated balance corrections; no projections."""
from datetime import date, datetime
from decimal import Decimal
import re
from uuid import uuid4

from sqlalchemy import or_, select, update

from bill_funding_models import SentBillPayment
from bill_models import BillOccurrence
from debt_models import DebtAccount, DebtBalance, DebtBillLink
from import_models import ImportMovement
from income_repository import parse_net_cents

DEBT_TYPES = {
    'credit_card': 'Credit card', 'vehicle_loan': 'Vehicle loan',
    'personal_loan': 'Personal loan', 'other_installment': 'Other installment debt',
    'other_revolving': 'Other revolving debt',
}
MAX_CENTS = 9223372036854775807


def optional_text(value, limit, label):
    value = (value or '').strip()
    if len(value) > limit:
        raise ValueError(f'{label} must contain at most {limit} characters.')
    return value or None


def parse_apr(value):
    value = value.strip()
    if not value:
        return None
    if len(value) > 20 or not re.fullmatch(r'\d+(?:\.\d{1,4})?', value):
        raise ValueError('APR must be a nonnegative percentage with at most four decimal places.')
    units = int(Decimal(value) * 10000)
    if units > MAX_CENTS:
        raise ValueError('APR is too large.')
    return units


def apr_text(value):
    return 'Unknown' if value is None else format(Decimal(value) / 10000, 'f') + '%'


def optional_date(value, label):
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f'Enter a valid {label} (YYYY-MM-DD).') from None


def loan_terms(values):
    term = values.get('remaining_term_months', '').strip()
    if term and (not re.fullmatch(r'\d{1,9}', term) or int(term) > 2147483647):
        raise ValueError('Remaining term must be a nonnegative whole number of months.')
    return dict(original_amount_cents=parse_net_cents(values.get('original_amount', '')),
                remaining_term_months=int(term) if term else None,
                interest_method=optional_text(values.get('interest_method'), 200, 'Interest method'))


def payment_terms(values):
    cadence = values.get('payment_frequency', 'monthly')
    amount = parse_net_cents(values.get('minimum_payment', ''))
    due = optional_date(values.get('next_due_date', ''), 'next payment due date')
    if cadence == 'monthly':
        return dict(minimum_payment_cents=amount, next_due_date=due,
                    biweekly_payment_cents=None, biweekly_last_due_date=None)
    if cadence != 'biweekly':
        raise ValueError('Choose a valid payment frequency.')
    if not amount or due is None:
        raise ValueError('Enter a positive payment amount and a due date for an every-two-weeks schedule.')
    last_due = optional_date(values.get('biweekly_last_due_date', ''), 'last installment due date')
    if last_due and (last_due < due or (last_due - due).days % 14):
        raise ValueError('The last installment must fall on the every-two-weeks schedule.')
    return dict(minimum_payment_cents=None, next_due_date=due,
                biweekly_payment_cents=amount, biweekly_last_due_date=last_due)


def inventory_fields(values):
    name = optional_text(values.get('name'), 200, 'Debt name')
    if not name:
        raise ValueError('Debt name is required.')
    kind = values.get('debt_type', '')
    status = values.get('status', 'active')
    if kind not in DEBT_TYPES or status not in ('active', 'paid_off'):
        raise ValueError('Choose a valid debt type and status.')
    purchases = values.get('new_purchases_expected', 'no')
    if purchases not in ('no', 'yes', 'unknown'):
        raise ValueError('Choose a valid new-purchase assumption.')
    return dict(name=name, debt_type=kind, status=status,
        apr_units=parse_apr(values.get('apr', '')),
        **payment_terms(values),
        promotional_apr_units=parse_apr(values.get('promotional_apr', '')),
        promotional_expiration=optional_date(values.get('promotional_expiration', ''), 'promotional expiration date'),
        prepayment_notes=optional_text(values.get('prepayment_notes'), 2000, 'Prepayment restrictions'),
        **loan_terms(values),
        new_purchases_expected=({'no': False, 'yes': True, 'unknown': None}[purchases] if kind == 'credit_card' else None))


def create_debt(db, values, request_key=None):
    debt = DebtAccount(**inventory_fields(values), request_key=request_key or str(uuid4()))
    db.add(debt)
    db.flush()
    return debt


def debt_history(db, debt_id):
    return list(db.scalars(select(DebtBalance).where(DebtBalance.debt_id == debt_id)
        .order_by(DebtBalance.balance_date.desc(), DebtBalance.id.desc())))


def cleared_debt_payments(db, debt_id):
    schedule_id = db.scalar(select(DebtBillLink.bill_schedule_id).where(DebtBillLink.debt_id == debt_id))
    if schedule_id is None:
        return []
    occurrence_ids = select(BillOccurrence.id).where(BillOccurrence.bill_schedule_id == schedule_id)
    return db.execute(
        select(SentBillPayment, ImportMovement.movement_date)
        .join(ImportMovement, ImportMovement.id == SentBillPayment.cleared_movement_id)
        .where(SentBillPayment.cleared_at.is_not(None), SentBillPayment.voided_at.is_(None),
               or_(SentBillPayment.bill_key.startswith(f'monthly:{schedule_id}:', autoescape=True),
                   SentBillPayment.occurrence_id.in_(occurrence_ids)))
        .order_by(ImportMovement.movement_date.desc(), SentBillPayment.cleared_at.desc(), SentBillPayment.id.desc())
    ).all()


def latest_debt_balances(db):
    result = {}
    for balance in db.scalars(select(DebtBalance).order_by(DebtBalance.balance_date.desc(), DebtBalance.id.desc())):
        result.setdefault(balance.debt_id, balance)
    return result


def paid_off_bill_schedules():
    return (select(DebtBillLink.bill_schedule_id)
            .join(DebtAccount, DebtAccount.id == DebtBillLink.debt_id)
            .where(DebtAccount.status == 'paid_off'))


def record_debt_balance(db, debt_id, amount_cents, balance_date, note, *, request_key=None,
                        expected_version=None, check_version=False, today=None, mark_paid_off=False):
    if type(amount_cents) is not int or not 0 <= amount_cents <= MAX_CENTS:
        raise ValueError('Enter a nonnegative outstanding balance in whole cents.')
    if not isinstance(balance_date, date) or isinstance(balance_date, datetime) or balance_date > (today or date.today()):
        raise ValueError('Balance date must be a valid date on or before today.')
    note = optional_text(note, 500, 'Balance source / correction reason')
    if not note:
        raise ValueError('Enter a balance source or correction reason for the audit history.')
    # Acquire the same local SQLite write protection used by transfer/import reviews.
    db.execute(update(DebtAccount).where(DebtAccount.id == debt_id).values(name=DebtAccount.name))
    db.expire_all()
    debt = db.get(DebtAccount, debt_id)
    if debt is None:
        raise ValueError('Debt account not found.')
    history = debt_history(db, debt_id)
    current = history[0] if history else None
    if check_version and expected_version != (current.id if current else None):
        raise ValueError('The debt balance changed. Review the refreshed history and confirm again.')
    if mark_paid_off:
        if amount_cents != 0:
            raise ValueError('Mark paid off requires a lender-confirmed zero balance.')
        if current and balance_date < current.balance_date:
            raise ValueError('Mark paid off using a balance dated on or after the latest recorded balance.')
        debt.status = 'paid_off'
    prior = next((row for row in history if row.balance_date == balance_date), None)
    balance = DebtBalance(debt_id=debt_id, amount_cents=amount_cents, balance_date=balance_date,
        note=note, supersedes_id=prior.id if prior else None, request_key=request_key or str(uuid4()))
    db.add(balance)
    db.flush()
    return balance

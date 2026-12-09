"""Monthly bill estimates use only explicitly confirmed calendar-month history."""
import calendar
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, update

from bill_models import BillOccurrence, BillSchedule
from bill_funding_models import SentBillPayment
from bill_repository import create_bill, validate_bill
from recurring_dates import scheduled_dates
from debt_models import DebtBillLink
from debt_repository import paid_off_bill_schedules


def month_start(day):
    return day.replace(day=1)


def rename_bill_schedule(session, schedule, name, previous_name, *, today=None):
    name = name.strip()
    if not name or len(name) > 200:
        raise ValueError("Enter a bill name of 1–200 characters.")
    result = session.execute(update(BillSchedule).where(
        BillSchedule.id == schedule.id, BillSchedule.name == previous_name
    ).values(name=name))
    if result.rowcount != 1:
        raise ValueError("The bill name changed. Review the current name before renaming it.")
    session.execute(update(BillOccurrence).where(
        BillOccurrence.bill_schedule_id == schedule.id,
        BillOccurrence.due_date >= (today or date.today()),
    ).values(name=name))


def edit_bill_schedule(session, schedule, due_day, account_id, previous_day, previous_account_id, *, today=None):
    today = today or date.today()
    if not 1 <= due_day <= 31:
        raise ValueError("Enter a due day from 1 to 31.")
    validate_bill(session, schedule.name, schedule.starting_estimate_cents, schedule.anchor_date,
                  schedule.funding_buffer_days, "bill", account_id)
    result = session.execute(update(BillSchedule).where(
        BillSchedule.id == schedule.id,
        BillSchedule.due_day == (None if previous_day == schedule.anchor_date.day else previous_day),
        BillSchedule.payment_account_id == previous_account_id,
    ).values(due_day=None if due_day == schedule.anchor_date.day else due_day, payment_account_id=account_id))
    if result.rowcount != 1:
        raise ValueError("The recurring schedule changed. Review the latest settings before saving.")
    payments = list(session.scalars(select(SentBillPayment).where(
        SentBillPayment.active_key.is_not(None),
        SentBillPayment.bill_key.startswith(f"{schedule.frequency}:{schedule.id}:", autoescape=True)
        | SentBillPayment.occurrence_id.in_(select(BillOccurrence.id).where(
            BillOccurrence.bill_schedule_id == schedule.id)),
    )))
    paid_keys = {payment.bill_key for payment in payments}
    paid_occurrences = {payment.occurrence_id for payment in payments}
    for charge in session.scalars(select(BillOccurrence).where(
        BillOccurrence.bill_schedule_id == schedule.id, BillOccurrence.due_date >= today,
    )):
        key = f"{schedule.frequency}:{schedule.id}:{charge.bill_month}"
        if key in paid_keys or charge.id in paid_occurrences:
            continue
        day = charge.due_date.replace(day=min(due_day, calendar.monthrange(charge.due_date.year, charge.due_date.month)[1]))
        if day >= today:
            charge.due_date = day
        charge.payment_account_id = account_id


def estimate_amount(session, schedule, target_month):
    link = session.scalar(select(DebtBillLink).where(DebtBillLink.bill_schedule_id == schedule.id))
    if link is not None:
        return link.baseline_cents, 'starting'
    if schedule.frequency == "yearly":
        prior = session.scalar(select(BillOccurrence.amount_cents).where(
            BillOccurrence.bill_schedule_id == schedule.id,
            BillOccurrence.bill_month < target_month,
            BillOccurrence.amount_confirmed_at.is_not(None)).order_by(BillOccurrence.bill_month.desc()).limit(1))
        return (schedule.starting_estimate_cents if prior is None else prior), "starting"
    target_month = month_start(target_month)
    ordinal = (target_month.year - 1) * 12 + target_month.month - 1
    year, month = divmod(max(0, ordinal - 3), 12)
    lower = date(year + 1, month + 1, 1)
    amounts = list(session.scalars(select(BillOccurrence.amount_cents).where(
        BillOccurrence.bill_schedule_id == schedule.id,
        BillOccurrence.bill_month >= lower, BillOccurrence.bill_month < target_month,
        BillOccurrence.amount_confirmed_at.is_not(None))))
    if not amounts:
        return schedule.starting_estimate_cents, "starting"
    # All values are nonnegative integer cents. Round a half-cent upward.
    count = len(amounts)
    return (2 * sum(amounts) + count) // (2 * count), f"history_{count}"


def amount_basis_text(charge):
    if charge.debt_plan and charge.due_date > date.today():
        return 'Regular debt payment baseline (not remaining due or payment status)'
    if charge.amount_confirmed_at:
        return "Confirmed amount (not payment status)"
    if charge.bill_schedule and charge.bill_schedule.frequency == "yearly":
        return "Yearly renewal estimate"
    if charge.amount_basis == "starting":
        return "Estimated — starting estimate"
    if charge.amount_basis and charge.amount_basis.startswith("history_"):
        count = int(charge.amount_basis[-1])
        return ("Estimated — three-month average" if count == 3 else
                f"Estimated — available history ({count} of previous 3 months)")
    return "Unconfirmed amount" if charge.kind == "bill" else "Scheduled amount"


def refresh_estimates(session, schedule, today=None):
    today = today or date.today()
    session.flush()
    for charge in session.scalars(select(BillOccurrence).where(
            BillOccurrence.bill_schedule_id == schedule.id,
            BillOccurrence.due_date > today, BillOccurrence.amount_confirmed_at.is_(None))):
        if not schedule.includes_month(charge.bill_month):
            continue
        charge.amount_cents, charge.amount_basis = estimate_amount(session, schedule, charge.bill_month)
    session.flush()


def enable_monthly_bill(session, bill, starting_estimate_cents, confirmed=False, today=None, *, frequency="monthly"):
    if bill.kind != "bill" or bill.subscription_schedule_id:
        raise ValueError("Monthly bill recurrence applies only to regular Bills.")
    if bill.bill_schedule_id:
        raise ValueError("This bill already has a monthly schedule. Use its monthly history.")
    if not confirmed:
        raise ValueError("Confirm the monthly schedule and starting estimate.")
    if frequency not in ("monthly", "yearly"):
        raise ValueError("Choose Monthly or Yearly recurrence.")
    validate_bill(session, bill.name, starting_estimate_cents, bill.due_date,
                  bill.funding_buffer_days, "bill", bill.payment_account_id)
    schedule = BillSchedule(name=bill.name, anchor_date=bill.due_date,
                            starting_estimate_cents=starting_estimate_cents,
                            funding_buffer_days=bill.funding_buffer_days,
                            payment_account_id=bill.payment_account_id,
                            default_fee_cents=bill.default_fee_cents, autopay=bill.autopay, frequency=frequency)
    session.add(schedule)
    session.flush()
    bill.bill_schedule_id, bill.bill_month = schedule.id, month_start(bill.due_date)
    # Enrollment is not confirmation of the existing charge's amount.
    refresh_estimates(session, schedule, today)
    return schedule


def materialize_monthly_bills(session, start, days):
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("Choose a whole number of days from 1 to 365.")
    end = start + timedelta(days=days)
    for schedule in session.scalars(select(BillSchedule).where(BillSchedule.id.not_in(paid_off_bill_schedules()))):
        existing = {r.bill_month for r in session.scalars(select(BillOccurrence).where(
            BillOccurrence.bill_schedule_id == schedule.id))}
        for due in scheduled_dates(schedule.anchor_date, schedule.frequency, start, end, due_day=schedule.due_day):
            month = month_start(due)
            if not schedule.includes_month(month):
                break
            if month in existing:
                continue
            amount, basis = estimate_amount(session, schedule, month)
            charge = create_bill(session, schedule.name, amount, due,
                                 schedule.funding_buffer_days, "bill", schedule.payment_account_id)
            charge.bill_schedule_id, charge.bill_month, charge.amount_basis = schedule.id, month, basis
            session.flush()


def stop_bill_schedule(session, schedule, month, previous, *, confirmed=False):
    if not confirmed:
        raise ValueError("Confirm the last billing month you still owe.")
    if (not isinstance(month, date) or isinstance(month, datetime) or month.day != 1
            or month < month_start(schedule.anchor_date)
            or (schedule.frequency == "yearly" and month.month != schedule.anchor_date.month)):
        raise ValueError("Choose a billing month on or after the first charge. For yearly bills, use the renewal month.")
    changed = session.execute(update(BillSchedule).where(
        BillSchedule.id == schedule.id, BillSchedule.last_owed_month == previous,
    ).values(last_owed_month=month))
    if changed.rowcount != 1:
        raise ValueError("The last owed month changed. Review the current setting before saving.")


def confirm_month_amount(session, schedule, month, amount_cents, confirmed=False,
                         existing_bill_id=None, today=None):
    if not isinstance(month, date) or isinstance(month, datetime) or month.day != 1:
        raise ValueError("Choose a valid billing month (YYYY-MM).")
    if not confirmed:
        raise ValueError("Confirm that this month's amount is accurate; this does not mark it paid.")
    if not schedule.includes_month(month):
        raise ValueError("Choose a billing month on or before the last owed month.")
    if schedule.frequency == "yearly" and (month.month != schedule.anchor_date.month or
                                           month < month_start(schedule.anchor_date)):
        raise ValueError("Choose an annual renewal month on or after the original due date.")
    due = date(month.year, month.month, min(schedule.due_day or schedule.anchor_date.day,
                                          calendar.monthrange(month.year, month.month)[1]))
    validate_bill(session, schedule.name, amount_cents, due, schedule.funding_buffer_days,
                  "bill", schedule.payment_account_id)
    charge = session.scalar(select(BillOccurrence).where(
        BillOccurrence.bill_schedule_id == schedule.id, BillOccurrence.bill_month == month))
    if existing_bill_id:
        existing = session.get(BillOccurrence, existing_bill_id)
        if (existing is None or existing.kind != "bill" or existing.subscription_schedule_id
                or (existing.bill_schedule_id and existing.bill_schedule_id != schedule.id)
                or month_start(existing.due_date) != month):
            raise ValueError("Choose an unlinked regular Bill from the selected month.")
        if charge is not None and charge.id != existing.id:
            raise ValueError("This month already has a charge. Confirm that charge instead; no records were merged.")
        charge = existing
    if charge is None:
        charge = create_bill(session, schedule.name, amount_cents, due,
                             schedule.funding_buffer_days, "bill", schedule.payment_account_id)
    charge.bill_schedule_id, charge.bill_month = schedule.id, month
    charge.amount_cents, charge.amount_basis = amount_cents, "confirmed"
    charge.amount_confirmed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.flush()
    refresh_estimates(session, schedule, today)
    return charge

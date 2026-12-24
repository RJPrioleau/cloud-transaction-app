"""Read-only, unsaved bill funding preview. Never materialize or reserve money."""
from datetime import date, timedelta
from hashlib import sha256
import json

from sqlalchemy import select

from account_models import PaymentAccount
from bill_funding_models import BillPaymentFeeOverride
from bill_models import BillOccurrence, BillSchedule, SubscriptionSchedule
from debt_models import DebtBillLink, DebtCyclePlan, HybridPlan
from debt_repository import latest_debt_balances
from hybrid_plan import rollover_plan
from debt_repository import paid_off_bill_schedules
from income_models import OfficialPayDate
from monthly_bill_repository import estimate_amount, amount_basis_text
from recurring_dates import scheduled_dates

MAX_ROWS = 2000


def checklist(db, today=None, *, window=None, include_past_due=False, annual_month=None, active_annual_keys=(),
              autopay_since=None, open_manual=()):
    today = today or date.today()
    accounts = list(db.scalars(select(PaymentAccount).order_by(PaymentAccount.name, PaymentAccount.id)))
    names = {a.id: a.name for a in accounts}
    if window is None:
        pay_date = OfficialPayDate.official_pay_date
        paydays = list(db.scalars(
            select(pay_date).where(pay_date >= today).distinct().order_by(pay_date).limit(2)
        ))
        payday = paydays[0] if paydays else None
        cutoff = paydays[1] if len(paydays) == 2 else None
        start = today
    else:
        payday, cutoff = window
        start = payday
    if cutoff is None:
        return dict(today=today, payday=payday, cutoff=None, accounts=accounts, rows=[], version=None)
    stored = list(db.scalars(select(BillOccurrence)))
    paid_off = set(db.scalars(paid_off_bill_schedules()))
    plans = {p.bill_schedule_id: p for p in db.scalars(select(DebtBillLink))}
    cycle_plans = {(p.link_id, p.bill_month): p for p in db.scalars(select(DebtCyclePlan))}
    fee_overrides = {item.bill_key: item.fee_cents for item in db.scalars(select(BillPaymentFeeOverride))}
    monthly_schedules = {schedule.id: schedule for schedule in db.scalars(select(BillSchedule))}
    subscriptions = {schedule.id: schedule for schedule in db.scalars(select(SubscriptionSchedule))}
    annual_cutoff = (max(cutoff, date.fromordinal(min(date.max.toordinal(), annual_month.toordinal() + 370)))
                     if annual_month else cutoff)
    hybrid = db.get(HybridPlan, 1)
    settings = json.loads(hybrid.settings) if hybrid else {}
    balances = latest_debt_balances(db) if settings.get('biweekly_rollovers') else {}
    rows = []

    def add(key, name, amount, due, buffer, account_id, basis, virtual=False, confirmed_amount=None,
            occurrence_id=None, debt_link=None, bill_month=None, default_fee=0, annual=False, bill_schedule_id=None,
            requires_two_withdrawals=False, autopay=False, subscription=None):
        interval = 12
        first_direct = False
        if subscription:
            interval = 6 if subscription.frequency == 'semiannual' else 12
            first_direct = subscription.first_out_of_pocket and due == subscription.anchor_date
            annual = subscription.frequency in ('semiannual', 'yearly') and not first_direct
        deadline = due - timedelta(days=buffer)
        carried_renewal = annual and (key in active_annual_keys or f'bill:{occurrence_id}' in active_annual_keys)
        overdue_autopay = autopay and autopay_since is not None and autopay_since <= due
        if deadline > (annual_cutoff if annual else cutoff) or (
                window is not None and due < start and key not in open_manual
                and not (include_past_due or carried_renewal or overdue_autopay)):
            return
        if len(rows) >= MAX_ROWS:
            raise ValueError('Too many eligible bill occurrences. Review schedules and funding buffers before calculating.')
        statement_estimate = amount
        statement_confirmed = confirmed_amount is not None
        cycle_plan = cycle_plans.get((debt_link.id, bill_month)) if debt_link else None
        if cycle_plan:
            amount = cycle_plan.remaining_cents + cycle_plan.extra_cents
            confirmed_amount = None
            basis = 'Lender remaining due plus optional extra'
        debt_plan = (dict(remaining=cycle_plan.remaining_cents, extra=cycle_plan.extra_cents,
                          revision=cycle_plan.revision) if cycle_plan else None)
        if debt_link:
            regular = cycle_plan.remaining_cents if cycle_plan else debt_link.baseline_cents
            directed = rollover_plan(settings, debt_link.debt_id, bill_month, regular,
                                     balances.get(debt_link.debt_id))
            if directed:
                debt_plan = dict(extra=cycle_plan.extra_cents if cycle_plan else 0,
                                 revision=cycle_plan.revision if cycle_plan else 0, **directed)
                amount = directed['remaining'] + directed['rollover'] + debt_plan['extra']
                confirmed_amount = None
                basis = 'Regular payment plus scheduled rollover and optional extra'
        override = fee_overrides.get(key, fee_overrides.get(f'bill:{occurrence_id}'))
        fee = default_fee if override is None else override
        gross = amount + fee if amount else 0
        confirmed_gross = confirmed_amount + fee if confirmed_amount else confirmed_amount
        rows.append(dict(key=key, name=name, amount_cents=gross, due_date=due, deadline=deadline,
            account_id=account_id, account_name=names.get(account_id) if account_id else None,
            basis=basis, virtual=virtual, confirmed_amount=confirmed_gross, occurrence_id=occurrence_id,
            bill_schedule_id=bill_schedule_id, statement_estimate=statement_estimate,
            statement_confirmed=statement_confirmed, requires_two_withdrawals=requires_two_withdrawals, autopay=autopay,
            default_fee=default_fee, fee_override=override, fee_cents=fee if
                (amount if confirmed_amount is None else confirmed_amount) else 0,
            debt_link_id=debt_link.id if debt_link else None, bill_month=bill_month, annual=annual,
            renewal_months=interval, first_out_of_pocket=first_direct,
            use_payment_account=bool(subscription and (interval == 6 or subscription.first_out_of_pocket)),
            debt_plan=debt_plan,
            past_due=due < today, funding_overdue=deadline < today))

    monthly_seen, subscription_seen = set(), set()
    for charge in stored:
        if charge.bill_schedule_id:
            monthly_seen.add((charge.bill_schedule_id, charge.bill_month))
            schedule = monthly_schedules[charge.bill_schedule_id]
            if not schedule.includes_month(charge.bill_month):
                continue
            key = f'{schedule.frequency}:{charge.bill_schedule_id}:{charge.bill_month}'
        elif charge.subscription_schedule_id:
            subscription_seen.add((charge.subscription_schedule_id, charge.due_date))
            key = f'subscription:{charge.subscription_schedule_id}:{charge.due_date}'
        else:
            key = f'bill:{charge.id}'
        if not charge.charge_is_owed or charge.bill_schedule_id in paid_off:
            continue
        plan = plans.get(charge.bill_schedule_id)
        setting = monthly_schedules.get(charge.bill_schedule_id) or subscriptions.get(charge.subscription_schedule_id) or charge
        amount = plan.baseline_cents if plan and charge.due_date >= today else charge.amount_cents
        basis = 'Regular debt payment baseline' if plan and charge.due_date >= today else amount_basis_text(charge)
        add(key, charge.name, amount, charge.due_date, charge.funding_buffer_days, charge.payment_account_id,
            basis, confirmed_amount=charge.amount_cents if charge.amount_confirmed_at else None, occurrence_id=charge.id,
            debt_link=plan, bill_month=charge.bill_month, default_fee=setting.default_fee_cents,
            annual=getattr(setting, 'frequency', None) == 'yearly', bill_schedule_id=charge.bill_schedule_id,
            subscription=subscriptions.get(charge.subscription_schedule_id),
            requires_two_withdrawals=getattr(setting, 'requires_two_withdrawals', False), autopay=setting.autopay)

    def dates(schedule, frequency):
        # Funding deadlines, not due dates, define eligibility. Generate far enough
        # beyond payday to include a later bill whose buffer ends before payday.
        end = annual_cutoff if frequency in ('semiannual', 'yearly') else cutoff
        ordinal = end.toordinal() + schedule.funding_buffer_days + 1
        if ordinal > date.max.toordinal():
            raise ValueError('The funding window exceeds the supported calendar range.')
        first = min(start, autopay_since) if schedule.autopay and autopay_since is not None else start
        for key in open_manual:
            if key.startswith(f"monthly:{schedule.id}:"):
                first = min(first, date.fromisoformat(key.split(":")[-1]))
        return scheduled_dates(schedule.anchor_date, frequency, first, date.fromordinal(ordinal),
                               due_day=getattr(schedule, "due_day", None))

    for schedule in monthly_schedules.values():
        if schedule.id in paid_off:
            continue
        for due in dates(schedule, schedule.frequency):
            month = due.replace(day=1)
            if not schedule.includes_month(month):
                break
            if (schedule.id, month) in monthly_seen:
                continue
            amount, basis = estimate_amount(db, schedule, month)
            label = ('Regular debt payment baseline' if schedule.id in plans else
                     'Yearly renewal estimate' if schedule.frequency == 'yearly' else
                     'Estimated — starting estimate' if basis == 'starting' else
                     'Estimated — confirmed monthly history')
            add(f'{schedule.frequency}:{schedule.id}:{month}', schedule.name, amount, due,
                schedule.funding_buffer_days, schedule.payment_account_id, label, virtual=True,
                debt_link=plans.get(schedule.id), bill_month=month, default_fee=schedule.default_fee_cents,
                annual=schedule.frequency == 'yearly', bill_schedule_id=schedule.id, autopay=schedule.autopay)
    for schedule in subscriptions.values():
        if schedule.state != 'active':
            continue
        for due in dates(schedule, schedule.frequency):
            if (schedule.id, due) not in subscription_seen:
                add(f'subscription:{schedule.id}:{due}', schedule.name, schedule.amount_cents, due,
                    schedule.funding_buffer_days, schedule.payment_account_id, 'Scheduled subscription', virtual=True,
                    default_fee=schedule.default_fee_cents, subscription=schedule,
                    requires_two_withdrawals=schedule.requires_two_withdrawals, autopay=schedule.autopay)
    rows.sort(key=lambda r: (r['past_due'], r['deadline'], r['due_date'], r['name'], r['key']))
    version = sha256(json.dumps(
        dict(payday=payday, cutoff=cutoff, rows=rows), default=str, sort_keys=True
    ).encode()).hexdigest()
    return dict(today=today, payday=payday, cutoff=cutoff, accounts=accounts, rows=rows, version=version)


def transfer_totals(preview, default_account_id, selected_keys):
    if preview['cutoff'] is None:
        raise ValueError('Save a planned payday and a later payday before calculating a transfer checklist.')
    default = next((a for a in preview['accounts'] if a.id == default_account_id and a.kind == 'account'), None)
    if default is None:
        raise ValueError('Select the existing account that is your main savings.')
    selected = set(selected_keys)
    known = {row['key'] for row in preview['rows']}
    if not selected.issubset(known):
        raise ValueError('The checklist changed or a selected bill is invalid. Review the refreshed list.')
    names = {a.id: a.name for a in preview['accounts']}
    groups = {}
    for row in preview['rows']:
        if row['key'] not in selected:
            continue
        destination = row['account_id'] or default.id
        if destination not in names:
            raise ValueError('A payment account is missing. Correct that bill before calculating.')
        group = groups.setdefault(destination, dict(account_id=destination, name=names[destination], rows=[], total_cents=0))
        group['rows'].append(row)
        group['total_cents'] += row['amount_cents']
    ordered = sorted(groups.values(), key=lambda g: (g['name'], g['account_id']))
    return dict(groups=ordered, total_cents=sum(g['total_cents'] for g in ordered), selected_count=len(selected))

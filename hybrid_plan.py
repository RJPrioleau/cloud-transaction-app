"""Project a saved priority order from current debt snapshots."""
from datetime import date
from hashlib import sha256
import json

from sqlalchemy import select
from bill_models import BillOccurrence

from debt_calculations import MAX_CENTS
from debt_models import DebtAccount, DebtBalance, DebtBillLink, HybridPlan
from debt_repository import latest_debt_balances
from debt_strategy import _simulate
from income_repository import parse_net_cents


def month_after(start, offset):
    year, month = divmod(start.month - 1 + offset, 12)
    return date(start.year + year, month + 1, 1)


def regular_payment(debt, month):
    if debt.get('balance_cents') == 0:
        return 0
    if debt['biweekly'] is None:
        return debt['payment_cents']
    anchor = debt['due'].toordinal()
    first = anchor + max(0, (month.toordinal() - anchor + 13) // 14) * 14
    last = month_after(month, 1).toordinal() - 1
    if debt['last']:
        last = min(last, debt['last'].toordinal())
    return max(0, 1 + (last - first) // 14) * debt['biweekly']


def scheduled_rollover(settings, debt_id, month):
    """Continue a released fortnightly payment, grouped by calendar month."""
    rule = settings.get('biweekly_rollovers', {}).get(debt_id)
    if not rule:
        return 0
    return regular_payment(dict(biweekly=rule['cents'], due=date.fromisoformat(rule['first']),
                                last=None), month)


def rollover_plan(settings, debt_id, month, regular, balance):
    scheduled = scheduled_rollover(settings, debt_id, month)
    if not scheduled:
        return None
    period = month.isoformat()[:7]
    paid = sum(p['amount'] for p in settings.get('posted', {}).get(debt_id, [])
               if p['day'][:7] == period)
    minimum = settings.get('minimums', {}).get(period, {}).get(debt_id, regular)
    remaining = max(0, minimum - paid)
    rollover = max(0, scheduled - max(0, paid - minimum))
    if balance is not None:
        rollover = min(rollover, max(0, balance.amount_cents - remaining))
    return dict(source=settings['biweekly_rollovers'][debt_id]['source_name'],
                rollover=rollover, remaining=remaining, minimum=minimum, posted=paid)


def combined_payment(debt, month, settings, posted):
    directed = scheduled_rollover(settings, debt['id'], month)
    if not directed:
        return monthly_minimum(debt, month, settings, posted)
    minimum = settings.get('minimums', {}).get(month.isoformat()[:7], {}).get(
        debt['id'], regular_payment(debt, month))
    return max(minimum + directed, posted.get(debt['id'], 0))


def monthly_minimum(debt, month, settings, posted):
    key = debt['id']
    confirmed = settings.get('minimums', {}).get(month.isoformat()[:7], {}).get(key)
    paid = posted.get(key, 0)
    if confirmed is not None:
        return max(confirmed, paid)
    if paid and debt['biweekly'] is None:
        return paid
    return max(regular_payment(debt, month), paid)


def project(debts, settings):
    start = date.fromisoformat(settings['start'] + '-01')
    for debt in debts:
        if debt['balance_cents'] is None:
            raise ValueError(f"Record a balance for {debt['name']} first.")
        if not debt['balance_cents']:
            continue
        if debt['apr_units'] is None or debt['payment_cents'] is None:
            raise ValueError(f"Check the APR and regular payment for {debt['name']}.")
        if debt['biweekly'] is not None and not debt['due']:
            raise ValueError(f"Enter the first biweekly due date for {debt['name']}.")

    posted = {}
    payoffs = {}
    for d in debts:
        key = d['id']
        entries = [p for p in settings.get('posted', {}).get(key, [])
                   if p['day'][:7] == settings['start']]
        total = sum(p['amount'] for p in entries)
        # A lender-confirmed payoff may reach the tracker on a later day.
        payoff = settings.get('confirmed_payoffs', {}).get(key)
        if (payoff and not d['balance_cents'] and payoff['day'][:7] == settings['start']
                and not any(p['amount'] == payoff['amount'] for p in entries)):
            payoffs[key] = payoff
            total += payoff['amount']
        if total:
            posted[d['id']] = total
    included = posted

    def terms(number, include_rollover=True):
        month = month_after(start, number - 1)
        period = month.isoformat()[:7]
        extra = settings['overrides'].get(period, settings['extra'])
        paid = posted if number == 1 else {}
        reflected = included if number == 1 else {}
        payments = {}
        for d in debts:
            key = d['id']
            calculate = combined_payment if include_rollover else monthly_minimum
            regular = calculate(d, month, settings, paid)
            payments[key] = regular - reflected.get(key, 0)
        return period, settings['base'] + extra, payments, reflected, paid

    active = [d if d['balance_cents'] else dict(d, payment_cents=0, apr_units=0)
              for d in debts if d['balance_cents'] or d['id'] in posted]
    result = _simulate(active, 0, 'hybrid', 0, monthly_terms=terms)
    result.update(included=included, posted=posted, payoffs=payoffs, milestones=[], savings=None)
    if active and result['paid_off']:
        baseline = _simulate(active, 0, 'hybrid', 0, monthly_terms=lambda n: terms(n, False), regular_only=True)
        if baseline['paid_off']:
            result['savings'] = baseline['interest_cents'] - result['interest_cents']
            result['months_saved'] = baseline['months'] - result['months']
    by_id = {d['id']: d for d in active}
    for month in result['schedule']:
        month['by_id'] = {row['id']: row for row in month['rows']}
        # Attribute available base dollars first, then the additional cash for this month.
        rollover = max(0, settings['base'] - month['required'])
        month['rollover_available'] = rollover
        month['extra_budget'] = month['budget'] - settings['base']
        month['extra_to_regular'] = min(month['extra_budget'], max(0, month['required'] - settings['base']))
        for row in month['rows']:
            row['rollover'] = min(rollover, row['extra_cents'])
            rollover -= row['rollover']
            row['added'] = row['extra_cents'] - row['rollover']
            if not row['closing_cents']:
                result['milestones'].append((month['period'], row['name'], month['month']))
        month['rolled_cents'] = month['rollover_available'] - rollover
        # The directed portion already consumed budget before free surplus was allocated.
        for row in month['rows']:
            key = row['id']
            if not scheduled_rollover(settings, key, month_after(start, month['month'] - 1)):
                continue
            minimum = settings.get('minimums', {}).get(month['period'], {}).get(key, by_id[key]['payment_cents'])
            directed = max(0, row['regular_cents'] - max(0, minimum - row['posted']))
            row['regular_cents'] -= directed
            row['extra_cents'] += directed
            row['rollover'] += directed
            month['required'] -= directed
            month['rolled_cents'] += directed
    result['first_rollover'] = next((m for m in result['schedule'] if m['rolled_cents']), None)
    return result


def load_plan(db, today):
    plan = db.get(HybridPlan, 1)
    balances = latest_debt_balances(db)
    links = {link.debt_id: link.baseline_cents for link in db.scalars(select(DebtBillLink))}
    debts = []
    saved = json.loads(plan.settings) if plan else None
    first = {}
    for entry in db.scalars(select(DebtBalance).order_by(DebtBalance.balance_date, DebtBalance.id.desc())):
        first.setdefault(entry.debt_id, entry.amount_cents)
    for d in db.scalars(select(DebtAccount).order_by(DebtAccount.name)):
        if d.status != 'active' and (not saved or d.id not in saved['order']):
            continue
        balance = balances.get(d.id)
        debts.append(dict(id=d.id, name=d.name, apr_units=d.apr_units, initial=first.get(d.id),
            balance_cents=0 if d.status == 'paid_off' else (balance.amount_cents if balance else None),
            as_of=balance.balance_date if balance else None,
            payment_cents=links.get(d.id, d.minimum_payment_cents if d.biweekly_payment_cents is None
                                    else d.biweekly_payment_cents),
            biweekly=d.biweekly_payment_cents, due=d.next_due_date, last=d.biweekly_last_due_date))
    settings = saved or dict(order=[], base=sum(
        d['payment_cents'] or 0 for d in debts), extra=0, overrides={}, start=today.isoformat()[:7])
    order = settings['order']
    settings['start'] = max([settings['start']] + [
        d['as_of'].isoformat()[:7] for d in debts if d['as_of']])
    debts.sort(key=lambda d: order.index(d['id']) if d['id'] in order else len(order))
    start = date.fromisoformat(settings['start'] + '-01')
    bills = dict(db.execute(select(DebtBillLink.debt_id, BillOccurrence.amount_cents)
        .join(BillOccurrence, BillOccurrence.bill_schedule_id == DebtBillLink.bill_schedule_id)
        .where(BillOccurrence.bill_month == start, BillOccurrence.amount_confirmed_at.is_not(None))).all())
    for d in debts:
        d['lab_linked'] = d['id'] in links
        d['bill_amount'] = bills.get(d['id'])
        d['estimate'] = regular_payment(d, start) if d['biweekly'] is None or d['due'] else None
    version = sha256(json.dumps([plan.revision if plan else 0, settings, debts], default=str).encode()).hexdigest()
    return plan, settings, debts, version


def edited_settings(form, debts, settings):
    try:
        start = date.fromisoformat(form['start'] + '-01')
        ranks = [int(form['rank_' + d['id']]) for d in debts]
        if sorted(ranks) != list(range(1, len(debts) + 1)) or not 1900 <= start.year <= 9898:
            raise ValueError
    except (KeyError, ValueError):
        raise ValueError('Choose a valid start month and use each priority exactly once.') from None
    base = parse_net_cents(form.get('base', ''))
    extra = parse_net_cents(form.get('extra', ''))
    overrides = dict(settings['overrides'])
    for key, value in form.items():
        if not key.startswith('month_'):
            continue
        period = key[6:]
        try:
            date.fromisoformat(period + '-01')
        except ValueError:
            raise ValueError('Invalid override month.') from None
        amount = parse_net_cents(value)
        if amount is None:
            overrides.pop(period, None)
        else:
            overrides[period] = amount
    if base is None or extra is None or base + max([extra, *overrides.values()]) > MAX_CENTS:
        raise ValueError('Enter a valid base budget and default extra amount.')
    minimums = dict(settings.get('minimums', {}))
    period = settings['start']
    reviewed = dict(minimums.get(period, {}))
    for d in debts:
        key = d['id']
        field = 'minimum_' + key
        if field not in form:
            continue
        amount = parse_net_cents(form[field])
        if amount is None and form.get('confirm_' + key) == 'yes':
            amount = d['estimate']
        if amount is None:
            reviewed.pop(key, None)
        elif amount > MAX_CENTS:
            raise ValueError('Monthly minimum exceeds the supported range.')
        else:
            reviewed[key] = amount
    if reviewed != minimums.get(period, {}) and period != start.isoformat()[:7]:
        raise ValueError('Save minimums for the displayed month before switching months.')
    minimums[period] = reviewed
    return dict(settings, minimums=minimums, start=start.isoformat()[:7], order=[d['id'] for _, d in sorted(zip(ranks, debts))],
                base=base, extra=extra, overrides=overrides)

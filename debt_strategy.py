"""Unsaved, constant-budget monthly scenarios; not lender or affordability models."""
from debt_calculations import MAX_CENTS, MAX_MONTHS, MONTHLY_RATE_DENOMINATOR


def compare_strategies(debts, extra_cents=0, *, first_month_extra_cents=0):
    if type(extra_cents) is not int or not 0 <= extra_cents <= MAX_CENTS:
        raise ValueError('Enter a known nonnegative extra monthly scenario amount.')
    if type(first_month_extra_cents) is not int or not 0 <= first_month_extra_cents <= MAX_CENTS:
        raise ValueError('Enter a known nonnegative first-month extra amount.')
    if not debts or len(debts) > 50:
        raise ValueError('Provide between 1 and 50 debt scenarios.')
    ids = set()
    for debt in debts:
        if not debt.get('id') or debt['id'] in ids:
            raise ValueError('Each scenario needs a distinct debt identity.')
        ids.add(debt['id'])
        for key in ('balance_cents', 'apr_units', 'payment_cents'):
            if type(debt.get(key)) is not int or not 0 <= debt[key] <= MAX_CENTS:
                raise ValueError(f"{debt['name']}: balance, APR, and regular payment must be known nonnegative values.")
    active = [dict(debt) for debt in debts if debt['balance_cents'] > 0]
    regular = sum(d['payment_cents'] for d in active)
    budget = regular + extra_cents
    principal = sum(d['balance_cents'] for d in active)
    if budget + first_month_extra_cents > MAX_CENTS or principal > MAX_CENTS:
        raise ValueError('Combined scenario amounts exceed the supported monetary range.')
    if active and budget + first_month_extra_cents == 0:
        raise ValueError('A positive total monthly payment is needed for outstanding debts.')
    results = {strategy: _simulate(active, budget, strategy, first_month_extra_cents)
               for strategy in ('snowball', 'avalanche')}
    if extra_cents or first_month_extra_cents:
        for result in results.values():
            if result['schedule']:
                result['extra_payment'] = _first_extra_payment(result['schedule'][0]['rows'], regular)
    complete = all(result['paid_off'] for result in results.values())
    return dict(results=results, regular_cents=regular, extra_cents=extra_cents,
        first_month_extra_cents=first_month_extra_cents,
        budget_cents=budget, principal_cents=principal,
        interest_difference_cents=(results['snowball']['interest_cents']-results['avalanche']['interest_cents']) if complete else None,
        zero_balance_names=[d['name'] for d in debts if d['balance_cents'] == 0])


def _first_extra_payment(rows, regular_budget):
    """Find the first allocation funded with the user's extra, after using freed regular payments."""
    unused_regular = regular_budget - sum(row['regular_cents'] for row in rows)
    for row in rows:
        applied = row['extra_cents']
        rolled = min(unused_regular, applied)
        unused_regular -= rolled
        if applied > rolled:
            return dict(debt_id=row['id'], name=row['name'], amount=applied - rolled)
    return None


def _simulate(debts, budget, strategy, first_month_extra, *, monthly_terms=None, regular_only=False):
    if strategy == 'hybrid':
        ordered = debts
    elif strategy == 'snowball':
        ordered = sorted(debts, key=lambda d: (d['balance_cents'], -d['apr_units'], d['id']))
    else:
        ordered = sorted(debts, key=lambda d: (-d['apr_units'], d['balance_cents'], d['id']))
    balances = {d['id']: d['balance_cents'] for d in ordered}
    payoff = {}
    months, total_interest, total_paid = [], 0, 0
    reason = None
    for month in range(1, MAX_MONTHS + 1):
        if not any(balances.values()):
            break
        rows = []
        if monthly_terms:
            period, available, payments, included, posted = monthly_terms(month)
        else:
            available = budget + (first_month_extra if month == 1 else 0)
        released_before = sum(d['payment_cents'] for d in ordered if balances[d['id']] == 0)
        for debt in ordered:
            opening = balances[debt['id']]
            if opening == 0 and not (monthly_terms and included.get(debt['id'])):
                continue
            interest = (2 * opening * debt['apr_units'] + MONTHLY_RATE_DENOMINATOR) // (2 * MONTHLY_RATE_DENOMINATOR)
            if monthly_terms and included.get(debt['id']):
                interest = 0  # This month's payment is already reflected in the snapshot.
            if opening + interest > MAX_CENTS:
                reason = 'A projected balance exceeds the supported range.'
                break
            owed = opening + interest
            regular = min(payments[debt['id']] if monthly_terms else debt['payment_cents'], owed)
            rows.append(dict(id=debt['id'], name=debt['name'], opening_cents=opening,
                interest_cents=interest, regular_cents=regular, extra_cents=0,
                payment_cents=regular, closing_cents=owed-regular))
        if reason:
            break
        required = sum(row['regular_cents'] for row in rows)
        reflected = sum(included.values()) if monthly_terms else 0
        if regular_only:
            available = required + reflected
        surplus = max(0, available - required - reflected)
        for row in rows:
            extra = min(surplus, row['closing_cents'])
            row['extra_cents'] = extra
            row['payment_cents'] += extra
            row['closing_cents'] -= extra
            surplus -= extra
        interest = sum(row['interest_cents'] for row in rows)
        paid = sum(row['payment_cents'] for row in rows)
        for row in rows:
            balances[row['id']] = row['closing_cents']
            if monthly_terms:
                row['posted'] = posted.get(row['id'], 0)
                row['payment_cents'] += included.get(row['id'], 0)
                if row['posted'] > row['payment_cents']:
                    raise ValueError(f"{row['name']}: check the payment and balance dates before forecasting.")
            if row['closing_cents'] == 0:
                payoff[row['id']] = month
        total_interest += interest
        paid += reflected
        total_paid += paid
        released_after = sum(d['payment_cents'] for d in ordered if balances[d['id']] == 0)
        months.append(dict(month=month, rows=rows, interest_cents=interest,
            payment_cents=paid, rolled_cents=released_before,
            newly_released_cents=released_after-released_before,
            released_total_cents=released_after, unused_cents=surplus,
            remaining_cents=sum(balances.values())))
        # Aggregate debt may initially grow while the high-rate target shrinks.
        # Stop early only when none of the balances can make progress.
        if monthly_terms:
            months[-1].update(period=period, budget=available, required=required + reflected,
                              shortfall=max(0, required + reflected - available))
        elif all(row['closing_cents'] >= row['opening_cents'] for row in rows) and any(balances.values()):
            reason = 'No debt is reduced by this monthly envelope after estimated interest.'
            break
    remaining = sum(balances.values())
    complete = remaining == 0
    return dict(strategy=strategy, paid_off=complete, months=len(months), schedule=months,
        interest_cents=total_interest, paid_cents=total_paid, remaining_cents=remaining,
        reason=reason or (None if complete else f'No payoff within {MAX_MONTHS} months.'),
        order=[dict(id=d['id'], name=d['name'], apr_units=d['apr_units'],
            payment_cents=d['payment_cents'], payoff_month=payoff.get(d['id'])) for d in ordered])

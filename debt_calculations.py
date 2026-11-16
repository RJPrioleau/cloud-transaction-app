"""Pure fixed-payment estimates. No lender-specific accrual or financial writes."""

MAX_CENTS = 9223372036854775807
MAX_MONTHS = 1200
# APR units are 0.0001 percentage point; monthly rate = units / 10000 / 100 / 12.
MONTHLY_RATE_DENOMINATOR = 12_000_000


def fixed_payment_projection(balance_cents, apr_units, payment_cents):
    for label, value in (('Starting balance', balance_cents), ('APR', apr_units),
                         ('Monthly payment', payment_cents)):
        if type(value) is not int or not 0 <= value <= MAX_CENTS:
            raise ValueError(f'{label} must be a known nonnegative value within the supported range.')
    if balance_cents and payment_cents == 0:
        raise ValueError('Enter a positive monthly payment for an outstanding balance.')
    rows = []
    balance, total_interest, total_paid = balance_cents, 0, 0
    for month in range(1, MAX_MONTHS + 1):
        if balance == 0:
            break
        interest = (2 * balance * apr_units + MONTHLY_RATE_DENOMINATOR) // (2 * MONTHLY_RATE_DENOMINATOR)
        if balance + interest > MAX_CENTS:
            raise ValueError('The projected balance exceeds the supported monetary range.')
        if payment_cents <= interest:
            raise ValueError('This payment does not reduce the balance after estimated monthly interest. No payoff can be projected.')
        paid = min(payment_cents, balance + interest)
        closing = balance + interest - paid
        rows.append(dict(month=month, opening_cents=balance, interest_cents=interest,
                         payment_cents=paid, principal_cents=paid-interest, closing_cents=closing))
        total_interest += interest
        total_paid += paid
        balance = closing
    return dict(rows=rows, paid_off=balance == 0, months=len(rows),
                total_interest_cents=total_interest, total_paid_cents=total_paid,
                remaining_cents=balance, starting_cents=balance_cents,
                apr_units=apr_units, payment_cents=payment_cents, limit_months=MAX_MONTHS)

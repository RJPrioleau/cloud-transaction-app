from decimal import Decimal, ROUND_HALF_UP
import unittest

from sqlalchemy import inspect, text

from debt_calculations import fixed_payment_projection, MAX_CENTS, MAX_MONTHS
from database import session_scope
import tests.test_debts as debt_tests


class ProjectionCalculationTests(unittest.TestCase):
    def test_zero_interest_and_reduced_final_payment(self):
        result = fixed_payment_projection(10000, 0, 3000)
        self.assertTrue(result['paid_off'])
        self.assertEqual(result['months'], 4)
        self.assertEqual(result['total_interest_cents'], 0)
        self.assertEqual([r['payment_cents'] for r in result['rows']], [3000,3000,3000,1000])
        self.assertEqual(result['total_paid_cents'],10000)

    def test_reference_schedule_matches_independent_decimal_calculation(self):
        result = fixed_payment_projection(100000,120000,10000)
        balance, interest_total, expected = Decimal('1000.00'), Decimal(0), []
        while balance:
            interest = (balance * Decimal('0.12') / 12).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            paid = min(Decimal('100.00'),balance+interest)
            closing = balance+interest-paid
            expected.append((int(balance*100),int(interest*100),int(paid*100),int(closing*100)))
            interest_total += interest
            balance = closing
        self.assertEqual([(r['opening_cents'],r['interest_cents'],r['payment_cents'],r['closing_cents']) for r in result['rows']],expected)
        self.assertEqual(result['total_interest_cents'],int(interest_total*100))
        self.assertEqual(result['total_paid_cents'],100000+result['total_interest_cents'])

    def test_half_cent_rounds_up(self):
        result = fixed_payment_projection(100,60000,100)
        self.assertEqual(result['rows'][0]['interest_cents'],1)
        self.assertEqual(result['rows'][-1]['payment_cents'],1)

    def test_interest_precedes_payment_and_overpayment_is_capped(self):
        result = fixed_payment_projection(10000,120000,50000)
        self.assertEqual(result['months'],1)
        self.assertEqual(result['total_interest_cents'],100)
        self.assertEqual(result['total_paid_cents'],10100)
        self.assertEqual(result['remaining_cents'],0)

    def test_zero_balance_is_already_paid_without_interest_or_payments(self):
        result = fixed_payment_projection(0,120000,0)
        self.assertEqual(result['rows'],[])
        self.assertTrue(result['paid_off'])
        self.assertEqual(result['months'],0)

    def test_insufficient_payments_do_not_claim_payoff(self):
        for payment in (0,99,100):
            with self.subTest(payment=payment), self.assertRaises(ValueError):
                fixed_payment_projection(10000,120000,payment)

    def test_unknown_negative_noninteger_and_overflow_inputs_rejected(self):
        for invalid in (None,-1,True,1.5,'100',MAX_CENTS+1):
            for position in range(3):
                args=[10000,120000,1000]
                args[position]=invalid
                with self.subTest(invalid=invalid,position=position),self.assertRaises(ValueError):
                    fixed_payment_projection(*args)
        with self.assertRaises(ValueError):
            fixed_payment_projection(MAX_CENTS,120000,1000)

    def test_limit_is_bounded_and_totals_are_only_for_window(self):
        result = fixed_payment_projection(100000,0,1)
        self.assertFalse(result['paid_off'])
        self.assertEqual(result['months'],MAX_MONTHS)
        self.assertEqual(result['remaining_cents'],100000-MAX_MONTHS)
        self.assertEqual(result['total_paid_cents'],MAX_MONTHS)

    def test_every_row_reconciles_and_precision_is_retained(self):
        result = fixed_payment_projection(98765,123456,12345)
        for row in result['rows']:
            self.assertEqual(row['opening_cents']+row['interest_cents']-row['payment_cents'],row['closing_cents'])
            self.assertEqual(row['payment_cents']-row['interest_cents'],row['principal_cents'])
            self.assertGreaterEqual(row['closing_cents'],0)
        self.assertEqual(sum(r['principal_cents'] for r in result['rows']),98765)


class ProjectionRouteTests(unittest.TestCase):
    setUp = debt_tests.DebtTests.setUp
    create = debt_tests.DebtTests.create
    balance = debt_tests.DebtTests.balance

    def test_standalone_scenario_requires_no_debt_and_creates_no_financial_records(self):
        def snapshot():
            with self.engine.connect() as conn:
                return {name:conn.execute(text('SELECT * FROM "'+name+'"')).all() for name in inspect(conn).get_table_names()}
        before=snapshot()
        response=self.client.post('/debts/projection',data=dict(balance='100.00',apr='12',payment='50',assumptions='yes'))
        self.assertEqual(response.status_code,200)
        self.assertIn(b'Estimated time to payoff: 3 month(s)',response.data)
        self.assertIn(b'not calendar payment dates',response.data)
        self.assertEqual(snapshot(),before)

    def test_saved_card_prefills_facts_and_scenario_does_not_update_them(self):
        debt=self.create(apr='12.3456',minimum_payment='30',new_purchases_expected='yes')
        self.balance(debt,10000)
        path='/debts/'+debt.id+'/projection'
        response=self.client.get(path)
        self.assertEqual(response.status_code,200)
        self.assertIn(b'value="12.3456"',response.data)
        self.assertIn(b'Yes or Unknown',response.data)
        with self.engine.connect() as conn:
            before=conn.execute(text('SELECT * FROM debt_accounts')).all(),conn.execute(text('SELECT * FROM debt_balances')).all()
        self.assertEqual(self.client.post(path,data=dict(balance='200',apr='0',payment='50',assumptions='yes')).status_code,200)
        with self.engine.connect() as conn:
            after=conn.execute(text('SELECT * FROM debt_accounts')).all(),conn.execute(text('SELECT * FROM debt_balances')).all()
        self.assertEqual(before,after)

    def test_missing_information_and_nonamortization_show_errors_without_results(self):
        for changes in (dict(balance=''),dict(apr=''),dict(payment=''),dict(assumptions=''),
                dict(balance='-1'),dict(apr='NaN'),dict(payment='0.001'),dict(payment='0.01')):
            fields=dict(balance='100',apr='12',payment='30',assumptions='yes')
            fields.update(changes)
            response=self.client.post('/debts/projection',data=fields)
            self.assertEqual(response.status_code,400)
            self.assertNotIn(b'<h2>Estimated result</h2>',response.data)

    def test_missing_debt_and_unsupported_loan(self):
        self.assertEqual(self.client.get('/debts/missing/projection').status_code,404)
        with session_scope(self.engine) as db:
            from debt_repository import create_debt
            loan=create_debt(db,dict(name='Loan',debt_type='vehicle_loan'))
        self.assertEqual(self.client.get('/debts/'+loan.id+'/projection').status_code,400)

    def test_unknown_card_values_are_not_filled_with_invented_defaults(self):
        debt=self.create()
        response=self.client.get('/debts/'+debt.id+'/projection')
        self.assertEqual(response.status_code,200)
        self.assertIn(b'name="balance" inputmode="decimal" value=""',response.data)
        self.assertIn(b'name="apr" inputmode="decimal" value=""',response.data)

    def test_limit_page_does_not_label_partial_totals_as_payoff(self):
        response=self.client.post('/debts/projection',data=dict(balance='1000',apr='0',payment='.01',assumptions='yes'))
        # Dollar parser requires a leading zero, as elsewhere in the application.
        self.assertEqual(response.status_code,400)
        response=self.client.post('/debts/projection',data=dict(balance='1000',apr='0',payment='0.01',assumptions='yes'))
        self.assertEqual(response.status_code,200)
        self.assertIn(b'not lifetime totals',response.data)
        self.assertNotIn(b'Estimated time to payoff:',response.data)

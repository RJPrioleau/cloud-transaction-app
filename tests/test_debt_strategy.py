from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import unittest

from openpyxl import load_workbook
from sqlalchemy import inspect, text

from database import session_scope
from debt_strategy import compare_strategies
from debt_calculations import MAX_CENTS, MAX_MONTHS
from debt_models import DebtBillLink
from debt_repository import create_debt
from bill_repository import create_bill
from monthly_bill_repository import enable_monthly_bill
from debt_bill_repository import save_debt_bill_link
from income_repository import create_income_source, create_official_pay_date
import tests.test_debts as debt_tests


def debt(identity, balance=10000, apr=120000, payment=2000):
    return dict(id=identity,name='Example '+identity,balance_cents=balance,apr_units=apr,payment_cents=payment)


class StrategyTests(unittest.TestCase):
    def test_handoff_uses_only_new_extra_money_on_the_first_target(self):
        result = compare_strategies([debt('small', 500, 0, 1000), debt('large', 10000, 0, 1000)], 750)
        for strategy in result['results'].values():
            self.assertEqual(strategy['extra_payment'], dict(
                debt_id='large', name='Example large', amount=750))
        limited = compare_strategies([debt('small', 1250, 0, 1000), debt('large', 10000, 0, 1000)],
                                     first_month_extra_cents=750)
        self.assertEqual(limited['results']['snowball']['extra_payment']['amount'], 250)

    def test_different_priority_orders_and_minimums_before_extra(self):
        result=compare_strategies([debt('small',10000,0,1000),debt('high',20000,240000,1000)],500)
        snow,ava=result['results']['snowball'],result['results']['avalanche']
        self.assertEqual([d['id'] for d in snow['order']],['small','high'])
        self.assertEqual([d['id'] for d in ava['order']],['high','small'])
        for r,target in ((snow,'small'),(ava,'high')):
            rows={row['id']:row for row in r['schedule'][0]['rows']}
            self.assertEqual([row['regular_cents'] for row in rows.values()],[1000,1000])
            self.assertEqual(rows[target]['extra_cents'],500)

    def test_freed_payment_rolls_once_with_same_month_final_payment_surplus(self):
        result=compare_strategies([debt('a',1500,0,1000),debt('b',10000,0,1000)])
        for r in result['results'].values():
            self.assertEqual(r['schedule'][1]['newly_released_cents'],1000)
            self.assertEqual(r['schedule'][2]['rolled_cents'],1000)
            self.assertEqual(r['schedule'][2]['payment_cents'],2000)
            rows={row['id']:row for row in r['schedule'][1]['rows']}
            self.assertEqual(rows['a']['payment_cents'],500)
            self.assertEqual(rows['b']['payment_cents'],1500)
            self.assertEqual(r['paid_cents'],11500)
            self.assertEqual(r['months'],6)

    def test_zero_balance_does_not_create_phantom_freed_money(self):
        result=compare_strategies([debt('zero',0,0,9999),debt('active',10000,0,1000)])
        self.assertEqual(result['budget_cents'],1000)
        self.assertEqual(result['zero_balance_names'],['Example zero'])
        self.assertEqual(result['results']['snowball']['months'],10)

    def test_no_debt_payments_or_interest_for_all_zero_balances(self):
        result=compare_strategies([debt('zero',0,0,1000)],1000)
        self.assertEqual(result['regular_cents'],0)
        for r in result['results'].values():
            self.assertTrue(r['paid_off'])
            self.assertEqual((r['months'],r['interest_cents'],r['paid_cents']),(0,0,0))

    def test_reference_decimal_simulator_and_invariants(self):
        source=[debt('a',34567,187500,1500),debt('b',89123,65000,3400),debt('c',15000,240000,1200)]
        original=deepcopy(source)
        result=compare_strategies(source,1000)
        self.assertEqual(source,original)
        for key,r in result['results'].items():
            ordered=sorted(source,key=(lambda d:(d['balance_cents'],-d['apr_units'],d['id'])) if key=='snowball' else (lambda d:(-d['apr_units'],d['balance_cents'],d['id'])))
            amounts={d['id']:Decimal(d['balance_cents'])/100 for d in source}
            reference=[]
            while any(amounts.values()):
                entries=[]
                for d in ordered:
                    opening=amounts[d['id']]
                    if not opening:
                        continue
                    interest=(opening*Decimal(d['apr_units'])/Decimal('1000000')/12).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)
                    paid=min(Decimal(d['payment_cents'])/100,opening+interest)
                    entries.append([d['id'],opening,interest,paid,opening+interest-paid])
                available=Decimal(result['budget_cents'])/100-sum(e[3] for e in entries)
                for e in entries:
                    extra=min(available,e[4])
                    e[3]+=extra
                    e[4]-=extra
                    available-=extra
                    amounts[e[0]]=e[4]
                reference.append([(e[0],*[int(v*100) for v in e[1:]]) for e in entries])
            actual=[[(row['id'],row['opening_cents'],row['interest_cents'],row['payment_cents'],row['closing_cents']) for row in m['rows']] for m in r['schedule']]
            self.assertEqual(actual,reference)
            self.assertEqual(r['paid_cents'],result['principal_cents']+r['interest_cents'])
            for month in r['schedule']:
                self.assertEqual(month['payment_cents']+month['unused_cents'],result['budget_cents'])
                for row in month['rows']:
                    self.assertEqual(row['opening_cents']+row['interest_cents']-row['payment_cents'],row['closing_cents'])
                    self.assertGreaterEqual(row['closing_cents'],0)

    def test_ties_are_deterministic_and_input_order_independent(self):
        source=[debt('b'),debt('a')]
        self.assertEqual(compare_strategies(source),compare_strategies(list(reversed(source))))
        self.assertEqual(compare_strategies(source)['results']['snowball']['order'][0]['id'],'a')

    def test_nonprogress_and_limit_never_claim_lifetime_savings(self):
        result=compare_strategies([debt('a',10000,120000,100)])
        self.assertIsNone(result['interest_difference_cents'])
        self.assertFalse(result['results']['snowball']['paid_off'])
        self.assertEqual(result['results']['snowball']['months'],1)
        result=compare_strategies([debt('a',100000,0,1)])
        self.assertIsNone(result['interest_difference_cents'])
        self.assertEqual(result['results']['snowball']['months'],MAX_MONTHS)

    def test_initial_aggregate_nonreduction_can_still_make_progress(self):
        # High-rate principal shrinks while a lower-rate balance initially grows.
        source=[debt('high',10000,240000,100),debt('low',10000,120000,50)]
        result=compare_strategies(source,150)
        r=result['results']['avalanche']
        self.assertEqual(r['schedule'][0]['remaining_cents'],20000)
        self.assertGreater(r['months'],1)
        self.assertTrue(r['paid_off'])

    def test_invalid_missing_and_overflow_values(self):
        for invalid in (None,-1,True,1.1,'100',MAX_CENTS+1):
            for key in ('balance_cents','apr_units','payment_cents'):
                d=debt('a')
                d[key]=invalid
                with self.subTest(key=key,invalid=invalid),self.assertRaises(ValueError):
                    compare_strategies([d])
            with self.assertRaises(ValueError):
                compare_strategies([debt('a')],invalid)
        for source in ([],[debt('a'),debt('a')],[debt('a',payment=0)], [debt(str(i)) for i in range(51)], [debt('a',MAX_CENTS),debt('b',1)]):
            with self.assertRaises(ValueError):
                compare_strategies(source)
        result=compare_strategies([debt('a',MAX_CENTS,120000,1000)])
        self.assertFalse(result['results']['snowball']['paid_off'])
        self.assertEqual(result['results']['snowball']['months'],0)


class StrategyRouteTests(unittest.TestCase):
    setUp=debt_tests.DebtTests.setUp
    create=debt_tests.DebtTests.create
    balance=debt_tests.DebtTests.balance

    def fields(self,debt,**changes):
        fields={'balance_'+debt.id:'100', 'apr_'+debt.id:'12', 'payment_'+debt.id:'20', 'extra':'0', 'assumptions':'yes'}
        fields.update(changes)
        return fields

    def test_excel_export_includes_reviewed_inputs_allocations_and_rollovers(self):
        with session_scope(self.engine) as db:
            debt = create_debt(db, dict(name="=Example loan", debt_type="vehicle_loan"))
        fields = self.fields(debt, extra="10")
        comparison = self.client.post("/debts/compare", data=fields)
        self.assertIn(b"Download comparison (.xlsx)", comparison.data)
        self.assertIn(b"allocation-scroll", comparison.data)
        response = self.client.post("/debts/compare", data={**fields, "format": "xlsx"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("debt-strategy-comparison.xlsx", response.headers["Content-Disposition"])
        book = load_workbook(BytesIO(response.data))
        self.addCleanup(book.close)
        for strategy in ("Snowball", "Avalanche"):
            allocations = book[f"{strategy} allocations"]
            self.assertEqual(allocations.freeze_panes, "C2")
            self.assertEqual((allocations["B2"].value, allocations["B2"].data_type), ("=Example loan", "s"))
            self.assertEqual(allocations["G2"].value, 30)
            self.assertEqual(book[f"{strategy} rollover"]["C2"].value, 30)
        self.assertEqual(book["Starting debts"]["B2"].value, 100)

    def test_linked_baseline_prefill_and_unlinked_temporary_payment(self):
        linked=self.create(minimum_payment='10')
        unlinked=self.create(minimum_payment='25')
        self.balance(linked)
        self.balance(unlinked)
        with session_scope(self.engine) as db:
            bill=create_bill(db,'Example monthly bill',1000,date.today())
            schedule=enable_monthly_bill(db,bill,1000,confirmed=True)
            save_debt_bill_link(db,linked.id,schedule.id,1500,expected_revision=0,request_key='link',note='Test baseline',confirmed=True)
        response=self.client.get('/debts/compare')
        self.assertEqual(response.status_code,200)
        self.assertIn(('name="payment_'+linked.id+'" value="15.00"').encode(),response.data)
        self.assertIn(('name="payment_'+unlinked.id+'" value="25.00"').encode(),response.data)
        self.assertIn(b'Temporary scenario payment',response.data)
        self.assertIn(b'name="extra" value="0.00"',response.data)

    def test_forecast_extra_funds_bills_and_regular_debt_first_and_is_used_once(self):
        debt = self.create(minimum_payment="20")
        self.balance(debt)
        month = (date.today().replace(day=28) + timedelta(days=4)).replace(day=1)
        with session_scope(self.engine) as db:
            payroll = create_income_source(db, "Example wages")
            payroll.expected_net_cents = 20000
            create_official_pay_date(db, payroll.id, month.replace(day=5))
            create_bill(db, "Required bill", 10000, month.replace(day=16), 0)
        chosen = month.strftime("%Y-%m")
        response = self.client.get("/debts/compare", query_string=dict(funding_month=chosen))
        self.assertIn(b"$100.00", response.data)
        too_much = self.client.post("/debts/compare", data=self.fields(
            debt, funding_month=chosen, forecast_extra="81"))
        self.assertEqual(too_much.status_code, 400)
        self.assertIn(b"$80.00", too_much.data)
        response = self.client.post("/debts/compare", data=self.fields(
            debt, funding_month=chosen, forecast_extra="50"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Extra in the first month only: $50.00.", response.data)
        self.assertIn(b"Review in Bill Pay Lab", response.data)
        scenario = compare_strategies([dict(id=debt.id, name="Example debt", balance_cents=10000,
            apr_units=0, payment_cents=2000)], first_month_extra_cents=5000)
        self.assertEqual([m["payment_cents"] for m in scenario["results"]["snowball"]["schedule"]],
                         [7000, 2000, 1000])

    def test_post_changes_no_saved_tables_and_escapes_names(self):
        d=self.create()
        self.balance(d)
        with session_scope(self.engine) as db:
            db.execute(text('UPDATE debt_accounts SET name=:name'),dict(name='<script>Example</script>'))
        def snapshot():
            with self.engine.connect() as conn:
                return {name:conn.execute(text('SELECT * FROM "'+name+'"')).all() for name in inspect(conn).get_table_names()}
        before=snapshot()
        response=self.client.post('/debts/compare',data=self.fields(d,extra='10'))
        self.assertEqual(response.status_code,200)
        self.assertIn(b'&lt;script&gt;Example',response.data)
        self.assertIn(b'Avalanche',response.data)
        self.assertEqual(snapshot(),before)

    def test_missing_values_assumptions_and_new_unknown_debt_block_results(self):
        d=self.create()
        for change in ({'assumptions':''},{'extra':''},{'extra':'-1'},{'apr_'+d.id:''},{'payment_'+d.id:'0'}):
            response=self.client.post('/debts/compare',data=self.fields(d,**change))
            self.assertEqual(response.status_code,400)
            self.assertNotIn(b'<h2>Same monthly envelope',response.data)
        self.create()
        self.assertEqual(self.client.post('/debts/compare',data=self.fields(d)).status_code,400)

    def test_paid_off_is_excluded_and_empty_portfolio_is_explicit(self):
        self.create(status='paid_off')
        response=self.client.get('/debts/compare')
        self.assertIn(b'Excluded because marked paid off',response.data)
        self.assertIn(b'No active debts',response.data)
        self.assertEqual(self.client.post('/debts/compare',data={'assumptions':'yes','extra':'0'}).status_code,400)

    def test_incomplete_scenarios_are_not_presented_as_debt_free(self):
        d=self.create()
        response=self.client.post('/debts/compare',data=self.fields(d,**{'payment_'+d.id:'0.01'}))
        self.assertEqual(response.status_code,200)
        self.assertIn(b'No lifetime interest-savings comparison',response.data)
        self.assertIn(b'Not established',response.data)

from datetime import date, timedelta
import unittest

from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine

import tests.test_account_balances as account_tests
from database import session_scope
from account_repository import create_account, record_balance
from bill_repository import create_bill
from bill_models import BillOccurrence, BillSchedule, SubscriptionSchedule
from income_repository import create_income_source, create_official_pay_date
from debt_repository import create_debt
from debt_bill_repository import save_debt_bill_link
from monthly_bill_repository import materialize_monthly_bills
from funding_checklist import checklist, transfer_totals
from funding_routes import funding


class FundingChecklistTests(unittest.TestCase):
    def setUp(self):
        account_tests.AccountBalanceTests.setUp(self)
        self.client.application.register_blueprint(funding)
        self.today=date.today()
        self.cutoff=self.today+timedelta(days=7)
        with session_scope(self.engine) as db:
            source=create_income_source(db,'Example payroll')
            self.source_id=source.id
            create_official_pay_date(db,source.id,self.today+timedelta(days=1))
            create_official_pay_date(db,source.id,self.cutoff)
            self.savings=create_account(db,'Example bills savings')

    def preview(self):
        with session_scope(self.engine) as db:
            return checklist(db,today=self.today)

    def bill(self,name='Example bill',amount=10000,days=5,buffer=3,account_id=None):
        with session_scope(self.engine) as db:
            return create_bill(db,name,amount,self.today+timedelta(days=days),buffer,payment_account_id=account_id)

    def snapshot(self):
        with self.engine.connect() as conn:
            return {name:conn.execute(text('SELECT * FROM "'+name+'"')).all() for name in inspect(conn).get_table_names()}

    def test_deadlines_include_payday_and_due_dates_after_payday(self):
        self.bill('Before',days=5)
        self.bill('On cutoff',days=10,buffer=3)
        self.bill('Due on cutoff',days=7,buffer=0)
        self.bill('Too late',days=11,buffer=3)
        rows=self.preview()['rows']
        self.assertEqual({r['name'] for r in rows},{'Before','On cutoff','Due on cutoff'})
        self.assertEqual(next(r for r in rows if r['name']=='On cutoff')['deadline'],self.cutoff)

    def test_window_uses_distinct_paydays_starting_today_across_all_sources(self):
        with session_scope(self.engine) as db:
            create_official_pay_date(db,self.source_id,self.today)
            other=create_income_source(db,'Other payroll')
            create_official_pay_date(db,other.id,self.today)
        preview=self.preview()
        self.assertEqual(preview['payday'],self.today)
        self.assertEqual(preview['cutoff'],self.today+timedelta(days=1))

    def test_one_payday_needs_a_following_payday(self):
        with self.engine.begin() as conn:
            conn.execute(text('DELETE FROM official_pay_dates WHERE official_pay_date = :cutoff'),
                         {'cutoff': self.cutoff.isoformat()})
        self.assertIsNone(self.preview()['cutoff'])
        response=self.client.get('/bills/funding')
        self.assertEqual(response.status_code,200)
        self.assertIn(b'Save a later payday',response.data)
        self.assertNotIn(b'Calculate totals by destination',response.data)

    def test_no_future_payday_shows_no_guessed_total(self):
        with self.engine.begin() as conn:
            conn.execute(text('DELETE FROM official_pay_dates'))
        self.assertIsNone(self.preview()['cutoff'])
        response=self.client.get('/bills/funding')
        self.assertEqual(response.status_code,200)
        self.assertIn(b'No saved payday today or later',response.data)
        self.assertNotIn(b'Selected funding total',response.data)

    def test_grouping_uses_default_only_for_unassigned_and_does_not_subtract_balances(self):
        self.bill('Unassigned one',10000)
        self.bill('Unassigned two',5000)
        self.bill('Checking',3000,account_id=self.account.id)
        with session_scope(self.engine) as db:
            record_balance(db,self.savings,999999,self.today)
        p=self.preview()
        result=transfer_totals(p,self.savings.id,[r['key'] for r in p['rows']])
        groups={g['account_id']:g for g in result['groups']}
        self.assertEqual(groups[self.savings.id]['total_cents'],15000)
        self.assertEqual(groups[self.account.id]['total_cents'],3000)
        self.assertEqual(result['total_cents'],18000)

    def test_deselection_and_empty_selection_affect_only_calculation(self):
        self.bill('One',10000)
        self.bill('Two',5000)
        p=self.preview()
        before=self.snapshot()
        result=transfer_totals(p,self.savings.id,[p['rows'][0]['key']])
        self.assertEqual(result['total_cents'],p['rows'][0]['amount_cents'])
        self.assertEqual(transfer_totals(p,self.savings.id,[])['total_cents'],0)
        self.assertEqual(self.snapshot(),before)

    def test_past_due_and_missed_funding_deadline_are_distinct(self):
        old=self.bill('Past bill',days=-1)
        urgent=self.bill('Urgent bill',days=1,buffer=3)
        response=self.client.get('/bills/funding')
        p=self.preview()
        past=next(r for r in p['rows'] if r['name']=='Past bill')
        urgent_row=next(r for r in p['rows'] if r['name']=='Urgent bill')
        self.assertTrue(past['past_due'])
        self.assertFalse(urgent_row['past_due'])
        self.assertTrue(urgent_row['funding_overdue'])
        self.assertIn(('value="bill:'+old.id+'"  aria-label').encode(),response.data)
        self.assertIn(('value="bill:'+urgent.id+'" checked').encode(),response.data)

    def test_unsaved_monthly_preview_and_materialized_equivalent_are_not_duplicated(self):
        with session_scope(self.engine) as db:
            schedule=BillSchedule(name='Monthly preview',starting_estimate_cents=4321,
                anchor_date=self.today+timedelta(days=10),funding_buffer_days=3)
            db.add(schedule)
            db.flush()
            schedule_id=schedule.id
        before=self.snapshot()
        p=self.preview()
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(len(p['rows']),1)
        self.assertTrue(p['rows'][0]['virtual'])
        with session_scope(self.engine) as db:
            materialize_monthly_bills(db,self.today,30)
        again=self.preview()
        self.assertEqual(len(again['rows']),1)
        self.assertEqual(again['rows'][0]['key'],p['rows'][0]['key'])
        self.assertEqual(again['rows'][0]['amount_cents'],4321)
        self.assertFalse(again['rows'][0]['virtual'])

    def test_active_subscriptions_are_previewed_covered_and_inactive_are_not(self):
        with session_scope(self.engine) as db:
            for state in ('active','inactive','covered'):
                db.add(SubscriptionSchedule(name=state,frequency='monthly',anchor_date=self.today+timedelta(days=10),
                    amount_cents=900,funding_buffer_days=3,state=state,coverage_label='Sponsor' if state=='covered' else None))
        p=self.preview()
        self.assertEqual([r['name'] for r in p['rows']],['active'])
        self.assertEqual(p['rows'][0]['amount_cents'],900)

    def test_reference_only_saved_charge_is_excluded(self):
        with session_scope(self.engine) as db:
            bill=create_bill(db,'Covered subscription',999,self.today,kind='subscription')
            bill.subscription_state='covered'
            bill.coverage_label='Sponsor'
            bill.charge_is_owed=False
        self.assertEqual(self.preview()['rows'],[])

    def test_regular_debt_baseline_and_confirmed_amount_remain_separate(self):
        with session_scope(self.engine) as db:
            d=create_debt(db,dict(name='Example debt',debt_type='personal_loan'))
            s=BillSchedule(name='Debt bill',starting_estimate_cents=15000,
                anchor_date=self.today,funding_buffer_days=0)
            db.add(s)
            db.flush()
            charge=create_bill(db,'Debt bill',0,self.today,funding_buffer_days=0)
            charge.bill_schedule_id=s.id
            charge.bill_month=self.today.replace(day=1)
            from datetime import datetime
            charge.amount_confirmed_at=datetime.now()
            charge.amount_basis='confirmed'
            save_debt_bill_link(db,d.id,s.id,10000,expected_revision=0,request_key='test',note='Baseline',confirmed=True)
        p=self.preview()
        row=next(r for r in p['rows'] if r['name']=='Debt bill')
        self.assertEqual(row['amount_cents'],10000)
        self.assertEqual(row['confirmed_amount'],0)
        self.assertEqual(row['basis'],'Regular debt payment baseline')

    def test_invalid_default_or_unknown_selection_is_rejected(self):
        self.bill()
        p=self.preview()
        for default,keys in (('',[]),('missing',[]),(self.savings.id,['invalid'])):
            with self.assertRaises(ValueError):
                transfer_totals(p,default,keys)
        with session_scope(self.engine) as db:
            vault=create_account(db,'Vault','vault','Savings')
        with self.assertRaises(ValueError):
            transfer_totals(self.preview(),vault.id,[])

    def test_route_calculation_never_executes_financial_writes(self):
        self.bill('<script>Example</script>')
        p=self.preview()
        before=self.snapshot()
        def no_writes(conn,cursor,statement,parameters,context,executemany):
            if statement.lstrip().upper().startswith(('INSERT','UPDATE','DELETE','CREATE','ALTER','DROP','REPLACE')):
                raise AssertionError('Read-only checklist attempted a write')
        event.listen(Engine,'before_cursor_execute',no_writes)
        try:
            self.assertEqual(self.client.get('/bills/funding').status_code,200)
            response=self.client.post('/bills/funding',data=dict(default_account_id=self.savings.id,
                version=p['version'],selected=[r['key'] for r in p['rows']]))
            self.assertEqual(response.status_code,200)
            self.assertIn(b'Selected funding total: $100.00',response.data)
            self.assertIn(b'&lt;script&gt;Example',response.data)
        finally:
            event.remove(Engine,'before_cursor_execute',no_writes)
        self.assertEqual(self.snapshot(),before)

    def test_stale_bill_or_payday_requires_recalculation(self):
        self.bill()
        p=self.preview()
        self.bill('New bill',500)
        response=self.client.post('/bills/funding',data=dict(default_account_id=self.savings.id,
            version=p['version'],selected=[r['key'] for r in p['rows']]))
        self.assertEqual(response.status_code,400)
        self.assertIn(b'Review the refreshed list',response.data)
        self.assertNotIn(b'Selected funding total:',response.data)

    def test_no_accounts_or_zero_amount_is_not_guessed(self):
        self.bill('Zero bill',0)
        p=self.preview()
        result=transfer_totals(p,self.savings.id,[r['key'] for r in p['rows']])
        self.assertEqual(result['selected_count'],1)
        self.assertEqual(result['total_cents'],0)

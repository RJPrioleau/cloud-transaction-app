from datetime import date
import unittest
from unittest.mock import Mock, patch
from hybrid_plan import project, regular_payment, load_plan
from hybrid_sheet import requests_for, publish, posted_payments
from database import session_scope
import tests.test_debts as fixtures


def debt(key, balance, payment=1000):
    return dict(id=key, name=key, balance_cents=balance, payment_cents=payment, apr_units=0,
                biweekly=None, due=None, last=None, as_of=date(2026,12,6))


class HybridTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(start='2026-12', base=2000, extra=500, overrides={'2026-12':0, '2027-01':3000})
        self.debts = [debt('a', 1200), debt('b', 9000)]

    def test_confirmed_payoff_uses_budget_once_before_rollover(self):
        debts = [debt('a', 0), debt('b', 152600, 25433)]
        settings = dict(start='2026-12', base=29094, extra=0, overrides={},
                        confirmed_payoffs={'a': dict(day='2026-12-23', amount=10643)},
                        biweekly_rollovers={'b': dict(first='2027-01-06', cents=2661, source_name='a')})
        result = project(debts, settings)
        dec, jan = result['schedule'][:2]
        self.assertEqual(dec['by_id']['a']['payment_cents'], 10643)
        self.assertEqual(dec['by_id']['b']['payment_cents'], 25433)
        self.assertEqual(jan['by_id']['b']['payment_cents'], 30755)
        settings['posted'] = {'a': [dict(day='2026-12-24', amount=10643)]}
        refreshed = project(debts, settings)
        self.assertEqual(refreshed['payoffs'], {})
        self.assertEqual(refreshed['schedule'], result['schedule'])
        self.assertEqual(project(debts, dict(settings, start='2027-01'))['posted'], {})

    def test_directed_rollover_is_one_payment_without_increasing_budget(self):
        from hybrid_plan import scheduled_rollover, rollover_plan
        settings = dict(start='2027-01', base=27254, extra=0, overrides={},
                        biweekly_rollovers={'b': dict(first='2027-01-06', cents=2661, source_name='Paid debt')})
        self.assertEqual(scheduled_rollover(settings, 'b', date(2026, 12, 1)), 0)
        self.assertEqual(scheduled_rollover(settings, 'b', date(2027, 3, 1)), 7983)
        first = project([debt('b', 152600, 25433)], settings)['schedule'][0]
        row = first['by_id']['b']
        self.assertEqual((first['shortfall'], row['payment_cents'], row['rollover'], row['added']),
                         (3501, 30755, 5322, 0))
        settings['posted'] = {'b': [dict(day='2027-01-04', amount=30755)]}
        planned = rollover_plan(settings, 'b', date(2027, 1, 1), 25433, None)
        self.assertEqual((planned['remaining'], planned['rollover']), (0, 0))
        self.assertEqual(project([debt('b', 100000, 25433)], settings)['schedule'][0]['payment_cents'], 30755)

    def test_monthly_minimum_after_partial_payment_and_reset(self):
        self.settings['posted']={'b':[dict(day='2026-12-03', amount=550)]}
        self.settings['minimums']={'2026-12':{'b':900}}
        result=project(self.debts,self.settings)
        first,second=result['schedule'][:2]
        b=first['by_id']['b']
        self.assertEqual((b['regular_cents'],b['payment_cents'],b['closing_cents']),(350,900,8650))
        self.assertEqual(first['by_id']['a']['rollover'],100)
        self.assertEqual(second['by_id']['b']['regular_cents'],1000)
        changes=requests_for(7,self.debts,self.settings,result)
        formulas=[c['repeatCell']['cell'].get('userEnteredValue',{}).get('formulaValue','') for c in changes]
        self.assertTrue(any('5.5' in f and '9.0' in f and '$E26' in f for f in formulas))
        self.settings['minimums']['2026-12']['b']=0
        first=project(self.debts,self.settings)['schedule'][0]
        self.assertEqual(first['required'],1550)
        self.assertEqual(first['by_id']['b']['regular_cents'],0)
        self.assertEqual(first['by_id']['b']['rollover'],250)

    def test_minimum_consumes_extra_before_shortfall(self):
        self.settings['overrides']={'2026-12':500}
        self.settings['minimums']={'2026-12':{'b':1400}}
        first=project(self.debts,self.settings)['schedule'][0]
        self.assertEqual(first['extra_to_regular'],400)
        self.assertEqual(first['by_id']['a']['added'],100)
        self.settings['minimums']['2026-12']['b']=1800
        first=project(self.debts,self.settings)['schedule'][0]
        self.assertEqual(first['shortfall'],300)
        self.assertEqual(sum(r['extra_cents'] for r in first['rows']),0)

    def test_rollover_caps_and_overrides(self):
        result = project(self.debts,self.settings)
        a,b,c,d = result['schedule']
        self.assertEqual([a['payment_cents'],b['payment_cents'],c['payment_cents'],d['payment_cents']],
                         [2000,5000,2500,700])
        self.assertEqual(b['by_id']['b']['payment_cents'],4800)
        self.assertEqual(d['unused_cents'],1800)
        self.assertEqual(result['paid_cents'],10200)
        self.assertEqual(result['order'][0]['payoff_month'],2)
        self.assertEqual(b['by_id']['b']['rollover'],800)
        self.assertEqual(b['by_id']['b']['added'],3000)
        self.assertEqual(c['rolled_cents'],1000)
        self.assertEqual(d['rolled_cents'],0)
        self.assertEqual(result['milestones'][0], ('2027-01','a',2))

    def test_zero_extra_still_rolls_over_and_saves_interest(self):
        self.debts[1]['apr_units'] = 120000
        result = project(self.debts, dict(self.settings, extra=0, overrides={}))
        self.assertGreater(result['savings'],0)
        self.assertEqual(result['first_rollover']['period'],'2027-01')
        for m in result['schedule']:
            self.assertEqual(sum(r['added'] for r in m['rows']),0)
            self.assertEqual(m['required']+m['rolled_cents'],m['payment_cents'])
            self.assertEqual(m['payment_cents']+m['unused_cents'],m['budget'])

    def test_variable_minimum_and_snapshot_coverage(self):
        self.settings['posted']={'b':[dict(day='2026-12-03',amount=700),
            dict(day='2026-12-08',amount=200), dict(day='2026-11-30',amount=500)]}
        for balance in (9000,8800,0):
            self.debts[1]['balance_cents']=balance
            first=project(self.debts,self.settings)['schedule'][0]
            self.assertEqual(first['by_id']['b']['closing_cents'],balance)
            self.assertEqual(first['by_id']['b']['posted'],900)
            self.assertEqual(first['by_id']['a']['payment_cents'],1100)
            self.assertEqual(first['payment_cents'],2000)

    def test_biweekly_and_shortfall(self):
        d=self.debts[1]
        d.update(biweekly=1500,due=date(2026,12,23),last=date(2027,2,3))
        self.assertEqual(regular_payment(d,date(2027,1,1)),3000)
        self.assertEqual(regular_payment(d,date(2027,3,1)),0)
        self.assertEqual(project(self.debts,self.settings)['schedule'][0]['shortfall'],500)

    def test_formula_ranges_preserve_styles_and_reserve_later_minimums(self):
        changes=requests_for(7,self.debts,self.settings,project(self.debts,self.settings))
        cells = [c['repeatCell'] for c in changes]
        self.assertTrue(all(c['fields']=='userEnteredValue' for c in cells))
        formulas=[c['cell'].get('userEnteredValue',{}).get('formulaValue','') for c in cells]
        self.assertTrue(any('$M$20' in f and '$I$19' in f and '$E26' in f for f in formulas))
        self.assertTrue(any('G27' in f and 'M26' in f for f in formulas))

    def test_new_slot_requires_unused_template(self):
        from hybrid_sheet import snapshot
        db,sheet=Mock(),Mock()
        db.scalars.return_value=[Mock(debt_id='a',slot=1)]
        sheet.id=7
        sheet.spreadsheet_id='example'
        sheet.get.return_value=[['=1']*13 for _ in range(674)]
        slots=[dict(values=['a',12,10,0],protected=False),
               dict(values=['DEBT TWO','','',''],protected=False)]
        with patch('hybrid_sheet.snowball_slots',return_value=slots):
            data,_,_=snapshot(db,sheet,self.debts)
            self.assertEqual(data['links'],{'a':1})
            for content in [['Custom','','',''],['DEBT TWO',99,'','']]:
                slots[1]['values']=content
                with self.assertRaisesRegex(ValueError,'contains data'):
                    snapshot(db,sheet,self.debts)

    def test_stale_preview_never_writes_or_relinks(self):
        db, sheet = Mock(), Mock()
        with patch('hybrid_sheet.snapshot', return_value=({}, 'changed', [])):
            with self.assertRaisesRegex(ValueError, 'Preview again'):
                publish(db, sheet, self.debts, self.settings, {}, 'old')
        sheet.spreadsheet.batch_update.assert_not_called()
        db.delete.assert_not_called()

    def test_sheet_refresh_filters_date_type_and_name(self):
        with patch('hybrid_sheet.annual_destination') as destination:
            destination.return_value.open.return_value.get.return_value = [
                ['12/01/2026', 'A', '', '$ 8.99', ' DEBT '],
                ['12/02/2026', 'A', '', '$ 4.00', 'BILL'],
                ['12/03/2026', 'Other', '', '$ 7.00', 'DEBT'],
                ['01/02/2027', 'A', '', '$ 8.00', 'DEBT'],
            ]
            result = posted_payments({'BUDGET_CREDENTIALS_FILE':'unused'},date(2026,12,1),self.debts)
        self.assertEqual(result, {'a':[dict(day='2026-12-01',amount=899)]})


class RouteTests(unittest.TestCase):
    setUp=fixtures.DebtTests.setUp
    create=fixtures.DebtTests.create
    balance=fixtures.DebtTests.balance

    token=fixtures.DebtTests.token

    def test_new_debt_updates_plan_and_lab(self):
        def add(name,**options):
            return self.client.post('/debts',data=dict(token=self.token(),name=name,
                debt_type='credit_card',confirm='yes',balance='100',note='Opening',
                balance_date=date.today().isoformat(),next_due_date=date.today().isoformat(),
                minimum_payment='10',apr='0',**options))
        self.assertEqual(add('First',priority_position='1').status_code,303)
        self.assertEqual(add('Second',lab_bill='new').status_code,303)
        with session_scope(self.engine) as db:
            _,s,records,_=load_plan(db,date.today())
            self.assertEqual([d['name'] for d in records],['First','Second'])
            self.assertTrue(records[1]['lab_linked'])
            self.assertEqual(s['base'],2000)
            self.assertEqual(project(records,s)['schedule'][0]['shortfall'],0)
        self.assertEqual(add('Third',priority_position='1',increase_base='no').status_code,303)
        with session_scope(self.engine) as db:
            _,s,records,_=load_plan(db,date.today())
            self.assertEqual(s['base'],2000)
            self.assertEqual(records[0]['name'],'Third')

    def test_save_reload_stale_and_balance_refresh(self):
        d=self.create(apr='0',minimum_payment='10')
        self.balance(d)
        path='/debts/hybrid'
        self.assertEqual(self.client.get(path).status_code,200)
        with self.client.session_transaction() as state:
            token=state['hybrid_token']
        with session_scope(self.engine) as db:
            _,settings,_,version=load_plan(db,date.today())
        data={'token':token,'version':version,'action':'save','base':'10','extra':'2',
              'rank_'+d.id:'1','start':settings['start'],'month_'+settings['start']:'0'}
        self.assertEqual(self.client.post(path,data=data).status_code,303)
        page=self.client.get(path).data
        self.assertIn(b'$90.00',page)
        self.assertIn(b'Monthly rollover',page)
        self.assertIn(b'Projected milestones',page)
        self.assertIn(b'Estimated interest saved',page)
        self.assertEqual(self.client.post(path,data=data).status_code,400)
        self.balance(d,5000)
        self.assertIn(b'$40.00',self.client.get(path).data)

    def test_review_estimate_edit_zero_and_clear(self):
        d=self.create(apr='0',minimum_payment='10')
        self.balance(d)
        path='/debts/hybrid'
        for value,check,expected in [('', 'yes',1000),('12.50','',1250),('0','',0),('','',None)]:
            page=self.client.get(path)
            self.assertIn(b'Monthly minimum payment review',page.data)
            with self.client.session_transaction() as state:
                token=state['hybrid_token']
            with session_scope(self.engine) as db:
                _,settings,_,version=load_plan(db,date.today())
            period=settings['start']
            data={'token':token,'version':version,'action':'save','base':'10','extra':'2',
                  'rank_'+d.id:'1','start':period,'minimum_'+d.id:value,'confirm_'+d.id:check}
            self.assertEqual(self.client.post(path,data=data).status_code,303)
            with session_scope(self.engine) as db:
                _,settings,records,_=load_plan(db,date.today())
                self.assertEqual(settings['minimums'][period].get(d.id),expected)
                self.assertEqual(records[0]['payment_cents'],1000)

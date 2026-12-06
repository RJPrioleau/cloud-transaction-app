from datetime import date, datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from flask import Flask
from sqlalchemy import select, text, inspect
from sqlalchemy.exc import IntegrityError

from database import PROJECT_ROOT, create_database_engine, session_scope, backup_sqlite_database
from account_repository import create_account, record_balance
from debt_models import DebtAccount, DebtBalance
from debt_repository import (create_debt, record_debt_balance, debt_history,
    latest_debt_balances, parse_apr, inventory_fields)
from debt_routes import debts
from bill_funding_lab import funding_plan
from bill_funding_models import BillSetAside, SentBillPayment
from bill_models import BillOccurrence
from bill_repository import create_bill
from debt_bill_repository import save_debt_bill_link
from funding_checklist import checklist
from import_models import ImportMovement
from income_repository import create_income_source, create_official_pay_date
from monthly_bill_repository import enable_monthly_bill
from paycheck_preview import paycheck_preview
from subscription_repository import outgoing_forecast


class DebtTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = Config(str(PROJECT_ROOT / 'alembic.ini'))
        self.url = 'sqlite:///' + str(self.root / 'debts.sqlite3')
        self.config.attributes['database_url'] = self.url
        command.upgrade(self.config, 'head')
        self.engine = create_database_engine(self.url)
        self.addCleanup(self.engine.dispose)
        app = Flask(__name__, template_folder=str(PROJECT_ROOT / 'templates'))
        app.config.update(TESTING=True, SECRET_KEY='synthetic', DATABASE_URL=self.url)
        app.add_url_rule('/', endpoint='home', view_func=lambda: 'Home')
        app.register_blueprint(debts)
        self.client = app.test_client()

    def create(self, **values):
        with session_scope(self.engine) as db:
            return create_debt(db, dict(name='Example debt', debt_type='credit_card', **values))

    def balance(self, debt, cents=10000, day=None, **options):
        with session_scope(self.engine) as db:
            return record_debt_balance(db, debt.id, cents, day or date.today(), 'Statement / correction', **options)

    def token(self, path='/debts'):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as state:
            return state['debt_token_' + (path.split('/')[-1] if path != '/debts' else 'create')]

    def test_blank_fields_remain_unknown_and_assets_are_separate(self):
        debt = self.create()
        with session_scope(self.engine) as db:
            self.assertIsNone(debt.apr_units)
            self.assertIsNone(debt.minimum_payment_cents)
            self.assertIsNone(debt.next_due_date)
            self.assertIsNone(debt.promotional_apr_units)
            self.assertIsNone(debt.original_amount_cents)
            self.assertIsNone(debt.remaining_term_months)
            self.assertFalse(debt.new_purchases_expected)
            self.assertEqual(latest_debt_balances(db), {})
            self.assertEqual(db.execute(text('SELECT count(*) FROM account_balances')).scalar(), 0)
        self.assertIn(b'Unknown', self.client.get('/debts/' + debt.id).data)

    def test_all_fields_round_trip_without_apr_or_currency_rounding(self):
        debt = self.create(apr='12.3456', minimum_payment='25.01', next_due_date='2027-02-03',
            original_amount='900.99', remaining_term_months='24', promotional_apr='0',
            promotional_expiration='2027-01-31', prepayment_notes='Check agreement',
            interest_method='Daily balance; method not yet verified', new_purchases_expected='yes')
        with session_scope(self.engine) as db:
            saved = db.get(DebtAccount, debt.id)
            self.assertEqual(saved.apr_units, 123456)
            self.assertEqual(saved.minimum_payment_cents, 2501)
            self.assertEqual(saved.original_amount_cents, 90099)
            self.assertEqual(saved.remaining_term_months, 24)
            self.assertEqual(saved.promotional_apr_units, 0)
            self.assertEqual(saved.promotional_expiration, date(2027, 1, 31))
            self.assertEqual(saved.next_due_date, date(2027, 2, 3))
            self.assertEqual(saved.prepayment_notes, 'Check agreement')
            self.assertTrue(saved.new_purchases_expected)
        self.assertIn(b'12.3456%', self.client.get('/debts/' + debt.id).data)

    def test_explicit_zero_and_paid_off_status_are_not_inferred(self):
        debt = self.create(apr='0', minimum_payment='0', original_amount='0', remaining_term_months='0', status='paid_off')
        self.balance(debt, 0)
        other = self.create()
        self.balance(other, 0)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(DebtAccount, debt.id).status, 'paid_off')
            self.assertEqual(db.get(DebtAccount, other.id).status, 'active')
            self.assertEqual(latest_debt_balances(db)[debt.id].amount_cents, 0)
        self.assertIn(b'$0.00', self.client.get('/debts/' + debt.id).data)

    def test_debt_details_show_cleared_payment_history_with_fees_and_lender_balance(self):
        debt = self.create()
        self.balance(debt, 123456)
        older, newer = date(2026, 10, 7), date(2026, 11, 14)
        with session_scope(self.engine) as db:
            account = create_account(db, "Example payment account")
            bill = create_bill(db, "Earlier loan bill", 20000, older, 3, payment_account_id=account.id)
            schedule = enable_monthly_bill(db, bill, 20000, confirmed=True)
            save_debt_bill_link(db, debt.id, schedule.id, 20000, expected_revision=0,
                                request_key="history-link", note="Loan payment", confirmed=True)
            scheduled_key = f"monthly:{schedule.id}:{newer.replace(day=1)}"
            for name, key, posted, amount, fee, occurrence_id in (
                ("Earlier loan payment", f"bill:{bill.id}", older, 20000, 0, bill.id),
                ("Later loan payment", scheduled_key, newer, 22500, 500, None),
                ("Unrelated cleared payment", "bill:unrelated", newer, 10500, 0, None),
            ):
                movement = ImportMovement(kind="transaction", movement_date=posted, amount_cents=-amount,
                                          account_id=account.id)
                db.add(movement)
                db.flush()
                db.add(SentBillPayment(bill_key=key, active_key=key, occurrence_id=occurrence_id, bill_name=name,
                                       account_id=account.id, amount_cents=amount, fee_cents=fee, sent_date=posted,
                                       cleared_at=datetime.combine(posted, datetime.min.time()),
                                       cleared_movement_id=movement.id))
            pending_key = f"monthly:{schedule.id}:2026-12-01"
            db.add(SentBillPayment(bill_key=pending_key, active_key=pending_key, bill_name="Pending loan payment",
                                   account_id=account.id, amount_cents=20000, sent_date=newer))
        page = self.client.get("/debts/" + debt.id)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Latest recorded outstanding balance: $1234.56", page.data)
        self.assertIn("Posted 2026-11-14 · $220.00 toward debt · $5.00 fee".encode(), page.data)
        self.assertLess(page.data.index(b"Later loan payment"), page.data.index(b"Earlier loan payment"))
        self.assertNotIn(b"Unrelated cleared payment", page.data)
        self.assertNotIn(b"Pending loan payment", page.data)

    def test_confirmed_payoff_stops_linked_planning_and_preserves_existing_records(self):
        today = date.today()
        debt = self.create()
        initial = self.balance(debt)
        with session_scope(self.engine) as db:
            account = create_account(db, 'Example checking')
            payroll = create_income_source(db, 'Paycheck')
            payroll.expected_net_cents = 100000
            for offset in (0, 14, 28):
                create_official_pay_date(db, payroll.id, today + timedelta(days=offset))
            bill = create_bill(db, 'Example loan bill', 10000, today + timedelta(days=1), 0,
                               payment_account_id=account.id)
            schedule = enable_monthly_bill(db, bill, 10000, confirmed=True)
            save_debt_bill_link(db, debt.id, schedule.id, 10000, expected_revision=0,
                                request_key='test-link', note='Lender payment', confirmed=True)
            key = f'monthly:{schedule.id}:{bill.bill_month}'
            db.add(BillSetAside(bill_key=key, bill_name=bill.name, account_id=account.id,
                               amount_cents=10000, kept_cents=10000))
            db.add(SentBillPayment(bill_key=key, active_key=key, occurrence_id=bill.id, bill_name=bill.name,
                                   account_id=account.id, amount_cents=10000, sent_date=today))
            self.assertTrue(checklist(db, today)['rows'])
        path = '/debts/' + debt.id
        token = self.token(path)
        self.assertIn(b'Mark paid off', self.client.get(path).data)
        form = dict(token=token, confirm='yes', previous=initial.id,
                    balance_date=str(today), note='Final lender statement')
        self.assertEqual(self.client.post(path, data=dict(form, balance='1', mark_paid_off='yes')).status_code, 400)
        self.assertEqual(self.client.post(path, data=dict(
            form, balance='0', mark_paid_off='yes', balance_date=str(today - timedelta(days=1)))).status_code, 400)
        self.assertEqual(self.client.post(path, data=dict(form, balance='0', mark_paid_off='yes')).status_code, 303)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(DebtAccount, debt.id).status, 'paid_off')
            self.assertEqual([(row.amount_cents, row.note) for row in debt_history(db, debt.id)],
                             [(0, 'Final lender statement'), (10000, 'Statement / correction')])
            self.assertEqual(checklist(db, today)['rows'], [])
            self.assertEqual(outgoing_forecast(db, today, 90)['rows'], [])
            self.assertEqual(paycheck_preview(db, today)['gaps'], [])
            plan = funding_plan(db, 'current', '', today)
            self.assertEqual(plan['groups'], {})
            self.assertEqual([row.bill_key for row in plan['pending']], [key])
            self.assertEqual([row.bill_key for row in plan['active']], [key])
            saved = list(db.scalars(select(BillOccurrence)))
            self.assertEqual([row.id for row in saved], [bill.id])
            self.assertEqual((saved[0].amount_cents, saved[0].funding_needed_cents), (10000, 0))

    def test_all_debt_types_and_card_assumptions_are_independent(self):
        for kind in ('credit_card', 'vehicle_loan', 'personal_loan', 'other_installment', 'other_revolving'):
            fields = inventory_fields(dict(name='Test', debt_type=kind, new_purchases_expected='yes'))
            with session_scope(self.engine) as db:
                debt = create_debt(db, dict(name='Test', debt_type=kind, new_purchases_expected='yes'))
                self.assertEqual(debt.new_purchases_expected, True if kind == 'credit_card' else None)
            self.assertEqual(fields['debt_type'], kind)
        self.assertIsNone(self.create(new_purchases_expected='unknown').new_purchases_expected)

    def test_invalid_inventory_fields_are_rejected(self):
        for changes in ({'name':''}, {'name':'x'*201}, {'debt_type':'asset'}, {'status':'deleted'},
                {'apr':'-1'}, {'apr':'NaN'}, {'apr':'1.23456'}, {'apr':'9'*21},
                {'minimum_payment':'-1'}, {'minimum_payment':'0.001'}, {'original_amount':'9'*24},
                {'remaining_term_months':'1.5'}, {'remaining_term_months':'-1'},
                {'next_due_date':'2027-02-30'}, {'promotional_expiration':'bad'},
                {'promotional_apr':'-1'}, {'prepayment_notes':'x'*2001},
                {'interest_method':'x'*201}, {'new_purchases_expected':'maybe'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                inventory_fields(dict(dict(name='Example', debt_type='credit_card'), **changes))

    def test_same_date_correction_preserves_chain_and_original_values(self):
        debt = self.create()
        first = self.balance(debt, 10000)
        second = self.balance(debt, 9000)
        third = self.balance(debt, 8500)
        with session_scope(self.engine) as db:
            history = debt_history(db, debt.id)
            self.assertEqual([r.amount_cents for r in history], [8500, 9000, 10000])
            self.assertEqual([r.supersedes_id for r in history], [second.id, first.id, None])
            self.assertTrue(all(r.created_at and r.note for r in history))
            self.assertEqual(latest_debt_balances(db)[debt.id].id, third.id)

    def test_backdated_entries_do_not_replace_newer_balance(self):
        debt = self.create()
        current = self.balance(debt)
        old_date = date.today() - timedelta(days=30)
        old = self.balance(debt, 20000, old_date)
        corrected = self.balance(debt, 19000, old_date)
        with session_scope(self.engine) as db:
            self.assertEqual(latest_debt_balances(db)[debt.id].id, current.id)
            self.assertEqual(db.get(DebtBalance, corrected.id).supersedes_id, old.id)

    def test_invalid_balance_fails_without_entries(self):
        debt = self.create()
        for amount, day, note in ((-1,date.today(),'Test'), (True,date.today(),'Test'),
                (1.1,date.today(),'Test'), (2**63,date.today(),'Test'),
                (1,date.today()+timedelta(days=1),'Test'), (1,None,'Test'),
                (1,date.today(),''), (1,date.today(),'x'*501)):
            with self.subTest(amount=amount, day=day), self.assertRaises(ValueError):
                with session_scope(self.engine) as db:
                    record_debt_balance(db, debt.id, amount, day, note)
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                record_debt_balance(db, 'missing', 1, date.today(), 'Test')
        with session_scope(self.engine) as db:
            self.assertEqual(debt_history(db, debt.id), [])

    def test_stale_balance_and_duplicate_request_keys_are_rejected(self):
        debt = self.create()
        first = self.balance(debt)
        self.balance(debt, 9000, request_key='unique')
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.balance(debt, check_version=True, expected_version=first.id)
        with self.assertRaises(IntegrityError):
            self.balance(debt, request_key='unique')
        with session_scope(self.engine) as db:
            self.assertEqual(len(debt_history(db,debt.id)), 2)

    def test_create_route_confirmation_replay_and_atomic_opening_balance(self):
        fields = dict(token=self.token(), name='New card', debt_type='credit_card', confirm='yes',
            balance='100.01', balance_date=date.today().isoformat(), note='Opening statement')
        self.assertEqual(self.client.post('/debts', data=dict(fields, confirm='')).status_code, 400)
        self.assertEqual(self.client.post('/debts', data=dict(fields, balance_date='bad')).status_code, 400)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(DebtAccount))), [])
        response = self.client.post('/debts', data=fields)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.post('/debts', data=fields).status_code, 400)
        self.assertIn(b'$100.01', self.client.get(response.location).data)

    def test_creation_with_unknown_balance_and_bad_token_does_not_write(self):
        fields = dict(token=self.token(), name='Unknown loan', debt_type='vehicle_loan', confirm='yes')
        self.assertEqual(self.client.post('/debts', data=dict(fields,token='bad')).status_code,400)
        response = self.client.post('/debts', data=fields)
        self.assertEqual(response.status_code,303)
        with session_scope(self.engine) as db:
            self.assertEqual(latest_debt_balances(db),{})
        self.assertIn(b'Outstanding balance is unknown',self.client.get(response.location).data)

    def test_detail_route_correction_staleness_replay_and_escaping(self):
        debt = self.create(prepayment_notes='<script>bad</script>')
        first = self.balance(debt)
        path = '/debts/' + debt.id
        fields = dict(token=self.token(path), balance='80.00', balance_date=date.today().isoformat(),
            note='<b>Corrected statement</b>', previous=str(first.id), confirm='yes')
        self.balance(debt, 9000)
        self.assertEqual(self.client.post(path,data=fields).status_code,400)
        with session_scope(self.engine) as db:
            fields['previous'] = str(latest_debt_balances(db)[debt.id].id)
        response = self.client.post(path,data=fields)
        self.assertEqual(response.status_code,303)
        self.assertEqual(self.client.post(path,data=fields).status_code,400)
        page = self.client.get(path).data
        self.assertIn(b'&lt;script&gt;',page)
        self.assertIn(b'&lt;b&gt;Corrected statement',page)
        self.assertIn(b'corrects entry',page)
        self.assertEqual(self.client.get('/debts/missing').status_code,404)

    def test_failure_after_balance_write_rolls_back_debt_and_balance(self):
        def fail(*args,**kwargs):
            record_debt_balance(*args,**kwargs)
            raise RuntimeError('Synthetic failure')
        fields = dict(token=self.token(),name='Example',debt_type='credit_card',confirm='yes',
            balance='10',balance_date=date.today().isoformat(),note='Statement')
        with patch('debt_routes.record_debt_balance',side_effect=fail), self.assertRaises(RuntimeError):
            self.client.post('/debts',data=fields)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(DebtAccount))),[])
            self.assertEqual(list(db.scalars(select(DebtBalance))),[])

    def test_migration_preserves_every_existing_table_and_repeat_upgrade(self):
        command.downgrade(self.config,'0013_statement_balances')
        with session_scope(self.engine) as db:
            account = create_account(db,'Synthetic asset')
            record_balance(db,account,12345,date.today())
        def read():
            with self.engine.connect() as conn:
                names = inspect(conn).get_table_names()
                return {name:conn.execute(text('SELECT * FROM "'+name+'"')).all()
                    for name in names if name != 'alembic_version'}
        before = read()
        command.upgrade(self.config,'head')
        command.upgrade(self.config,'head')
        after = read()
        for name,rows in before.items():
            self.assertEqual(after[name],rows)
        self.assertEqual(after['debt_accounts'],[])
        self.assertEqual(after['debt_balances'],[])

    def test_constraints_foreign_keys_and_creation_replay(self):
        with session_scope(self.engine) as db:
            create_debt(db,dict(name='Test',debt_type='credit_card'),request_key='once')
        with self.assertRaises(IntegrityError):
            with session_scope(self.engine) as db:
                create_debt(db,dict(name='Test',debt_type='credit_card'),request_key='once')
        for fields in (dict(debt_id='missing',amount_cents=1,note='Test'),
                       dict(debt_id='missing',amount_cents=-1,note='Test')):
            with self.assertRaises(IntegrityError):
                with session_scope(self.engine) as db:
                    db.add(DebtBalance(**fields,balance_date=date.today(),request_key=str(uuid4())))
                    db.flush()

    def test_backup_restore_and_populated_downgrade_protection(self):
        debt = self.create()
        first = self.balance(debt)
        self.balance(debt,9000)
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config,'0013_statement_balances')
        path = self.root/'backup.sqlite3'
        backup_sqlite_database(self.engine,path)
        restored = create_database_engine('sqlite:///'+str(path))
        try:
            with session_scope(restored) as db:
                self.assertEqual(db.get(DebtAccount,debt.id).name,'Example debt')
                history = debt_history(db,debt.id)
                self.assertEqual(history[0].supersedes_id,first.id)
                self.assertEqual([r.amount_cents for r in history],[9000,10000])
                self.assertEqual(db.execute(text('PRAGMA integrity_check')).scalar(),'ok')
                self.assertEqual(db.execute(text('PRAGMA foreign_key_check')).all(),[])
        finally:
            restored.dispose()

    def test_apr_parser_distinguishes_unknown_and_zero(self):
        self.assertIsNone(parse_apr(''))
        self.assertEqual(parse_apr('0'),0)
        self.assertEqual(parse_apr('19.9999'),199999)

    def test_database_rejects_invalid_debt_facts_and_keeps_valid_debt(self):
        debt = self.create()
        for column,value in (('apr_units',-1), ('minimum_payment_cents',-1),
                ('promotional_apr_units',-1), ('remaining_term_months',-1),
                ('original_amount_cents',-1), ('name',' '), ('debt_type','asset'), ('status','deleted')):
            with self.subTest(column=column), self.assertRaises(IntegrityError):
                with session_scope(self.engine) as db:
                    db.execute(text('UPDATE debt_accounts SET '+column+'=:value WHERE id=:id'),
                        dict(value=value,id=debt.id))
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(DebtAccount,debt.id).name,'Example debt')

    def test_known_opening_balance_requires_reason_and_preserves_form_values(self):
        fields = dict(token=self.token(),name='Known loan',debt_type='vehicle_loan',confirm='yes',
            balance='10.00',balance_date=date.today().isoformat())
        response = self.client.post('/debts',data=fields)
        self.assertEqual(response.status_code,400)
        self.assertIn(b'Known loan',response.data)
        self.assertIn(b'correction reason',response.data)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(DebtAccount))),[])

    def test_missing_schema_returns_unavailable_without_creating_debt_tables(self):
        command.downgrade(self.config,'0013_statement_balances')
        self.assertEqual(self.client.get('/debts').status_code,503)
        self.assertNotIn('debt_accounts',inspect(self.engine).get_table_names())


if __name__ == '__main__':
    unittest.main()

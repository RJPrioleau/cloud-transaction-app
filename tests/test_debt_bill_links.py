from datetime import date, timedelta
from uuid import uuid4
import unittest
from unittest.mock import patch

from alembic import command
from sqlalchemy import select, text, inspect
from sqlalchemy.exc import IntegrityError

import tests.test_account_balances as account_tests
from database import session_scope, backup_sqlite_database, create_database_engine
from debt_models import DebtAccount, DebtBillLink, DebtBillChange
from debt_repository import create_debt
from debt_routes import debts
from debt_bill_repository import save_debt_bill_link
from bill_models import BillOccurrence, BillSchedule
from bill_repository import create_bill
from monthly_bill_repository import enable_monthly_bill, confirm_month_amount, materialize_monthly_bills
from subscription_repository import outgoing_forecast


class DebtBillTests(unittest.TestCase):
    def setUp(self):
        account_tests.AccountBalanceTests.setUp(self)
        self.client.application.register_blueprint(debts)
        self.day = date.today() + timedelta(days=35)
        with session_scope(self.engine) as db:
            self.debt = create_debt(db, dict(name='Example loan', debt_type='vehicle_loan', minimum_payment='100'))
            self.bill = create_bill(db, 'Existing bill', 15000, self.day)
            self.schedule = enable_monthly_bill(db, self.bill, 15000, confirmed=True)

    def save(self, **changes):
        with session_scope(self.engine) as db:
            current = db.scalar(select(DebtBillLink).where(DebtBillLink.debt_id == self.debt.id))
            fields = dict(expected_revision=current.revision if current else 0,
                request_key=str(uuid4()), note='Confirmed regular payment', confirmed=True)
            fields.update(changes)
            return save_debt_bill_link(db, self.debt.id, self.schedule.id, 10000, **fields)

    def test_link_updates_future_unconfirmed_only_and_never_changes_debt_facts(self):
        with session_scope(self.engine) as db:
            old = create_bill(db, 'Older charge', 17000, date.today()-timedelta(days=1))
            old.bill_schedule_id, old.bill_month = self.schedule.id, old.due_date.replace(day=1)
            debt_before = db.execute(text('SELECT * FROM debt_accounts')).all()
        self.save()
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(BillOccurrence,self.bill.id).amount_cents,10000)
            self.assertEqual(db.get(BillOccurrence,old.id).amount_cents,17000)
            self.assertEqual(db.execute(text('SELECT * FROM debt_accounts')).all(),debt_before)
            self.assertEqual(db.get(BillSchedule,self.schedule.id).starting_estimate_cents,15000)
            self.assertEqual(len(list(db.scalars(select(BillOccurrence)))),2)

    def test_confirmed_zero_does_not_reduce_plan_or_create_extra_obligation(self):
        self.save()
        with session_scope(self.engine) as db:
            schedule = db.get(BillSchedule,self.schedule.id)
            charge = confirm_month_amount(db,schedule,self.day.replace(day=1),0,confirmed=True)
            self.assertEqual(charge.amount_cents,0)
            result = outgoing_forecast(db,date.today(),100)
            self.assertEqual(result['total'],len(result['rows'])*10000)
            self.assertEqual(db.get(DebtBillLink,charge.debt_plan.id).baseline_cents,10000)
            self.assertEqual(charge.funding_needed_cents,10000)
        page = self.client.get('/income/forecast?days=100')
        self.assertEqual(page.status_code,200)
        self.assertIn(b'Regular debt payment baseline',page.data)

    def test_link_preserves_confirmed_future_amount_and_today_amount(self):
        with session_scope(self.engine) as db:
            schedule = db.get(BillSchedule,self.schedule.id)
            charge = confirm_month_amount(db,schedule,self.day.replace(day=1),7000,confirmed=True)
            timestamp=charge.amount_confirmed_at
            today = create_bill(db,'Today',18000,date.today())
            # A separate month avoids collisions when today's and the original are adjacent.
            today.bill_schedule_id=self.schedule.id
            today.bill_month=date(2000,1,1)
        self.save()
        with session_scope(self.engine) as db:
            saved=db.get(BillOccurrence,charge.id)
            self.assertEqual((saved.amount_cents,saved.amount_confirmed_at),(7000,timestamp))
            self.assertEqual(saved.funding_needed_cents,10000)
            self.assertEqual(db.get(BillOccurrence,today.id).amount_cents,18000)

    def test_debt_minimum_and_confirmed_history_do_not_change_baseline(self):
        self.save()
        with session_scope(self.engine) as db:
            db.get(DebtAccount,self.debt.id).minimum_payment_cents=0
            schedule=db.get(BillSchedule,self.schedule.id)
            confirm_month_amount(db,schedule,self.day.replace(day=1),1000,confirmed=True)
            materialize_monthly_bills(db,self.day+timedelta(days=32),100)
            rows=list(db.scalars(select(BillOccurrence).where(BillOccurrence.amount_confirmed_at.is_(None))))
            self.assertTrue(rows)
            self.assertTrue(all(r.amount_cents==10000 for r in rows))
            self.assertEqual(db.scalar(select(DebtBillLink)).baseline_cents,10000)

    def test_explicit_baseline_change_has_audit_history(self):
        link=self.save()
        with session_scope(self.engine) as db:
            save_debt_bill_link(db,self.debt.id,self.schedule.id,12000,expected_revision=1,
                request_key='update',note='Explicit change',confirmed=True)
        with session_scope(self.engine) as db:
            saved=db.get(DebtBillLink,link.id)
            self.assertEqual((saved.baseline_cents,saved.revision),(12000,2))
            changes=list(db.scalars(select(DebtBillChange).order_by(DebtBillChange.id)))
            self.assertEqual([(c.before_cents,c.after_cents) for c in changes],[(None,10000),(10000,12000)])

    def test_stale_replay_invalid_and_missing_confirmation_leave_no_link(self):
        for fields in (dict(confirmed=False),dict(expected_revision=1),dict(note=''),dict(request_key='')):
            with self.subTest(fields=fields),self.assertRaises(ValueError):
                self.save(**fields)
        self.save(request_key='once')
        with self.assertRaises(ValueError):
            self.save(expected_revision=0)
        with self.assertRaises(ValueError):
            self.save(request_key='once')
        with session_scope(self.engine) as db:
            self.assertEqual(len(list(db.scalars(select(DebtBillChange)))),1)

    def test_same_bill_cannot_link_to_two_debts_and_no_relink(self):
        self.save()
        with session_scope(self.engine) as db:
            other=create_debt(db,dict(name='Other',debt_type='personal_loan'))
            bill=create_bill(db,'Other bill',3000,self.day)
            schedule=enable_monthly_bill(db,bill,3000,confirmed=True)
        for debt_id,schedule_id in ((other.id,self.schedule.id),(self.debt.id,schedule.id)):
            with self.assertRaises(ValueError):
                with session_scope(self.engine) as db:
                    save_debt_bill_link(db,debt_id,schedule_id,10000,expected_revision=0 if debt_id==other.id else 1,
                        request_key=str(uuid4()),note='Test',confirmed=True)

    def test_invalid_amount_unknown_and_missing_identity(self):
        for amount in (None,-1,True,1.1,2**63):
            with self.assertRaises(ValueError):
                with session_scope(self.engine) as db:
                    save_debt_bill_link(db,self.debt.id,self.schedule.id,amount,expected_revision=0,
                        request_key='test',note='Test',confirmed=True)
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                save_debt_bill_link(db,self.debt.id,'missing',10000,expected_revision=0,
                    request_key='test',note='Test',confirmed=True)

    def test_failure_during_refresh_rolls_back_link_audit_and_bill(self):
        with patch('debt_bill_repository.refresh_estimates',side_effect=RuntimeError('Synthetic failure')):
            with self.assertRaises(RuntimeError):
                self.save()
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(DebtBillLink))),[])
            self.assertEqual(list(db.scalars(select(DebtBillChange))),[])
            self.assertEqual(db.get(BillOccurrence,self.bill.id).amount_cents,15000)

    def test_route_confirmation_tokens_stale_forms_and_escaped_history(self):
        path='/debts/'+self.debt.id+'/bill'
        self.assertEqual(self.client.get(path).status_code,200)
        with self.client.session_transaction() as state:
            token=state['debt_bill_token_'+self.debt.id]
        fields=dict(token=token,schedule_id=self.schedule.id,baseline='100',revision='0',note='<script>source</script>',confirm='yes')
        self.assertEqual(self.client.post(path,data=dict(fields,confirm='')).status_code,400)
        self.assertEqual(self.client.post(path,data=fields).status_code,303)
        self.assertEqual(self.client.post(path,data=fields).status_code,400)
        self.assertIn(b'&lt;script&gt;',self.client.get(path).data)
        self.assertEqual(self.client.get('/debts/missing/bill').status_code,404)

    def test_migration_preserves_existing_tables(self):
        command.downgrade(self.config,'0014_debt_inventory')
        with self.engine.connect() as conn:
            inspector = inspect(conn)
            original_columns = {
                table: ", ".join(f'"{column["name"]}"' for column in inspector.get_columns(table))
                for table in inspector.get_table_names() if table != 'alembic_version'
            }
        def snapshot():
            with self.engine.connect() as conn:
                return {name: conn.execute(text(f'SELECT {columns} FROM "{name}"')).all()
                        for name, columns in original_columns.items()}
        before=snapshot()
        command.upgrade(self.config,'head')
        after=snapshot()
        for name,rows in before.items():
            self.assertEqual(after[name],rows)
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM debt_bill_links')), 0)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM debt_bill_changes')), 0)

    def test_backup_and_guarded_downgrade(self):
        self.save()
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config,'0014_debt_inventory')
        path=self.root/'link-backup.sqlite3'
        backup_sqlite_database(self.engine,path)
        restored=create_database_engine('sqlite:///'+str(path))
        try:
            with session_scope(restored) as db:
                self.assertEqual(db.scalar(select(DebtBillLink)).baseline_cents,10000)
                self.assertEqual(db.scalar(select(DebtBillChange)).after_cents,10000)
        finally:
            restored.dispose()

    def test_database_unique_and_nonnegative_constraints(self):
        self.save()
        with self.assertRaises(IntegrityError):
            with session_scope(self.engine) as db:
                db.add(DebtBillLink(debt_id=self.debt.id,bill_schedule_id=self.schedule.id,baseline_cents=10000))
                db.flush()
        with self.assertRaises(IntegrityError):
            with session_scope(self.engine) as db:
                db.execute(text('UPDATE debt_bill_links SET baseline_cents=-1'))

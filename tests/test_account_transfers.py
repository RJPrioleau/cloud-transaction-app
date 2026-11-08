from datetime import date, timedelta
import unittest
from unittest.mock import patch

from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

import tests.test_account_balances as balance_tests
from account_models import PaymentAccount, AccountTransfer, AccountBalance
from account_repository import (create_account, change_funding_policy, record_balance,
                                latest_balances, balance_history, funding_overview, rename_account)
from database import session_scope, backup_sqlite_database, create_database_engine
from transfer_repository import record_transfer


class AccountTransferTests(unittest.TestCase):
    def setUp(self):
        balance_tests.AccountBalanceTests.setUp(self)
        with session_scope(self.engine) as db:
            source = db.get(PaymentAccount, self.account.id)
            change_funding_policy(db, source, 'available', confirmed=True)
            self.vault = create_account(db, 'Synthetic savings vault', 'vault', 'Savings')
            self.source_balance = record_balance(db, source, 10000, date.today())
            self.destination_balance = record_balance(db, self.vault, 2000, date.today())

    def move(self, **changes):
        fields = dict(source_id=self.account.id, destination_id=self.vault.id, amount_cents=2500,
                      transfer_date=date.today(), request_key='a'*64,
                      source_balance_id=self.source_balance.id,
                      destination_balance_id=self.destination_balance.id, confirmed=True)
        fields.update(changes)
        with session_scope(self.engine) as db:
            return record_transfer(db, **fields)

    def form_data(self):
        self.client.get('/accounts/transfers')
        with self.client.session_transaction() as cookie:
            token = cookie['transfer_form_token']
        return dict(token=token, source_id=self.account.id, destination_id=self.vault.id,
                    amount='25.00', transfer_date=date.today().isoformat(), confirm_transfer='yes',
                    **{'balance_version_'+self.account.id: str(self.source_balance.id),
                       'balance_version_'+self.vault.id: str(self.destination_balance.id)})

    def test_atomic_paired_snapshots_conserve_money_and_move_funding_classification(self):
        move = self.move()
        with session_scope(self.engine) as db:
            balances = latest_balances(db)
            self.assertEqual((balances[self.account.id].amount_cents, balances[self.vault.id].amount_cents), (7500, 4500))
            self.assertEqual((move.source_before_id, move.destination_before_id),
                             (self.source_balance.id, self.destination_balance.id))
            self.assertEqual((move.source_after_id, move.destination_after_id),
                             (balances[self.account.id].id, balances[self.vault.id].id))
            accounts = list(db.scalars(select(PaymentAccount)))
            overview = funding_overview(accounts, balances)
            self.assertEqual((overview['recorded'], overview['available'], overview['protected']), (12000, 7500, 4500))

    def test_later_balance_correction_never_reapplies_transfer(self):
        self.move()
        with session_scope(self.engine) as db:
            record_balance(db, self.account, 7000, date.today(), 'Confirmed later balance')
            self.assertEqual(latest_balances(db)[self.account.id].amount_cents, 7000)
            self.assertEqual(len(list(db.scalars(select(AccountTransfer)))), 1)
            self.assertEqual(latest_balances(db)[self.vault.id].amount_cents, 4500)

    def test_request_replay_and_stale_starting_balances_do_not_change_money(self):
        self.move()
        for fields in ({}, {'request_key':'b'*64}):
            with self.assertRaises(ValueError):
                self.move(**fields)
        with session_scope(self.engine) as db:
            self.assertEqual(len(balance_history(db, self.account.id)), 2)
            self.assertEqual(len(list(db.scalars(select(AccountTransfer)))), 1)

    def test_protected_source_requires_override_and_retains_protection(self):
        fields = dict(source_id=self.vault.id, destination_id=self.account.id, amount_cents=1000,
                      source_balance_id=self.destination_balance.id, destination_balance_id=self.source_balance.id)
        with self.assertRaises(ValueError):
            self.move(**fields)
        move = self.move(**fields, override_protection=True)
        self.assertTrue(move.protection_overridden)
        self.assertEqual(move.source_purpose, 'Savings')
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(PaymentAccount, self.vault.id).funding_policy, 'protected')

    def test_unknown_unreviewed_and_insufficient_sources_are_rejected(self):
        with session_scope(self.engine) as db:
            unknown = create_account(db, 'Unknown')
        for fields in ({'destination_id': unknown.id}, {'amount_cents': 10001}):
            with self.assertRaises(ValueError):
                self.move(**fields)
        with session_scope(self.engine) as db:
            source = db.get(PaymentAccount, self.account.id)
            change_funding_policy(db, source, 'unreviewed', confirmed=True)
        with self.assertRaises(ValueError):
            self.move()

    def test_invalid_amount_date_confirmation_and_destination_overflow(self):
        for fields in ({'amount_cents':0}, {'amount_cents':-1}, {'amount_cents':True},
                       {'amount_cents':1.5}, {'source_id':self.vault.id}, {'confirmed':False},
                       {'transfer_date':date.today()+timedelta(days=1)},
                       {'transfer_date':date.today()-timedelta(days=1)}, {'note':'x'*201}):
            with self.assertRaises(ValueError):
                self.move(**fields)
        with session_scope(self.engine) as db:
            balance = record_balance(db, self.vault, 9223372036854775807, date.today())
        with self.assertRaises(ValueError):
            self.move(destination_balance_id=balance.id)

    def test_failure_between_balance_writes_rolls_back_both_sides(self):
        calls = []
        def interrupted(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('Synthetic destination write failure')
            return record_balance(*args, **kwargs)
        with patch('transfer_repository.record_balance', side_effect=interrupted):
            with self.assertRaises(RuntimeError):
                self.move()
        with session_scope(self.engine) as db:
            self.assertEqual(len(list(db.scalars(select(AccountTransfer)))), 0)
            self.assertEqual(len(list(db.scalars(select(AccountBalance)))), 2)
            self.assertEqual(latest_balances(db)[self.account.id].amount_cents, 10000)

    def test_route_csrf_replay_rename_history_and_escaping(self):
        self.assertEqual(self.client.post('/accounts/transfers', data={}).status_code, 400)
        fields = self.form_data()
        fields['note'] = '<Move>'
        self.assertEqual(self.client.post('/accounts/transfers', data=fields).status_code, 303)
        self.assertEqual(self.client.post('/accounts/transfers', data=fields).status_code, 400)
        with session_scope(self.engine) as db:
            rename_account(db, db.get(PaymentAccount, self.vault.id), '<Renamed vault>')
        html = self.client.get('/accounts/transfers')
        self.assertEqual(html.status_code, 200)
        self.assertIn(b'&lt;Move&gt;', html.data)
        self.assertIn(b'&lt;Renamed vault&gt;', html.data)
        self.assertIn(b'Record a completed transfer', self.client.get('/accounts').data)

    def test_stale_form_is_rejected_and_requires_fresh_confirmation(self):
        fields = self.form_data()
        with session_scope(self.engine) as db:
            record_balance(db, self.account, 9000, date.today())
        response = self.client.post('/accounts/transfers', data=fields)
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'Starting balances changed', response.data)
        self.assertNotIn(b'name="confirm_transfer" value="yes" required checked', response.data)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(AccountTransfer))), [])

    def test_backup_restores_transfer_links_and_guarded_downgrade(self):
        move = self.move()
        path = self.root / 'transfer-backup.sqlite3'
        backup_sqlite_database(self.engine, path)
        restored = create_database_engine('sqlite:///'+str(path))
        try:
            with session_scope(restored) as db:
                saved = db.get(AccountTransfer, move.id)
                self.assertEqual(db.get(AccountBalance, saved.source_after_id).amount_cents, 7500)
                self.assertEqual(db.get(AccountBalance, saved.destination_after_id).amount_cents, 4500)
            with restored.connect() as conn:
                self.assertEqual(conn.execute(text('PRAGMA foreign_key_check')).all(), [])
        finally:
            restored.dispose()
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config, '0010_account_protection')

    def test_empty_migration_preserves_every_account_and_balance_field(self):
        command.downgrade(self.config, '0010_account_protection')
        with self.engine.connect() as conn:
            before = conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all()
            policies = conn.execute(text('SELECT * FROM payment_accounts ORDER BY id')).all()
        command.upgrade(self.config, 'head')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all(), before)
            self.assertEqual(conn.execute(text('SELECT * FROM payment_accounts ORDER BY id')).all(), policies)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM account_transfers')), 0)

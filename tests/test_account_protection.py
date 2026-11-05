from datetime import date
import unittest

from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

import tests.test_account_balances as balance_tests
from account_models import PaymentAccount, AccountFundingChange
from account_repository import (create_account, update_account, record_balance, latest_balances,
                                funding_overview, change_funding_policy)
from database import session_scope, backup_sqlite_database, create_database_engine


class AccountProtectionTests(unittest.TestCase):
    setUp = balance_tests.AccountBalanceTests.setUp
    token = balance_tests.AccountBalanceTests.token
    detail_post = balance_tests.AccountBalanceTests.detail_post

    def test_totals_partition_known_balances_once_and_exclude_unknown(self):
        with session_scope(self.engine) as db:
            account = db.get(PaymentAccount, self.account.id)
            record_balance(db, account, 10001, date.today())
            vault = create_account(db, 'Synthetic vault', 'vault', 'Savings')
            record_balance(db, vault, 20002, date.today())
            cd = create_account(db, 'Synthetic CD', purpose='Annual dues')
            record_balance(db, cd, 30003, date.today())
            change_funding_policy(db, cd, 'protected', confirmed=True)
            unknown = create_account(db, 'Unknown balance')
            change_funding_policy(db, unknown, 'available', confirmed=True)
            change_funding_policy(db, account, 'available', confirmed=True)
            overview = funding_overview([account, vault, cd, unknown], latest_balances(db))
            self.assertEqual((overview['recorded'], overview['available'], overview['protected'],
                              overview['unreviewed'], overview['unknown']), (60006, 10001, 50005, 0, 1))
            self.assertEqual(overview['recorded'], sum(overview[k] for k in ('available', 'protected', 'unreviewed')))

    def test_no_automatic_ordinary_account_eligibility_or_name_guessing(self):
        with session_scope(self.engine) as db:
            account = db.get(PaymentAccount, self.account.id)
            record_balance(db, account, 50000, date.today())
            cd = create_account(db, 'CD with a purpose', purpose='Savings')
            self.assertEqual(cd.funding_policy, 'unreviewed')
            overview = funding_overview([account, cd], latest_balances(db))
            self.assertEqual((overview['available'], overview['unreviewed'], overview['unknown']), (0, 50000, 1))

    def test_type_changes_cannot_bypass_protection_or_clear_its_purpose(self):
        with session_scope(self.engine) as db:
            account = db.get(PaymentAccount, self.account.id)
            change_funding_policy(db, account, 'available', confirmed=True)
            update_account(db, account, 'Vault', 'vault', 'Savings')
            self.assertEqual(account.funding_policy, 'protected')
            update_account(db, account, 'Renamed savings account', 'account', 'Savings')
            self.assertEqual(account.funding_policy, 'protected')
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                update_account(db, db.get(PaymentAccount, self.account.id), 'Savings', 'account', '')

    def test_vault_policy_and_protected_purpose_are_enforced(self):
        with session_scope(self.engine) as db:
            vault = create_account(db, 'Vault', 'vault', 'Savings')
        for policy in ('available', 'unreviewed', 'bad'):
            with self.assertRaises(ValueError):
                with session_scope(self.engine) as db:
                    change_funding_policy(db, db.get(PaymentAccount, vault.id), policy, confirmed=True)
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                change_funding_policy(db, db.get(PaymentAccount, self.account.id), 'protected', confirmed=True)
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as conn:
                conn.execute(text("UPDATE payment_accounts SET funding_policy='available' WHERE id=:id"), {'id': vault.id})

    def test_confirmation_replay_and_audit_preserve_balance_history(self):
        with session_scope(self.engine) as db:
            record_balance(db, self.account, 10000, date.today())
        response = self.detail_post(action='funding', funding_policy='available')
        self.assertEqual(response.status_code, 400)
        token = self.token(self.path, 'account_detail_token_' + self.account.id)
        data = dict(token=token, action='funding', funding_policy='available', confirm_funding='yes')
        self.assertEqual(self.client.post(self.path, data=data).status_code, 303)
        self.assertEqual(self.client.post(self.path, data=data).status_code, 400)
        with session_scope(self.engine) as db:
            self.assertEqual(len(list(db.scalars(select(AccountFundingChange)))), 1)
            self.assertEqual(latest_balances(db)[self.account.id].amount_cents, 10000)
        html = self.client.get('/accounts')
        self.assertEqual(html.status_code, 200)
        self.assertIn(b'Available for general bill funding: $100.00', html.data)
        self.assertIn(b'Funding policy history', self.client.get(self.path).data)

    def test_policy_and_history_rollback_together_and_downgrade_is_guarded(self):
        with self.assertRaises(RuntimeError):
            with session_scope(self.engine) as db:
                change_funding_policy(db, db.get(PaymentAccount, self.account.id), 'available', confirmed=True)
                raise RuntimeError('Synthetic failure')
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(PaymentAccount, self.account.id).funding_policy, 'unreviewed')
            self.assertEqual(list(db.scalars(select(AccountFundingChange))), [])
            change_funding_policy(db, db.get(PaymentAccount, self.account.id), 'available', confirmed=True)
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config, '0009_account_balances')

    def test_populated_migration_preserves_every_prior_account_and_balance_field(self):
        with session_scope(self.engine) as db:
            vault = create_account(db, 'Vault', 'vault', 'Savings')
            record_balance(db, vault, 12345, date.today())
        command.downgrade(self.config, '0009_account_balances')
        with self.engine.connect() as conn:
            before = conn.execute(text('SELECT id,name,kind,purpose,created_at FROM payment_accounts ORDER BY id')).all()
            balances = conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all()
        command.upgrade(self.config, 'head')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT id,name,kind,purpose,created_at FROM payment_accounts ORDER BY id')).all(), before)
            self.assertEqual(conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all(), balances)
            self.assertEqual(conn.scalar(text('SELECT funding_policy FROM payment_accounts WHERE id=:id'), {'id': vault.id}), 'protected')
            self.assertEqual(conn.scalar(text('SELECT funding_policy FROM payment_accounts WHERE id=:id'), {'id': self.account.id}), 'unreviewed')
            self.assertEqual(conn.execute(text('PRAGMA foreign_key_check')).all(), [])

    def test_backup_restores_policy_history_and_funding_totals(self):
        with session_scope(self.engine) as db:
            account = db.get(PaymentAccount, self.account.id)
            record_balance(db, account, 12345, date.today())
            change_funding_policy(db, account, 'available', confirmed=True)
        backup = self.root / 'funding-backup.sqlite3'
        backup_sqlite_database(self.engine, backup)
        restored = create_database_engine('sqlite:///' + str(backup))
        try:
            with session_scope(restored) as db:
                account = db.get(PaymentAccount, self.account.id)
                self.assertEqual(account.funding_policy, 'available')
                self.assertEqual(funding_overview([account], latest_balances(db))['available'], 12345)
                self.assertEqual(len(list(db.scalars(select(AccountFundingChange)))), 1)
            with restored.connect() as conn:
                self.assertEqual(conn.execute(text('PRAGMA foreign_key_check')).all(), [])
        finally:
            restored.dispose()

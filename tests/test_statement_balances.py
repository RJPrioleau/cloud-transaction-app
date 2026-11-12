from datetime import date
import unittest
from unittest.mock import patch

from alembic import command
from sqlalchemy import select, delete, text

import tests.test_saved_imports as saved_tests
from tests.test_saved_imports import bank_row
from account_models import AccountBalance
from account_repository import create_account, record_balance, latest_balances, change_funding_policy
from database import session_scope, backup_sqlite_database, create_database_engine
from import_models import StatementBalance, ImportRow, ImportEffect
from import_repository import apply_selected, review_row
from statement_repository import balance_proposal, confirm_statement_balance


class StatementBalanceTests(unittest.TestCase):
    setUp = saved_tests.SavedImportTests.setUp
    save = saved_tests.SavedImportTests.save
    apply = saved_tests.SavedImportTests.apply
    amounts = saved_tests.SavedImportTests.amounts
    token = saved_tests.SavedImportTests.token

    def confirm(self, batch, row, **changes):
        with session_scope(self.engine) as db:
            current = latest_balances(db).get(batch.account_id)
            fields = dict(confirmed=True, latest_confirmed=True)
            fields.update(changes)
            return confirm_statement_balance(db, batch.id, row.id, current.id if current else None, **fields)

    def test_unknown_exported_account_initializes_from_csv_without_reapplying_rows(self):
        with session_scope(self.engine) as db:
            db.execute(delete(AccountBalance).where(AccountBalance.account_id == self.account.id))
        batch, rows = self.save([bank_row()])
        self.confirm(batch, rows[0])
        self.assertEqual(self.amounts()[self.account.id], 9000)
        self.apply(rows[0])
        self.assertEqual(self.amounts()[self.account.id], 9000)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow, rows[0].id).state, 'included')

    def test_running_balances_establish_latest_row_in_both_file_directions(self):
        first = bank_row('First', '-5.00'); first[4] = '95.00'
        last = bank_row('Last', '-10.00'); last[4] = '85.00'
        for records in ([first, last], [last, first]):
            batch, rows = self.save(records)
            with session_scope(self.engine) as db:
                proposal = balance_proposal(db, batch.id)
                chosen = next(item for row, item in proposal['candidates'] if row.id == proposal['suggested'])
                self.assertEqual(chosen['description'], 'Last')

    def test_unclear_order_requires_explicit_selection_and_latest_invalid_never_falls_back(self):
        first = bank_row('First'); first[4] = '95.00'
        last = bank_row('Last'); last[4] = '80.00'
        batch, rows = self.save([first, last])
        with session_scope(self.engine) as db:
            self.assertIsNone(balance_proposal(db, batch.id)['suggested'])
        self.confirm(batch, rows[1])
        self.assertEqual(self.amounts()[self.account.id], 8000)
        invalid = bank_row('Invalid', day='2026-01-12'); invalid[4] = 'bad'
        batch, _ = self.save([first, invalid])
        with session_scope(self.engine) as db:
            self.assertEqual(balance_proposal(db, batch.id)['candidates'], [])

    def test_pending_balance_is_excluded_and_invalid_posted_date_blocks_proposal(self):
        pending = bank_row('Pending', day='2026-01-12', status='Pending'); pending[4] = '1.00'
        batch, rows = self.save([bank_row(), pending])
        with session_scope(self.engine) as db:
            self.assertEqual(balance_proposal(db, batch.id)['suggested'], rows[0].id)
        bad = bank_row('Bad', day='unreadable')
        batch, _ = self.save([bank_row(), bad])
        with session_scope(self.engine) as db:
            self.assertEqual(balance_proposal(db, batch.id)['candidates'], [])

    def test_confirmations_stale_versions_older_exports_and_replay_are_rejected(self):
        batch, rows = self.save([bank_row()])
        with self.assertRaises(ValueError):
            self.confirm(batch, rows[0], latest_confirmed=False)
        with session_scope(self.engine) as db:
            with self.assertRaises(ValueError):
                confirm_statement_balance(db, batch.id, rows[0].id, -1, confirmed=True, latest_confirmed=True)
        self.confirm(batch, rows[0])
        with self.assertRaises(ValueError):
            self.confirm(batch, rows[0])
        older, old = self.save([bank_row(day='2026-01-10')])
        with self.assertRaises(ValueError):
            self.confirm(older, old[0])

    def test_transfer_updates_only_vault_when_source_export_balance_is_confirmed(self):
        with session_scope(self.engine) as db:
            vault = create_account(db, '52-week vault', 'vault', 'Savings')
            record_balance(db, vault, 2000, date(2026,1,10))
        move = bank_row('To 52-week vault', '-50.00'); move[4] = '50.00'
        batch, rows = self.save([move])
        self.confirm(batch, rows[0])
        self.apply(rows[0])
        self.assertEqual(self.amounts()[self.account.id], 5000)
        self.assertEqual(self.amounts()[vault.id], 7000)
        # A new export covering the same move must match, never move funds again.
        other, repeated = self.save([move, bank_row('Later', '-1.00', day='2026-01-12')])
        self.confirm(other, repeated[1])
        with session_scope(self.engine) as db:
            reviewed = db.get(ImportRow, rows[0].id)
        self.apply(repeated[0], action='movement', target_id=reviewed.movement_id)
        self.assertEqual(self.amounts()[vault.id], 7000)

    def test_two_export_balances_cover_both_transfer_legs_on_same_date(self):
        debit = bank_row('To Savings'); debit[4] = '90.00'
        credit = bank_row('From Checking', '10.00'); credit[4] = '30.00'
        checking, out = self.save([debit])
        savings, incoming = self.save([credit], account=self.savings)
        self.confirm(checking, out[0]); self.confirm(savings, incoming[0])
        self.apply(out[0])
        self.assertEqual((self.amounts()[self.account.id], self.amounts()[self.savings.id]), (9000, 3000))
        with session_scope(self.engine) as db:
            self.assertTrue(all(effect.outcome == 'included' for effect in db.scalars(select(ImportEffect))))

    def test_deposit_from_named_vault_debits_vault_for_either_export_account_once(self):
        for index, destination in enumerate((self.account, self.savings)):
            with self.subTest(destination=index):
                with session_scope(self.engine) as db:
                    vault = create_account(db, f'Example holding {index}', 'vault', 'Pay holding')
                    record_balance(db, vault, 10000, date(2026, 1, 10))
                    before = latest_balances(db)[destination.id].amount_cents
                move = bank_row(f'From Example holding {index} Vault', '50.00', kind='DEPOSIT')
                move[4] = f'{(before + 5000) // 100}.{(before + 5000) % 100:02d}'
                batch, rows = self.save([move], account=destination)
                self.confirm(batch, rows[0])
                with session_scope(self.engine) as db:
                    view = review_row(db, db.get(ImportRow, rows[0].id))
                    self.assertEqual(view['source'].id, vault.id)
                    self.assertEqual(view['destination'].id, destination.id)
                # A vault is protected; rejecting the unacknowledged outflow is atomic.
                with self.assertRaises(ValueError):
                    self.apply(rows[0])
                self.assertEqual(self.amounts()[vault.id], 10000)
                self.apply(rows[0], protected_ack=True)
                self.assertEqual(self.amounts()[vault.id], 5000)
                self.assertEqual(self.amounts()[destination.id], before + 5000)
                with session_scope(self.engine) as db:
                    movement = db.get(ImportRow, rows[0].id).movement_id
                    effects = {effect.account_id: effect for effect in db.scalars(
                        select(ImportEffect).where(ImportEffect.movement_id == movement))}
                    self.assertEqual(effects[vault.id].delta_cents, -5000)
                    self.assertEqual(effects[vault.id].outcome, 'applied')
                    self.assertEqual(effects[destination.id].outcome, 'included')
                repeated, again = self.save([move], account=destination)
                self.assertEqual(repeated.id, batch.id)
                with self.assertRaises(ValueError):
                    self.apply(again[0], protected_ack=True)
                self.assertEqual(self.amounts()[vault.id], 5000)
                self.assertEqual(self.amounts()[destination.id], before + 5000)

    def test_new_same_day_transaction_not_in_confirmed_export_still_needs_choice(self):
        batch, rows = self.save([bank_row()])
        self.confirm(batch, rows[0])
        other, new = self.save([bank_row('Another merchant', '-2.00')])
        with self.assertRaises(ValueError):
            self.apply(new[0])
        self.apply(new[0], same_day={self.account.id: 'apply'})
        self.assertEqual(self.amounts()[self.account.id], 8800)

    def test_vault_manual_boundary_remains_separate_from_export_boundary(self):
        with session_scope(self.engine) as db:
            vault = create_account(db, 'Target', 'vault', 'Savings')
            record_balance(db, vault, 2000, date(2026,1,12))
        batch, rows = self.save([bank_row('To Target')])
        self.confirm(batch, rows[0]); self.apply(rows[0])
        self.assertEqual(self.amounts()[vault.id], 2000)

    def test_protected_decrease_needs_acknowledgment_and_preserves_policy(self):
        with session_scope(self.engine) as db:
            account = db.get(type(self.account), self.account.id)
            account.purpose = 'Protected savings'
            change_funding_policy(db, account, 'protected', confirmed=True)
        batch, rows = self.save([bank_row()])
        with self.assertRaises(ValueError):
            self.confirm(batch, rows[0])
        self.confirm(batch, rows[0], protected_ack=True)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(type(self.account), self.account.id).funding_policy, 'protected')
            saved = db.scalar(select(StatementBalance))
            self.assertTrue(saved.protected_override)
            self.assertEqual(saved.protected_purpose, 'Protected savings')

    def test_failure_after_snapshot_rolls_back_and_populated_downgrade_is_guarded(self):
        batch, rows = self.save([bank_row()])
        def fail_after_snapshot(*args, **kwargs):
            record_balance(*args, **kwargs)
            raise RuntimeError('Synthetic failure')
        with patch('statement_repository.record_balance', side_effect=fail_after_snapshot):
            with self.assertRaises(RuntimeError):
                self.confirm(batch, rows[0])
        self.assertEqual(self.amounts()[self.account.id], 10000)
        self.confirm(batch, rows[0])
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config, '0012_saved_imports')
        backup = self.root/'statement-backup.sqlite3'
        backup_sqlite_database(self.engine, backup)
        restored = create_database_engine('sqlite:///'+str(backup))
        try:
            with session_scope(restored) as db:
                self.assertEqual(db.scalar(select(StatementBalance)).batch_id, batch.id)
                self.assertEqual(latest_balances(db)[self.account.id].amount_cents, 9000)
        finally:
            restored.dispose()

    def test_balance_route_shows_difference_requires_token_and_consumes_confirmation(self):
        batch, rows = self.save([bank_row()])
        path = f'/imports/saved/{batch.id}/balance'
        token = self.token(path)
        response = self.client.get(path)
        self.assertIn(b'-$10.00', response.data)
        self.assertEqual(self.client.post(path, data={}).status_code, 400)
        with session_scope(self.engine) as db:
            previous = latest_balances(db)[self.account.id].id
        fields = dict(token=token, row_id=rows[0].id, previous=previous, confirm='yes', latest_confirmed='yes')
        self.assertEqual(self.client.post(path, data=fields).status_code, 303)
        self.assertEqual(self.client.post(path, data=fields).status_code, 400)
        self.assertEqual(self.client.get('/imports/saved/missing/balance').status_code, 404)

    def test_migration_preserves_every_existing_table(self):
        command.downgrade(self.config, '0012_saved_imports')
        def read():
            with self.engine.connect() as connection:
                names = [r[0] for r in connection.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != 'alembic_version'"))]
                return {name: connection.execute(text('SELECT * FROM "'+name+'"')).all() for name in names}
        before = read()
        command.upgrade(self.config, 'head')
        after = read()
        for name, records in before.items():
            self.assertEqual(after[name], records)
        self.assertEqual(after['statement_balances'], [])

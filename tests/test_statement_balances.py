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

    def test_confirmed_statement_needs_only_review_button_for_purchase(self):
        batch,rows=self.save([bank_row()])
        self.confirm(batch,rows[0])
        path=f'/imports/saved/{batch.id}/rows/{rows[0].id}'
        html=self.client.get(path).text
        self.assertIn("Already included in the confirmed statement",html)
        self.assertNotIn('name="confirm_apply"',html)
        self.assertNotIn('name="same_day_',html)
        with session_scope(self.engine) as db:
            balance=latest_balances(db)[self.account.id]
        result=self.client.post(path,data={"token":self.token(path),"action":"new",
            "statement_only":"yes","balance_"+self.account.id:str(balance.id)})
        self.assertEqual(result.status_code,303)
        with session_scope(self.engine) as db:
            self.assertEqual(latest_balances(db)[self.account.id].id,balance.id)
            self.assertEqual(db.get(ImportRow,rows[0].id).state,'included')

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
        self.assertEqual(repeated[0].state, 'duplicate')
        self.assertEqual(repeated[0].movement_id, reviewed.movement_id)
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

    def test_intraday_overlap_keeps_later_purchase_and_excludes_pending(self):
        morning = bank_row('Breakfast')
        first, rows = self.save([morning])
        self.confirm(first, rows[0])
        self.apply(rows[0])
        later = bank_row('Lunch', '-5.00')
        later[4] = '85.00'
        batch, rows = self.save([bank_row('Dinner', status='Pending'), later, morning])
        self.assertEqual(rows[2].state, 'duplicate')
        page = self.client.get(f'/imports/saved/{batch.id}/balance').get_data(as_text=True)
        for text in ('Previously reviewed duplicates · 1', 'Posted rows needing review · 1',
                     'Pending bank rows excluded · 1', 'Balances reconcile', 'View 1 transactions',
                     '2026-01-09', '$85.00'):
            self.assertIn(text, page)
        self.confirm(batch, rows[1])
        self.assertEqual(self.apply(rows[1]).state, 'included')
        self.assertEqual(self.amounts()[self.account.id], 8500)
        index = self.client.get('/imports/saved').get_data(as_text=True)
        self.assertIn(f'<td>2026-01-09</td><td>{date.today()}</td>', index)

    def test_three_day_overlap_crosses_year_boundary(self):
        from statement_repository import overlap_start
        self.assertEqual(overlap_start(date(2026,1,1)),date(2025,12,30))

    def test_next_export_and_overlapping_export_reconcile_to_same_close(self):
        prior = bank_row('Previous', '10.00', day='2026-01-10')
        prior[4] = '100.00'
        debit = bank_row()
        credit = bank_row('Deposit', '15.00', day='2026-01-12')
        credit[4] = '105.00'
        for data in ([debit, credit], [credit, debit, prior]):
            batch, rows = self.save(data)
            path = f'/imports/saved/{batch.id}/balance'
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn('Balances reconcile', html)
            self.assertIn('start your next export on <strong>2026-01-10</strong>', html)
            self.assertIn('View 2 transactions', html)
            self.assertEqual('Excluded 1 posted' in html, len(data) == 3)
            self.assertIn('$105.00', html)
            self.assertNotIn('type="radio"', html)
            self.assertIn(b'type="radio"', self.client.get(path+'?manual=1').data)

    def test_difference_and_uncertain_overlap_do_not_claim_reconciliation(self):
        for day, message in [('2026-01-11', 'balances differ'), ('2026-01-10', 'overlaps')]:
            row = bank_row(day=day)
            row[4] = '91.00'
            batch, _ = self.save([row])
            html = self.client.get(f'/imports/saved/{batch.id}/balance').get_data(as_text=True)
            self.assertIn(message, html)
            self.assertNotIn('Balances reconcile', html)

    def test_confirm_rechecks_previously_loaded_export_for_exact_duplicates(self):
        _,original = self.save([bank_row()])
        batch,rows = self.save([bank_row('Other', day='2026-01-12'),bank_row()])
        self.apply(original[0], distinct=True)
        self.confirm(batch,rows[0])
        with session_scope(self.engine) as db:
            duplicate = db.get(ImportRow,rows[1].id)
            self.assertEqual(duplicate.duplicate_of_id,original[0].id)
            self.assertEqual(duplicate.movement_id,db.get(ImportRow,original[0].id).movement_id)

    def test_review_requires_close_and_then_allows_large_debit_first(self):
        deposit = bank_row('Funding', '150.00')
        deposit[4] = '250.00'
        debit = bank_row('Purchase', '-160.00')
        batch, rows = self.save([debit, deposit])
        path = f'/imports/saved/{batch.id}'
        close = path + '/balance'
        token = self.token(close)
        self.assertIn(b'Confirm posted balance', self.client.get('/imports/saved').data)
        for target in (path, path + f'/rows/{rows[0].id}', path + '/sheets'):
            for method in ('GET','POST'):
                response = self.client.open(target, method=method, data=dict(
                    token=token, row_ids=rows[0].id, confirm_apply='yes', action='new'))
                self.assertEqual(response.status_code,303)
                self.assertEqual(response.location,close)
        self.assertEqual(self.amounts()[self.account.id],10000)
        self.confirm(batch,rows[0])
        for row in rows:
            self.assertEqual(self.apply(row).state,'included')
            self.assertEqual(self.amounts()[self.account.id],9000)

    def test_partial_review_reconciles_from_original_baseline(self):
        deposit = bank_row('Funding','50.00')
        deposit[4] = '150.00'
        batch, rows = self.save([deposit,bank_row('Purchase','-60.00')])
        self.apply(rows[0])
        page = self.client.get(f'/imports/saved/{batch.id}/balance')
        self.assertIn(b'Balances reconcile',page.data)
        self.assertIn(b'partial total',page.data)
        self.confirm(batch,rows[1])
        self.assertEqual(self.apply(rows[1]).state,'included')
        self.assertEqual(self.amounts()[self.account.id],9000)

    def test_historical_close_preserves_newer_balance(self):
        batch, rows = self.save([bank_row(day='2026-01-09')])
        self.confirm(batch,rows[0],historical=True)
        self.assertEqual(self.apply(rows[0]).state,'included')
        self.assertEqual(self.amounts()[self.account.id],10000)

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

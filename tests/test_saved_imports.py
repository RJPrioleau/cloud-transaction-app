from datetime import date
import io
import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

import tests.test_account_balances as balance_tests
from tests.test_movement_review import csv_bytes
from account_models import PaymentAccount, AccountBalance
from account_repository import create_account, rename_account, record_balance, change_funding_policy, latest_balances
from database import session_scope, backup_sqlite_database, create_database_engine
from import_models import ImportBatch, ImportRow, ImportMovement, ImportEffect, ImportReviewReopen, RoundupRouting
from import_repository import (save_import, apply_row, apply_selected, manual_anchors, review_row,
                               evidence, add_roundup_routing)
from import_routes import imports
from income_models import IncomeDeposit
from income_repository import create_income_source, create_official_pay_date, income_forecast
from paycheck_preview import paycheck_preview
from sandbox_workspace import SandboxWorkspace
from saved_import_sheets import prepare_tracker_write
from transfer_repository import record_transfer


def bank_row(description='Example merchant', amount='-10.00', day='2026-01-11', status='Posted', kind=None):
    kind = kind or ('DEPOSIT' if not str(amount).startswith('-') else 'WITHDRAWAL')
    return [day, description, kind, amount, '90.00', status]


class SavedImportTests(unittest.TestCase):
    def setUp(self):
        balance_tests.AccountBalanceTests.setUp(self)
        self.client.application.register_blueprint(imports)
        with session_scope(self.engine) as db:
            source=db.get(PaymentAccount,self.account.id)
            rename_account(db,source,'SoFi Checking (2695)')
            change_funding_policy(db,source,'available',confirmed=True)
            self.savings=create_account(db,'SoFi Savings (3475)',purpose='Savings')
            record_balance(db,source,10000,date(2026,1,10))
            record_balance(db,self.savings,2000,date(2026,1,10))

    def save(self, rows, account=None, suffix=''):
        with session_scope(self.engine) as db:
            source=db.get(PaymentAccount,(account or self.account).id)
            batch,created=save_import(db,source,'SoFiChecking2695'+suffix+'.csv',csv_bytes(rows))
            saved=list(db.scalars(select(ImportRow).where(ImportRow.batch_id==batch.id).order_by(ImportRow.row_number)))
            return batch,saved

    def apply(self,row,**changes):
        with session_scope(self.engine) as db:
            fields=dict(confirmed=True,expected_versions={key:value.id for key,value in latest_balances(db).items()})
            fields.update(changes)
            return apply_row(db,row.id,**fields)

    def amounts(self):
        with session_scope(self.engine) as db:
            return {key:value.amount_cents for key,value in latest_balances(db).items()}

    def confirm_export(self, row):
        from statement_repository import balance_proposal, confirm_statement_balance
        with session_scope(self.engine) as db:
            proposal = balance_proposal(db, row.batch_id)
            confirm_statement_balance(db, row.batch_id, proposal['suggested'] or row.id,
                proposal['current'].id, confirmed=True, latest_confirmed=True,
                historical=proposal['historical'])

    def token(self,path):
        response=self.client.get(path)
        self.assertEqual(response.status_code,200)
        with self.client.session_transaction() as cookie:
            return cookie['saved_import_token']

    def test_saving_only_stages_evidence_and_exact_file_reimport_resumes(self):
        batch,rows=self.save([bank_row()])
        repeated,repeated_rows=self.save([bank_row()],suffix='renamed')
        self.assertEqual(batch.id,repeated.id)
        self.assertEqual(rows[0].id,repeated_rows[0].id)
        self.assertEqual(evidence(rows[0])['amount'],-1000)
        self.assertEqual(self.amounts()[self.account.id],10000)
        with session_scope(self.engine) as db:
            self.assertEqual(len(list(db.scalars(select(ImportBatch)))),1)
            self.assertEqual(list(db.scalars(select(ImportMovement))),[])

    def test_paired_exports_move_to_reviewed_after_both_complete(self):
        with session_scope(self.engine) as db:
            checking, _ = save_import(db, db.get(PaymentAccount, self.account.id),
                "SOFI-Checking•2695-2026-01-11T08_07_25.csv", csv_bytes([bank_row("Checking purchase")]))
            savings, _ = save_import(db, db.get(PaymentAccount, self.savings.id),
                "SOFI-Savings•3475-2026-01-11T08_08_44.csv",
                csv_bytes([bank_row("Savings purchase"), bank_row("Unposted charge", status="Pending")]))
            checking_row = db.scalar(select(ImportRow).where(ImportRow.batch_id == checking.id))
            savings_row = db.scalar(select(ImportRow).where(
                ImportRow.batch_id == savings.id, ImportRow.bank_posted.is_(True)))
        self.apply(checking_row)
        page = self.client.get("/imports/saved").get_data(as_text=True)
        self.assertIn("Checking and savings exports", page)
        self.assertIn("1 need review", page)
        self.assertIn("View review", page)
        self.assertNotIn("Already reviewed", page)
        self.apply(savings_row)
        page = self.client.get("/imports/saved").get_data(as_text=True)
        self.assertIn("No saved imports need movement review", page)
        self.assertIn("Already reviewed (2 files)", page)
        self.assertEqual(page.count("Checking and savings exports"), 1)
        self.assertEqual(page.count("Review for Sheets"), 2)

    def test_source_account_identity_is_part_of_saved_file_identity(self):
        first,_=self.save([bank_row()])
        second,_=self.save([bank_row()],account=self.savings)
        self.assertNotEqual(first.id,second.id)

    def test_posted_purchases_income_and_fees_apply_but_pending_is_excluded(self):
        batch,rows=self.save([bank_row('Purchase'),bank_row('Pay','20.00'),bank_row('Fee','-5.00'),bank_row('Pending','-2.00',status='Pending')])
        with session_scope(self.engine) as db:
            versions={key:value.id for key,value in latest_balances(db).items()}
            results=apply_selected(db,batch.id,[r.id for r in rows],versions,confirmed=True)
            self.assertEqual([state for id,state in results].count('applied'),3)
        self.assertEqual(self.amounts()[self.account.id],10500)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow,rows[-1].id).state,'pending')

    def test_one_time_without_source(self):
        batch, rows = self.save([bank_row('Example bonus','25.17',day='2026-01-09')])
        reviewed = self.apply(rows[0])
        path = f'/imports/saved/{batch.id}/rows/{reviewed.id}'
        before = self.amounts()
        self.assertIn(b'One-time description', self.client.get(path).data)
        response = self.client.post(path, data=dict(token=self.token(path), action='assign_income',
            one_time='yes', one_time_label='Example award'), follow_redirects=True)
        self.assertIn(b'Example award',response.data)
        self.assertIn(b'Example award',self.client.get('/income').data)
        with session_scope(self.engine) as db:
            assignment=db.get(IncomeDeposit,reviewed.movement_id)
            self.assertTrue(assignment.one_time)
            self.assertIsNone(assignment.income_source_id)
            self.assertIsNone(assignment.payday_id)
        self.assertEqual(before,self.amounts())

    def test_assign_confirmed_historical_deposit_without_changing_balances_or_paydays(self):
        batch, rows = self.save([bank_row('Example irregular income', '25.17', day='2026-01-09')])
        reviewed = self.apply(rows[0])
        self.assertEqual(reviewed.state, 'included')
        with session_scope(self.engine) as db:
            source = create_income_source(db, 'Example freelance')
            other = create_income_source(db, 'Example payroll')
        path = f'/imports/saved/{batch.id}/rows/{reviewed.id}'
        self.assertIn(b'Assign income source', self.client.get(path).data)
        before = self.amounts()
        response = self.client.post(path, data={
            'token': self.token(path), 'action': 'assign_income', 'income_source_id': source.id,
            'reimbursement': 'yes',
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Assigned to', response.data)
        self.assertIn(b'name="reimbursement" value="yes" checked', response.data)
        response = self.client.post(path, data={
            'token': self.token(path), 'action': 'assign_income', 'income_source_id': other.id,
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'already has an income source', response.data)
        page = self.client.get(f'/income/{source.id}').data
        self.assertIn(b'$25.17', page)
        self.assertIn(b'2026-01-09', page)
        self.assertIn(b'No draft dates yet', page)
        self.assertIn(b'Reimbursement', page)
        self.assertNotIn(b'One-time', page)
        response = self.client.post(path, data={
            'token': self.token(path), 'action': 'update_income_tags',
            'reimbursement': 'yes', 'one_time': 'yes',
        })
        self.assertEqual(response.status_code, 303)
        self.assertIn(b'Reimbursement, One-time', self.client.get(f'/income/{source.id}').data)
        response = self.client.post(path, data={
            'token': self.token(path), 'action': 'update_income_tags', 'one_time': 'yes',
        })
        self.assertEqual(response.status_code, 303)
        page = self.client.get(f'/income/{source.id}').data
        self.assertIn(b'One-time', page)
        self.assertNotIn(b'Reimbursement', page)
        self.assertNotIn(b'$25.17', self.client.get(f'/income/{other.id}').data)
        self.assertEqual(self.amounts(), before)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(IncomeDeposit, reviewed.movement_id).income_source_id, source.id)

    def test_income_assignment_rejects_unconfirmed_rows_withdrawals_and_unknown_source(self):
        batch, rows = self.save([bank_row('Pending deposit', '20.00', status='Pending'),
                                bank_row('Purchase'), bank_row('Posted deposit', '20.00')])
        purchase = self.apply(rows[1])
        deposit = self.apply(rows[2])
        with session_scope(self.engine) as db:
            source = create_income_source(db, 'Example payroll')
        for row, source_id in ((rows[0], source.id), (purchase, source.id), (deposit, 'missing')):
            path = f'/imports/saved/{batch.id}/rows/{row.id}'
            response = self.client.post(path, data={
                'token': self.token(path), 'action': 'assign_income', 'income_source_id': source_id,
            })
            self.assertEqual(response.status_code, 400)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(IncomeDeposit))), [])

    def test_wednesday_deposit_suggests_friday_and_keeps_expected_pay_distinct(self):
        batch, rows = self.save([bank_row("Example payroll", "125.00", day="2026-01-14")])
        reviewed = self.apply(rows[0])
        with session_scope(self.engine) as db:
            source = create_income_source(db, "Example wages")
            source.expected_net_cents = 10000
            friday = create_official_pay_date(db, source.id, date(2026, 1, 16))
            another = create_official_pay_date(db, source.id, date(2026, 1, 23))
        path = f"/imports/saved/{batch.id}/rows/{reviewed.id}"
        self.assertEqual(self.client.post(path, data=dict(token=self.token(path), action="assign_income",
                                                        income_source_id=source.id)).status_code, 303)
        self.assertIn("2026-01-16 · suggested".encode(), self.client.get(path).data)
        before = self.amounts()
        choice = dict(token=self.token(path), action="match_payday", payday_id=friday.id, previous_payday="")
        self.assertEqual(self.client.post(path, data=choice).status_code, 400)
        self.assertEqual(self.client.post(path, data=dict(choice, confirm_payday="yes")).status_code, 303)
        with session_scope(self.engine) as db:
            projection = income_forecast(db, date(2026, 1, 15), 10)
            self.assertEqual([(r["amount"], r["received"]) for r in projection["rows"]],
                             [(10000, 12500), (10000, None)])
            self.assertIsNone(paycheck_preview(db, date(2026, 1, 15), 10)["paychecks"][0]["left"])
        response = self.client.post(path, data=dict(choice, token=self.token(path), previous_payday=friday.id,
                                                   payday_id=another.id, confirm_payday="yes"))
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.amounts(), before)

    def test_before_manual_balance_is_history_only_even_if_expense_exceeds_current_funds(self):
        _,rows=self.save([bank_row(amount='-1000.00',day='2026-01-09')])
        reviewed=self.apply(rows[0])
        self.assertEqual(reviewed.state,'included')
        self.assertEqual(self.amounts()[self.account.id],10000)
        with session_scope(self.engine) as db:
            effect=db.scalar(select(ImportEffect))
            self.assertEqual(effect.outcome,'included')
            self.assertIsNone(effect.after_balance_id)

    def test_same_date_requires_each_explicit_choice(self):
        _,rows=self.save([bank_row('First',day='2026-01-10'),bank_row('Second',day='2026-01-10')])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        self.assertEqual(self.apply(rows[0],same_day={self.account.id:'included'}).state,'included')
        self.assertEqual(self.apply(rows[1],same_day={self.account.id:'apply'}).state,'applied')
        self.assertEqual(self.amounts()[self.account.id],9000)

    def test_derived_import_snapshots_do_not_hide_older_unseen_movements(self):
        _,later=self.save([bank_row('Later',day='2026-01-12')])
        self.apply(later[0])
        _,earlier=self.save([bank_row('Earlier','-5.00',day='2026-01-11')])
        self.assertEqual(self.apply(earlier[0]).state,'applied')
        self.assertEqual(self.amounts()[self.account.id],8500)
        with session_scope(self.engine) as db:
            self.assertEqual(manual_anchors(db)[self.account.id].balance_date,date(2026,1,10))
            self.assertEqual(latest_balances(db)[self.account.id].balance_date,date(2026,1,12))

    def test_manual_transfer_snapshots_do_not_extend_manual_balance_coverage(self):
        with session_scope(self.engine) as db:
            balances=latest_balances(db)
            record_transfer(db,self.account.id,self.savings.id,1000,date(2026,1,12),'a'*64,
                            balances[self.account.id].id,balances[self.savings.id].id,confirmed=True)
        _,rows=self.save([bank_row('Earlier purchase','-5.00',day='2026-01-11')])
        self.apply(rows[0])
        self.assertEqual(self.amounts()[self.account.id],8500)

    def test_later_manual_correction_is_authoritative_and_old_import_cannot_replay(self):
        _,rows=self.save([bank_row()])
        self.apply(rows[0])
        with session_scope(self.engine) as db:
            record_balance(db,self.account,7777,date(2026,1,12))
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        _,older=self.save([bank_row('Unseen old purchase','-7.00',day='2026-01-11')])
        self.assertEqual(self.apply(older[0]).state,'included')
        self.assertEqual(self.amounts()[self.account.id],7777)

    def test_transfer_updates_both_sides_once_and_other_bank_side_matches(self):
        _,outgoing=self.save([bank_row('To Savings - 3475')])
        applied=self.apply(outgoing[0])
        self.assertEqual((self.amounts()[self.account.id],self.amounts()[self.savings.id]),(9000,3000))
        _,incoming=self.save([bank_row('From Checking - 2695','10.00')],account=self.savings)
        with self.assertRaises(ValueError):
            self.apply(incoming[0])
        self.apply(incoming[0],action='movement',target_id=applied.movement_id)
        self.assertEqual((self.amounts()[self.account.id],self.amounts()[self.savings.id]),(9000,3000))
        with session_scope(self.engine) as db:
            self.assertEqual(len(list(db.scalars(select(ImportEffect)))),2)

    def test_each_transfer_side_respects_its_own_manual_snapshot_date(self):
        with session_scope(self.engine) as db:
            record_balance(db,self.account,9000,date(2026,1,12))
        _,rows=self.save([bank_row('To Savings - 3475')])
        self.apply(rows[0])
        self.assertEqual((self.amounts()[self.account.id],self.amounts()[self.savings.id]),(9000,3000))
        with session_scope(self.engine) as db:
            outcomes={e.account_id:e.outcome for e in db.scalars(select(ImportEffect))}
            self.assertEqual(outcomes,{self.account.id:'included',self.savings.id:'applied'})

    def test_manual_match_from_both_exports_links_without_any_new_balance_write(self):
        with session_scope(self.engine) as db:
            balances=latest_balances(db)
            manual=record_transfer(db,self.account.id,self.savings.id,1000,date(2026,1,11),'m'*64,
                                  balances[self.account.id].id,balances[self.savings.id].id,confirmed=True)
        _,outgoing=self.save([bank_row('To Savings - 3475')])
        self.confirm_export(outgoing[0])
        page = self.client.get(f'/imports/saved/{outgoing[0].batch_id}/rows/{outgoing[0].id}')
        self.assertIn(b'4 of 4 fields match', page.data)
        self.assertIn(b'<td>-$10.00</td><td>-$10.00</td>', page.data)
        first=self.apply(outgoing[0],action='manual',target_id=manual.id)
        credit = bank_row('Miscellaneous Credit','10.00',kind='OTHER')
        credit[4] = '30.00'
        _,generic=self.save([credit],account=self.savings)
        self.confirm_export(generic[0])
        page = self.client.get(f'/imports/saved/{generic[0].batch_id}/rows/{generic[0].id}')
        self.assertIn(b'3 of 4 fields match', page.data)
        self.assertIn(b'Source</th><td>Unknown</td>', page.data)
        _,incoming=self.save([bank_row('From Checking - 2695','10.00')],account=self.savings)
        second=self.apply(incoming[0],action='manual',target_id=manual.id)
        self.assertEqual(first.movement_id,second.movement_id)
        with session_scope(self.engine) as db:
            # Two starting balances, two manual transfer effects and two export confirmations.
            self.assertEqual(len(list(db.scalars(select(AccountBalance)))),6)
            self.assertEqual(latest_balances(db)[self.savings.id].amount_cents,3000)
            self.assertEqual(list(db.scalars(select(ImportEffect))),[])

    def test_unclear_description_cannot_silently_replay_an_existing_transfer_leg(self):
        _,first=self.save([bank_row('To Savings - 3475')])
        applied=self.apply(first[0])
        _,changed=self.save([bank_row('Bank description changed')])
        with self.assertRaises(ValueError):
            self.apply(changed[0])
        self.apply(changed[0],action='movement',target_id=applied.movement_id)
        self.assertEqual(self.amounts()[self.account.id],9000)

    def test_pattern_is_opt_in_reversible_and_account_specific(self):
        _, first = self.save([bank_row('Original')])
        self.apply(first[0])
        _, changed = self.save([bank_row('Updated', kind='OTHER')])
        self.apply(changed[0], action='duplicate', target_id=first[0].id, remember_pattern=True)
        _, later = self.save([bank_row('Updated', kind='OTHER'), bank_row('New', '-1')])
        self.assertEqual(later[0].duplicate_of_id, first[0].id)
        self.confirm_export(later[1])
        page = self.client.get(f'/imports/saved/{later[0].batch_id}')
        self.assertIn(b'Learned pattern', page.data)
        _, reverse = self.save([bank_row('Updated', '-4.00', kind='OTHER', day='2026-01-12')])
        self.apply(reverse[0])
        _, opposite = self.save([bank_row('Original', '-4.00', day='2026-01-12')])
        self.assertEqual(opposite[0].duplicate_of_id, reverse[0].id)
        different = bank_row('Updated', kind='OTHER')
        different[4] = '99.99'
        _, changed_balance = self.save([different])
        self.assertEqual(changed_balance[0].state, 'pending')
        _, other = self.save([bank_row('Updated', kind='OTHER')], account=self.savings)
        self.assertEqual(other[0].state, 'pending')
        _, mismatch = self.save([bank_row('Updated', kind='ACH')])
        self.assertEqual(mismatch[0].state, 'pending')
        path = '/imports/patterns'
        for action in ('edit', 'remove'):
            page = self.client.get(path).get_data(as_text=True)
            fields = dict(re.findall(r'name="(token|pattern_id|revision)" value="([^"]+)"', page))
            fields.update(action=action, description0='Original', type0='WITHDRAWAL',
                          description1='Edited', type1='OTHER')
            self.assertEqual(self.client.post(path, data=fields).status_code, 303)
            if action == 'edit':
                self.assertIn(b'Edited', self.client.get(path).data)
        self.assertIn(b'No learned patterns', self.client.get(path).data)
        _, after = self.save([bank_row('Edited', kind='OTHER')])
        self.assertEqual(after[0].state, 'pending')

    def test_recheck_existing_batch_only_skips_unique_matches(self):
        _, original = self.save([bank_row('Payroll', '10.00', kind='DIRECT_DEPOSIT')])
        batch, rows = self.save([bank_row('Payroll', '10', kind='ACH'), bank_row('Other')])
        self.apply(original[0])
        # Simulate a balance confirmed before the updated matcher was installed.
        with patch('statement_repository.skip_exact_duplicates'):
            self.confirm_export(rows[0])
        before = self.amounts()
        path = f'/imports/saved/{batch.id}'
        self.assertIn(b'Potential duplicate', self.client.get(path).data)
        for count in (1, 0):
            response = self.client.post(path, data=dict(token=self.token(path), recheck_duplicates='yes'))
            self.assertIn(f'Newly skipped duplicates: {count}'.encode(), response.data)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow, rows[0].id).duplicate_of_id, original[0].id)
            self.assertEqual(db.get(ImportRow, rows[1].id).state, 'pending')
        self.assertEqual(before, self.amounts())

    def test_bank_type_and_decimal_format_can_change_across_exports(self):
        _, first = self.save([bank_row('Payroll', '10.00', kind='DIRECT_DEPOSIT')])
        self.apply(first[0])
        before = self.amounts()
        for amount, kind in [('10.00', 'ACH'), ('10.0', 'DIRECT_DEPOSIT'), ('10', 'ACH')]:
            _, rows = self.save([bank_row('Payroll', amount, kind=kind)])
            self.assertEqual(rows[0].duplicate_of_id, first[0].id)
            self.assertEqual(evidence(rows[0])['type'], kind)
        self.assertEqual(before, self.amounts())
        _, repeated = self.save([bank_row('Payroll', '10.00', kind='DIRECT_DEPOSIT'),
                                 bank_row('Payroll', '10.0', kind='ACH')])
        self.assertEqual([r.state for r in repeated], ['pending', 'pending'])

    def test_exact_overlap_skips_but_changed_description_requires_decision(self):
        _,first=self.save([bank_row('Merchant')])
        self.apply(first[0])
        _,overlap=self.save([bank_row('Merchant'),bank_row('Another','-1.00')])
        self.confirm_export(overlap[1])
        page = self.client.get(f'/imports/saved/{overlap[0].batch_id}')
        self.assertIn(b'Automatically skipped 1 exact duplicate', page.data)
        self.assertEqual(overlap[0].state, 'duplicate')
        self.assertEqual(overlap[0].duplicate_of_id, first[0].id)
        self.assertEqual(overlap[1].state, 'pending')
        with self.assertRaises(ValueError):
            self.apply(overlap[0])
        _,changed=self.save([bank_row('Revised merchant text')])
        self.confirm_export(changed[0])
        page = self.client.get(f'/imports/saved/{changed[0].batch_id}')
        self.assertIn(b'Potential duplicate', page.data)
        page = self.client.get(f'/imports/saved/{changed[0].batch_id}/rows/{changed[0].id}')
        self.assertIn(b'5 of 6 fields match', page.data)
        self.assertIn(b'>Different</strong>', page.data)
        with self.assertRaises(ValueError):
            self.apply(changed[0])
        self.apply(changed[0],action='duplicate',target_id=first[0].id)
        self.assertEqual(self.amounts()[self.account.id],9000)

    def test_repeated_or_changed_balance_and_other_account_stay_pending(self):
        _,first=self.save([bank_row()])
        self.apply(first[0])
        changed = bank_row()
        changed[4] = '89.99'
        _,rows=self.save([bank_row(),bank_row(),changed])
        self.assertEqual([r.state for r in rows], ['pending'] * 3)
        _,other=self.save([bank_row()],account=self.savings)
        self.assertEqual(other[0].state, 'pending')

    def test_identical_real_transactions_can_be_explicitly_confirmed_distinct(self):
        _,rows=self.save([bank_row(),bank_row()])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        self.apply(rows[0],distinct=True)
        self.apply(rows[1],distinct=True)
        self.assertEqual(self.amounts()[self.account.id],8000)

    def test_counterparty_resolution_and_unknown_starting_balance(self):
        _,rows=self.save([bank_row('To Unknown Account')])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        self.apply(rows[0],counterparty_id=self.savings.id)
        with session_scope(self.engine) as db:
            unknown=create_account(db,'No balance')
        _,other=self.save([bank_row('To No balance','-1.00')])
        with self.assertRaises(ValueError):
            self.apply(other[0],counterparty_id=unknown.id)

    def test_roundup_rules_use_transaction_date_and_do_not_rewrite_reviewed_destinations(self):
        with session_scope(self.engine) as db:
            first=create_account(db,'First plan','vault','Savings')
            second=create_account(db,'Second plan','vault','Savings')
            record_balance(db,first,0,date(2026,1,1))
            record_balance(db,second,0,date(2026,1,1))
        _,rows=self.save([bank_row('Miscellaneous Debit','-0.50',kind='ROUNDUP')])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        with session_scope(self.engine) as db:
            add_roundup_routing(db,first.id,date(2026,1,1),confirmed=True)
        applied=self.apply(rows[0])
        with session_scope(self.engine) as db:
            add_roundup_routing(db,second.id,date(2026,2,1),confirmed=True)
        _,new=self.save([bank_row('Roundup Other','-0.25',day='2026-02-02')])
        self.apply(new[0])
        _,late_old=self.save([bank_row('Roundup Late old export','-0.10',day='2026-01-15')])
        self.apply(late_old[0])
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportMovement,applied.movement_id).destination_id,first.id)
        self.assertEqual((self.amounts()[first.id],self.amounts()[second.id]),(60,25))
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                add_roundup_routing(db,second.id,date(2026,1,1),confirmed=True)

    def test_protected_outflow_requires_acknowledgment_but_preserves_policy(self):
        with session_scope(self.engine) as db:
            account=db.get(PaymentAccount,self.account.id)
            account.purpose='Savings'
            change_funding_policy(db,account,'protected',confirmed=True)
        _,rows=self.save([bank_row()])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        self.apply(rows[0],protected_ack=True)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(PaymentAccount,self.account.id).funding_policy,'protected')

    def test_actual_posted_movements_can_update_unreviewed_accounts_without_enabling_funding(self):
        _,rows=self.save([bank_row('Interest','1.00')],account=self.savings)
        self.apply(rows[0])
        self.assertEqual(self.amounts()[self.savings.id],2100)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(PaymentAccount,self.savings.id).funding_policy,'unreviewed')

    def test_stale_versions_confirmation_and_balance_conflicts_leave_row_pending(self):
        _,rows=self.save([bank_row(amount='-200.00')])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        with self.assertRaises(ValueError):
            self.apply(rows[0],confirmed=False)
        with self.assertRaises(ValueError):
            self.apply(rows[0],expected_versions={self.account.id:-1})
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow,rows[0].id).state,'pending')

    def test_missing_unknown_pending_future_and_conflicting_rows_are_never_applied(self):
        samples=[bank_row(status=status) for status in ('Pending','','Processing')]
        samples += [bank_row(kind='DEPOSIT'),bank_row(day='bad'),bank_row(day='9999-01-01')]
        _,rows=self.save(samples)
        for row in rows:
            with self.assertRaises(ValueError):
                self.apply(row,distinct=True)
        self.assertEqual(self.amounts()[self.account.id],10000)

    def test_failure_between_transfer_legs_rolls_back_evidence_outcome_and_both_balances(self):
        _,rows=self.save([bank_row('To Savings - 3475')])
        calls=[]
        def fail_second(*args,**kwargs):
            calls.append(1)
            if len(calls)==2:
                raise RuntimeError('Synthetic destination write failure')
            return record_balance(*args,**kwargs)
        with patch('import_repository.record_balance',side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                self.apply(rows[0])
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow,rows[0].id).state,'pending')
            self.assertEqual(list(db.scalars(select(ImportMovement))),[])
            self.assertEqual(list(db.scalars(select(ImportEffect))),[])
            self.assertEqual(len(list(db.scalars(select(AccountBalance)))),2)

    def test_partial_batch_keeps_same_day_or_unknown_rows_pending(self):
        batch,rows=self.save([bank_row('Same day',day='2026-01-10'),bank_row('Clear','-1.00'),bank_row('To Unknown','-2.00')])
        with session_scope(self.engine) as db:
            results=apply_selected(db,batch.id,[r.id for r in rows],{k:v.id for k,v in latest_balances(db).items()},confirmed=True)
            self.assertEqual([state for id,state in results].count('applied'),1)
            self.assertEqual(db.get(ImportRow,rows[0].id).state,'pending')
            self.assertEqual(db.get(ImportRow,rows[2].id).state,'pending')
        self.assertEqual(self.amounts()[self.account.id],9900)

    def test_batch_success_on_one_account_does_not_mask_stale_balance_on_another(self):
        batch,rows=self.save([bank_row('Pay','3.00'),bank_row('From Savings - 3475','2.00')])
        with session_scope(self.engine) as db:
            old_versions={k:v.id for k,v in latest_balances(db).items()}
            record_balance(db,self.savings,2500,date(2026,1,10))
        with session_scope(self.engine) as db:
            results=apply_selected(db,batch.id,[r.id for r in rows],old_versions,confirmed=True)
            self.assertEqual([state for id,state in results].count('applied'),1)
            self.assertEqual(db.get(ImportRow,rows[1].id).state,'pending')

    def test_zero_movement_does_not_turn_the_manual_anchor_into_a_derived_snapshot(self):
        _,rows=self.save([bank_row('Zero','0.00')])
        self.apply(rows[0])
        with session_scope(self.engine) as db:
            self.assertEqual(manual_anchors(db)[self.account.id].balance_date,date(2026,1,10))
            self.assertEqual(len(list(db.scalars(select(AccountBalance)))),2)

    def test_database_constraints_prevent_half_reviewed_rows_and_duplicate_effects(self):
        _,rows=self.save([bank_row()])
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as conn:
                conn.execute(text("UPDATE import_rows SET state='applied' WHERE id=:id"),{'id':rows[0].id})
        self.apply(rows[0])
        with self.assertRaises(IntegrityError):
            with self.engine.begin() as conn:
                conn.execute(text('INSERT INTO import_effects (movement_id,account_id,delta_cents,outcome,anchor_balance_id,before_balance_id,after_balance_id) SELECT movement_id,account_id,delta_cents,outcome,anchor_balance_id,before_balance_id,after_balance_id FROM import_effects'))

    def test_populated_backup_restores_reviews_effects_and_guarded_downgrade(self):
        batch,rows=self.save([bank_row()])
        self.apply(rows[0])
        backup=self.root/'saved-import-backup.sqlite3'
        backup_sqlite_database(self.engine,backup)
        restored=create_database_engine('sqlite:///'+str(backup))
        try:
            with session_scope(restored) as db:
                self.assertEqual(db.get(ImportRow,rows[0].id).state,'applied')
                self.assertEqual(latest_balances(db)[self.account.id].amount_cents,9000)
                self.assertEqual(manual_anchors(db)[self.account.id].balance_date,date(2026,1,10))
            with restored.connect() as conn:
                self.assertEqual(conn.execute(text('PRAGMA foreign_key_check')).all(),[])
                self.assertEqual(conn.scalar(text('PRAGMA integrity_check')),'ok')
        finally:
            restored.dispose()
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config,'0011_account_transfers')

    def test_saved_route_replay_resume_and_row_confirmation(self):
        self.assertEqual(self.client.post('/imports/saved',data={}).status_code,400)
        token=self.token('/imports/saved')
        response=self.client.post('/imports/saved',data={'token':token,'confirm_save':'yes',
            'file':(io.BytesIO(csv_bytes([bank_row()])),'SoFiChecking2695.csv')},content_type='multipart/form-data')
        self.assertEqual(response.status_code,303)
        batch_path=response.headers['Location']
        self.assertIn(b'Confirm the posted balance first',self.client.get(batch_path).data)
        with session_scope(self.engine) as db:
            saved=db.scalar(select(ImportRow))
        self.confirm_export(saved)
        path=f'/imports/saved/{saved.batch_id}/rows/{saved.id}'
        token=self.token(path)
        with session_scope(self.engine) as db:
            fields={'balance_'+key:str(value.id) for key,value in latest_balances(db).items()}
        fields.update(token=token,action='new',confirm_apply='yes')
        self.assertEqual(self.client.post(path,data=fields).status_code,303)
        self.assertEqual(self.client.post(path,data=fields).status_code,400)
        self.assertIn(b'This outcome is saved',self.client.get(path).data)
        self.assertEqual(self.amounts()[self.account.id],9000)

    def test_tracker_distinguishes_named_vault_from_savings_and_rejects_ambiguity(self):
        sheet = Mock(id=42, title="DEC 26")
        labels = [["SoFi Checking (2695)"], ["SoFi Savings (3475)"],
                  ["SoFi Vault (Savings/Emergency)"], ["SoFi Vault (Other)"]]
        sheet.get.side_effect = [[["DATE", "WITHDRAW", "DEPOSIT", "AMOUNT"]], labels] * 2
        sheet.spreadsheet.fetch_sheet_metadata.return_value = {"sheets": [{}]}
        entry = dict(row=SimpleNamespace(movement_id="example"), transfer_accounts=[
            SimpleNamespace(name="SoFi Checking (Every Day)", kind="account"),
            SimpleNamespace(name="Savings / Emergency", kind="vault")],
            transaction=dict(date=date(2026, 12, 1), amount=1.0))
        write = prepare_tracker_write(sheet, [entry])[0]["updateCells"]
        self.assertEqual(write["rows"][0]["values"][2]["userEnteredValue"],
                         {"stringValue": "SoFi Vault (Savings/Emergency)"})
        labels.append(["SoFi Vault (Savings / Emergency)"])
        with self.assertRaisesRegex(ValueError, "unique worksheet account"):
            prepare_tracker_write(sheet, [entry])

    def test_transfer_tracker_uses_account_labels_and_recognizes_its_prior_write(self):
        sheet = Mock(id=42, title="DEC 26")
        sheet.get.side_effect = [
            [["DATE", "WITHDRAW", "DEPOSIT", "AMOUNT"]],
            [["SoFi Checking (2695)"], ["SoFi Savings (3475)"], ["SoFi Vault (Savings/Emergency)"]],
        ] * 2
        grid = {"sheets": [{"data": [{"rowData": [
            {"values": [{"userEnteredValue": {"numberValue": 46357}}]},
        ]}]}]}
        sheet.spreadsheet.fetch_sheet_metadata.return_value = grid
        accounts = (SimpleNamespace(name="SoFi Savings (Bill Pay)", kind="account"),
                    SimpleNamespace(name="SoFi Checking (Every Day)", kind="account"))
        entry = dict(row=SimpleNamespace(movement_id="example"), transfer_accounts=accounts,
                     transaction=dict(date=date(2026, 12, 1), amount=1.0))
        write = prepare_tracker_write(sheet, [entry])[0]["updateCells"]
        self.assertEqual(write["start"], {"sheetId": 42, "rowIndex": 105, "columnIndex": 1})
        cells = write["rows"][0]["values"]
        self.assertEqual([cell["userEnteredValue"] for cell in cells[1:]], [
            {"stringValue": "SoFi Savings (3475)"}, {"stringValue": "SoFi Checking (2695)"},
            {"numberValue": 1.0},
        ])
        grid["sheets"][0]["data"][0]["rowData"].append({"values": cells})
        self.assertEqual(prepare_tracker_write(sheet, [entry]), [])
        self.assertEqual(entry["tracker_outcome"], "existing")

    def test_apply_bill_before_posting(self):
        from datetime import timedelta
        from bill_repository import create_bill
        from monthly_bill_repository import enable_monthly_bill
        from bill_funding_models import SentBillPayment, BillSetAside
        from category_rules import LearnedCategoryRule
        from import_models import SavedImportSheetPost
        today=date.today()
        batch,rows=self.save([bank_row("Example insurer","-10.00",day=str(today))])
        row=self.apply(rows[0])
        with session_scope(self.engine) as db:
            payroll=create_income_source(db,"Test payroll")
            for days in (-1,10):
                create_official_pay_date(db,payroll.id,today+timedelta(days=days))
            bill=create_bill(db,"Monthly policy",2000,today,0,payment_account_id=self.account.id)
            schedule=enable_monthly_bill(db,bill,2000,confirmed=True)
            key=f"monthly:{schedule.id}:{today.replace(day=1)}"
            db.add(BillSetAside(bill_key=key,bill_name=bill.name,account_id=self.account.id,
                               amount_cents=2000,kept_cents=2000))
        self.client.application.config["SANDBOX_WORKSPACE"]=SandboxWorkspace(self.root/"sheet-bill")
        path=f"/imports/saved/{batch.id}/sheets"
        before=self.amounts()
        html=self.client.get(path).text
        self.assertIn("Apply to a bill",html)
        data={k:re.search('name="'+k+'" value="([^"]+)"',html)[1] for k in ('token','version','lab_version')}
        data.update(apply_bill=str(row.id))
        data[f'bill_{row.id}']=key
        data[f'learn_bill_{row.id}']='yes'
        self.assertEqual(self.client.post(path,data=data).status_code,400)
        data[f'settled_{row.id}']='yes'
        with patch('import_routes.write_saved_entries',side_effect=AssertionError("Unexpected post")):
            page=self.client.post(path,data=data,follow_redirects=True)
            self.assertIn('Cleared in Bill Pay Lab',page.text)
            self.assertNotIn('Apply to a bill',page.text)
            self.assertEqual(self.client.post(path,data=data).status_code,400)
        with session_scope(self.engine) as db:
            payment=db.scalar(select(SentBillPayment))
            self.assertEqual(payment.cleared_movement_id,row.movement_id)
            self.assertEqual(payment.amount_cents,1000)
            self.assertIsNotNone(db.scalar(select(BillSetAside)).released_at)
            self.assertIsNone(db.get(SavedImportSheetPost,row.movement_id))
            self.assertEqual(db.get(LearnedCategoryRule,"example insurer").category,"Monthly policy")
            self.assertEqual(db.get(type(schedule),schedule.id).starting_estimate_cents,2000)
        self.assertEqual(before,self.amounts())

    def test_sheet_review_posts_selected_rows_and_resumes_pending_roundup(self):
        batch, rows = self.save([bank_row("Local grocery", "-10.00"),
                                 bank_row("Miscellaneous Debit", "-0.32", kind="ROUNDUP"),
                                 bank_row("To Savings", "-1.00")])
        workspace = SandboxWorkspace(self.root / "sheet-test")
        self.client.application.config["SANDBOX_WORKSPACE"] = workspace
        path = f"/imports/saved/{batch.id}/sheets"
        movement_path = f"/imports/saved/{batch.id}/rows/{rows[0].id}"
        self.confirm_export(rows[0])
        movement_token = self.token(movement_path)
        self.assertIn(b"Confirm and choose Budget Name", self.client.get(movement_path).data)
        with session_scope(self.engine) as db:
            versions = {f"balance_{key}": balance.id for key, balance in latest_balances(db).items()}
        move = self.client.post(movement_path, data={
            **versions, "token": movement_token, "confirm_apply": "yes", "next": "sheets",
        })
        self.assertEqual(move.status_code, 303)
        self.assertEqual(move.location, f"{path}?focus_row={rows[0].id}")
        self.assertIn(b"autofocus", self.client.get(move.location).data)
        self.apply(rows[2], counterparty_id=self.savings.id)
        token = self.token(path)

        def preview():
            return self.client.get(path).get_data(as_text=True)

        def confirm(html, row_id, category):
            version = re.search(r'name="version" value="([^"]+)"', html)[1]
            return self.client.post(path, data={
                "token": token, "version": version, "confirm": "yes", "rows": str(row_id),
                f"category_{row_id}": category,
            })

        html = preview()
        self.assertIn("Local grocery", html)
        self.assertIn("<strong>1</strong><span>Ready for Sheets</span>", html)
        self.assertIn('<button type="submit" name="confirm" value="yes">Post selected rows to Sheets</button>', html)
        self.assertNotIn('type="checkbox" name="confirm"', html)
        self.assertNotIn("Miscellaneous Debit", html)
        self.assertNotIn("To Savings", html)
        self.assertEqual(confirm(html, rows[2].id, "MISC").status_code, 400)
        self.assertIn("1 posted bank row(s) still need movement review", html)
        self.assertEqual(confirm(html, rows[1].id, "Round up Transfer").status_code, 400)
        self.assertEqual(workspace.posted_rows(), [])
        self.assertEqual(confirm(html, rows[0].id, "Groceries").status_code, 303)
        self.assertEqual(confirm(html, rows[0].id, "Groceries").status_code, 400)
        self.assertEqual(len(workspace.posted_rows()), 1)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow, rows[1].id).state, "pending")
            vault = create_account(db, "52-Week Plan", kind="vault", purpose="Savings")
            record_balance(db, vault, 0, date(2026, 1, 10))
        self.apply(rows[1], counterparty_id=vault.id)
        next_html = preview()
        self.assertIn('value="52-week Plan" selected', next_html)
        self.assertNotIn("Local grocery", next_html)
        version = re.search(r'name="version" value="([^"]+)"', next_html)[1]
        self.assertEqual(self.client.post(path, data={
            "token": token, "version": version, "confirm": "yes", "rows": str(rows[1].id),
            f"existing_category_{rows[1].id}": "52-week Plan",
        }).status_code, 303)
        self.assertEqual([cells[8] for _, _, cells in workspace.posted_rows()], ["Groceries", "52-week Plan"])
        self.assertIn("2 movement(s) checked in Sheets", preview())
        self.assertIn("<strong>2</strong><span>Posted / already in Sheets</span>", preview())

    def test_batch_and_roundup_pages_render_and_validate_tokens(self):
        batch,rows=self.save([bank_row()])
        self.confirm_export(rows[0])
        path='/imports/saved/'+batch.id
        token=self.token(path)
        with session_scope(self.engine) as db:
            fields={'balance_'+key:str(value.id) for key,value in latest_balances(db).items()}
        fields.update(token=token,row_ids=[str(rows[0].id)],confirm_apply='yes')
        response=self.client.post(path,data=fields)
        self.assertEqual(response.status_code,200)
        self.assertIn(b'Selected-row results',response.data)
        self.assertEqual(self.client.post(path,data=fields).status_code,400)
        self.assertEqual(self.client.get('/imports/saved/missing').status_code,404)
        self.assertEqual(self.client.get(path+'?page=bad').status_code,400)
        self.assertEqual(self.client.get('/imports/roundups').status_code,200)
        self.assertEqual(self.client.post('/imports/roundups',data={}).status_code,400)

    def test_back_from_movement_restores_original_page_and_row(self):
        batch, rows = self.save([bank_row(f"Sample purchase {i}") for i in range(51)])
        path = f"/imports/saved/{batch.id}"
        self.confirm_export(rows[0])
        last = rows[-1]
        view = self.client.get(f"{path}/rows/{last.id}")
        self.assertIn(f'{path}?focus_row={last.id}#csv-row-{last.id}'.encode(), view.data)
        focused = self.client.get(f"{path}?focus_row={last.id}")
        self.assertIn(b"Page 2", focused.data)
        self.assertIn(f'id="csv-row-{last.id}"'.encode(), focused.data)
        self.assertNotIn(f'id="csv-row-{rows[0].id}"'.encode(), focused.data)
        self.assertIn(b"<strong>51</strong><span>Needs review</span>", focused.data)

    def test_counterparty_refresh_is_read_only_and_all_evidence_is_escaped(self):
        batch,rows=self.save([bank_row('To <Unknown>')])
        self.confirm_export(rows[0])
        path=f'/imports/saved/{batch.id}/rows/{rows[0].id}'
        token=self.token(path)
        response=self.client.post(path,data={'token':token,'action':'new','resolve':'yes',
            'confirm_apply':'yes','counterparty_id':self.savings.id})
        self.assertEqual(response.status_code,200)
        self.assertIn(b'&lt;Unknown&gt;',response.data)
        self.assertIn(b'SoFi Savings (3475)',response.data)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(ImportMovement))),[])

    def test_external_recipient_is_explicitly_source_only_and_needs_acknowledgment(self):
        _,rows=self.save([bank_row('To An External Recipient')])
        with self.assertRaises(ValueError):
            self.apply(rows[0])
        with self.assertRaises(ValueError):
            self.apply(rows[0],classification='transaction')
        self.apply(rows[0],classification='transaction',external_confirm=True)
        self.assertEqual((self.amounts()[self.account.id],self.amounts()[self.savings.id]),(9000,2000))

    def test_pending_then_posted_reimport_applies_only_the_posted_evidence(self):
        _,pending=self.save([bank_row(status='Pending')])
        with self.assertRaises(ValueError):
            self.apply(pending[0])
        _,posted=self.save([bank_row(status='Posted')])
        self.apply(posted[0])
        self.assertEqual(self.amounts()[self.account.id],9000)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow,pending[0].id).state,'pending')

    def test_system_failure_in_partial_batch_rolls_back_prior_successes(self):
        batch,rows=self.save([bank_row('Income','2.00'),bank_row('Expense','-1.00')])
        calls=[]
        def fail_second(*args,**kwargs):
            calls.append(1)
            if len(calls)==2:
                raise RuntimeError('Synthetic batch failure')
            return apply_row(*args,**kwargs)
        with patch('import_repository.apply_row',side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                with session_scope(self.engine) as db:
                    apply_selected(db,batch.id,[r.id for r in rows],{k:v.id for k,v in latest_balances(db).items()},confirmed=True)
        self.assertEqual(self.amounts()[self.account.id],10000)
        with session_scope(self.engine) as db:
            self.assertTrue(all(db.get(ImportRow,r.id).state=='pending' for r in rows))
            self.assertEqual(list(db.scalars(select(ImportMovement))),[])

    def test_other_bank_side_with_different_date_is_not_silently_applied_again(self):
        _, first = self.save([bank_row('To Savings')])
        self.apply(first[0])
        before = self.amounts()
        _, other = self.save([bank_row('From Checking', '10.00', day='2026-01-12')], account=self.savings)
        with self.assertRaises(ValueError):
            self.apply(other[0])
        self.assertEqual(self.amounts(), before)
        with session_scope(self.engine) as db:
            view = review_row(db, db.get(ImportRow, other[0].id))
            self.assertTrue(view['date_conflicts'])

    def test_separate_posted_debits_seven_days_apart_need_no_duplicate_decision(self):
        _,first = self.save([bank_row('To Savings')])
        self.apply(first[0])
        later = bank_row('To Savings', day='2026-01-18')
        later[4] = '80.00'
        batch, rows = self.save([later])
        self.confirm_export(rows[0])
        page = self.client.get(f'/imports/saved/{batch.id}/rows/{rows[0].id}')
        self.assertNotIn(b'Same transfer as this record', page.data)
        self.assertNotIn(b'name="distinct"', page.data)
        self.apply(rows[0])
        self.assertEqual(self.amounts()[self.savings.id], 4000)

    def test_cross_date_review_links_same_bank_side_without_reapplying_it(self):
        _, first = self.save([bank_row('To Savings')])
        reviewed = self.apply(first[0])
        before = self.amounts()
        batch, repeated = self.save([bank_row('To Savings', day='2026-01-12')])
        self.confirm_export(repeated[0])
        path = f'/imports/saved/{batch.id}/rows/{repeated[0].id}'
        page = self.client.get(path)
        self.assertIn(b'2026-01-11', page.data)
        self.assertIn(b'Different transfer. Keep both movements.', page.data)
        self.assertIn(b'Same transfer', page.data)
        self.assertNotRegex(page.data, b'name="action"[^>]*checked')
        refreshed = self.client.post(path, data=dict(token=self.token(path), resolve='yes',
            action=f'cross_date:movement:{reviewed.movement_id}'))
        self.assertNotRegex(refreshed.data, b'name="action"[^>]*checked')
        result = self.client.post(path, data=dict(
            token=self.token(path), action=f'cross_date:movement:{reviewed.movement_id}', confirm_apply='yes'))
        self.assertEqual(result.status_code, 303)
        with session_scope(self.engine) as db:
            saved = db.get(ImportRow, repeated[0].id)
            self.assertEqual((saved.state, saved.duplicate_of_id, saved.movement_id),
                             ('duplicate', first[0].id, reviewed.movement_id))
        self.assertEqual(self.amounts(), before)

    def test_correct_applied_credit_keeps_original_effect_and_debits_source_once(self):
        batch,rows = self.save([bank_row('Miscellaneous Credit','10.00',kind='OTHER')])
        original = self.apply(rows[0])
        path = f'/imports/saved/{batch.id}/rows/{rows[0].id}'
        page = self.client.post(path, data=dict(token=self.token(path), resolve='yes',
            classification='transfer',counterparty_id=self.savings.id))
        self.assertIn(b'will change from $20.00 to $10.00', page.data)
        with session_scope(self.engine) as db:
            before = latest_balances(db)
        fields = {'token':self.token(path),'action':'correct_transfer','confirm_apply':'yes',
                  'counterparty_id':self.savings.id,'balance_'+self.savings.id:before[self.savings.id].id}
        self.assertEqual(self.client.post(path,data=fields).status_code,303)
        with session_scope(self.engine) as db:
            after = latest_balances(db)
            self.assertEqual(after[self.account.id].id,before[self.account.id].id)
            self.assertEqual(after[self.savings.id].amount_cents,1000)
            movement = db.get(ImportMovement,original.movement_id)
            self.assertEqual((movement.kind,movement.source_id,movement.destination_id),
                             ('transfer',self.savings.id,self.account.id))
        with self.assertRaises(ValueError):
            self.apply(rows[0],action='correct_transfer',counterparty_id=self.savings.id)

    def test_reopen_included_charge_and_prefill_bill_without_changing_balances(self):
        batch, rows = self.save([bank_row('Example storage', '-63.00', day='2026-01-09')])
        self.confirm_export(rows[0])
        row_id = rows[0].id
        path = f'/imports/saved/{batch.id}/rows/{row_id}'
        self.assertIn(f'/bills?from_import={row_id}#bill-form'.encode(), self.client.get(path).data)
        draft = self.client.get(f'/bills?from_import={row_id}')
        self.assertEqual(draft.status_code, 200)
        self.assertIn(b'value="Example storage"', draft.data)
        self.assertIn(b'value="63.00"', draft.data)
        self.assertIn(b'name="due_date" value=""', draft.data)
        self.assertEqual(self.apply(rows[0]).state, 'included')
        before = self.amounts()
        fields = dict(token=self.token(path), action='reopen')
        self.assertEqual(self.client.post(path, data=fields).status_code, 400)
        self.assertEqual(self.client.post(path, data={**fields, 'confirm_reopen': 'yes'}).status_code, 303)
        self.assertIn(b'Outcome: <strong>Pending', self.client.get(path).data)
        with session_scope(self.engine) as db:
            audit = db.scalar(select(ImportReviewReopen).where(ImportReviewReopen.row_id == row_id))
            self.assertIn('"state": "included"', audit.previous_review_json)
        self.assertEqual(self.amounts(), before)

    def test_same_bank_side_with_changed_posting_date_requires_distinct_confirmation(self):
        _, first = self.save([bank_row('To Savings')])
        self.apply(first[0])
        before = self.amounts()
        _, repeated = self.save([bank_row('To Savings', day='2026-01-12')])
        with self.assertRaisesRegex(ValueError, 'distinct movement'):
            self.apply(repeated[0])
        self.assertEqual(self.amounts(), before)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(ImportRow, repeated[0].id).state, 'pending')
        self.apply(repeated[0], distinct=True)
        after = self.amounts()
        self.assertEqual(after[self.account.id], before[self.account.id] - 1000)
        self.assertEqual(after[self.savings.id], before[self.savings.id] + 1000)

    def test_new_schema_preserves_populated_legacy_records(self):
        command.downgrade(self.config,'0011_account_transfers')
        with self.engine.connect() as conn:
            balances=conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all()
            accounts=conn.execute(text('SELECT * FROM payment_accounts ORDER BY id')).all()
        command.upgrade(self.config,'head')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT * FROM account_balances ORDER BY id')).all(),balances)
            self.assertEqual(conn.execute(text('SELECT * FROM payment_accounts ORDER BY id')).all(),accounts)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM import_batches')),0)

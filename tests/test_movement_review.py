import csv
from datetime import date
import io
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sqlalchemy import event, text

import tests.test_account_balances as balance_tests
from account_models import PaymentAccount
from account_repository import create_account, rename_account, record_balance, change_funding_policy
from database import session_scope
from movement_review import (account_candidates, identify_file_account, signed_cents,
                             read_movement_csv, build_movement_preview)
from transfer_repository import record_transfer


HEADERS = ['Date', 'Description', 'Type', 'Amount', 'Current balance', 'Status']


def csv_bytes(rows, headers=HEADERS):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(headers)
    writer.writerows(rows)
    return stream.getvalue().encode('utf-8-sig')


def bank_row(description='To Emergency Vault', amount='-10.00', status='Posted', kind='WITHDRAWAL'):
    return ['01/05/2026', description, kind, amount, '90.00', status]


class MovementEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.checking = SimpleNamespace(id='checking', name='SoFi Checking (2695)', kind='account')
        self.savings = SimpleNamespace(id='savings', name='SoFi Savings', kind='account')
        self.vault = SimpleNamespace(id='vault', name='Emergency', kind='vault')
        self.accounts = [self.checking, self.savings, self.vault]

    def preview(self, rows, transfers=()):
        return build_movement_preview(read_movement_csv(csv_bytes(rows)), self.checking, self.accounts, transfers)

    def test_exact_signed_cents_and_invalid_numbers(self):
        for raw, expected in [('-0.10', -10), ('+$1,234.56', 123456), ('0', 0), ('-12.34', -1234)]:
            self.assertEqual(signed_cents(raw), expected)
        for raw in ('NaN', 'Infinity', '1e2', '1.001', '1,23.00', '', '9'*40):
            self.assertIsNone(signed_cents(raw))

    def test_filename_auto_detection_and_ambiguity(self):
        for filename, expected in [('SoFi_Checking-2695.csv', self.checking), ('SoFi Savings-3475.CSV', self.savings),
                                   ('SoFi_Checkings.csv', self.checking), ('SoFiChecking2695.csv', self.checking)]:
            self.assertIs(identify_file_account(filename, self.accounts), expected)
        for filename in ('export.csv', 'Checking-Savings.csv', 'Checking-9999.csv'):
            self.assertIsNone(identify_file_account(filename, self.accounts))
        duplicate = SimpleNamespace(id='other', name='SoFi Savings Account', kind='account')
        self.assertIsNone(identify_file_account('Savings-3475.csv', self.accounts+[duplicate]))

    def test_counterparty_aliases_do_not_guess_a_different_explicit_number(self):
        self.assertEqual(account_candidates('Emergency Vault', self.accounts), [self.vault])
        self.assertEqual(account_candidates('Savings - 3475', self.accounts), [self.savings])
        self.assertEqual(account_candidates('Savings - 7658', self.accounts), [])
        other = SimpleNamespace(id='other', name='Emergency Vault', kind='vault')
        self.assertEqual(account_candidates('Emergency', self.accounts+[other]), [self.vault])

    def test_posted_only_pending_missing_and_unknown_statuses_are_excluded(self):
        result = self.preview([bank_row(status=status) for status in ('Posted', ' Pending ', '', 'Processing')])
        self.assertEqual((result['posted'], result['excluded']), (1, 3))
        self.assertTrue(all(r['issues'] for r in result['rows'][1:]))

    def test_transfer_sign_direction_and_exact_manual_suggestions(self):
        transfer = SimpleNamespace(id=42, transfer_date=date(2026, 1, 5), amount_cents=1000,
                                   source_id='checking', destination_id='vault')
        result = self.preview([bank_row(), bank_row(description='From Emergency Vault', amount='10.00', kind='DEPOSIT'),
                               bank_row(amount='10.00'), bank_row(status='Pending')], [transfer])
        self.assertEqual(result['rows'][0]['matches'], [42])
        self.assertEqual(result['rows'][0]['reported_balance'], 9000)
        self.assertEqual(result['rows'][1]['source'].id, 'vault')
        self.assertTrue(all(not r['matches'] for r in result['rows'][1:]))
        self.assertIn('Description direction conflicts', ' '.join(result['rows'][2]['issues']))

    def test_type_sign_conflict_never_suggests_a_match(self):
        transfer = SimpleNamespace(id=1, transfer_date=date(2026, 1, 5), amount_cents=1000,
                                   source_id='checking', destination_id='vault')
        result = self.preview([bank_row(kind='DEPOSIT')], [transfer])
        self.assertTrue(result['rows'][0]['type_conflict'])
        self.assertEqual(result['rows'][0]['matches'], [])

    def test_roundup_bank_type_identifies_generic_debit_and_flags_positive_sign(self):
        result = self.preview([bank_row(description='Miscellaneous Debit', kind='ROUNDUP'),
                               bank_row(description='Miscellaneous Debit', kind=' roundUp ', amount='1.00'),
                               bank_row(description='Miscellaneous Debit', kind='OTHER')])
        self.assertEqual(result['rows'][0]['kind'], 'Roundup transfer candidate')
        self.assertEqual(result['rows'][1]['kind'], 'Roundup transfer candidate')
        self.assertIn('Roundup sign needs review.', result['rows'][1]['issues'])
        self.assertEqual(result['rows'][2]['kind'], 'Other transaction')

    def test_duplicate_and_ambiguous_manual_candidates_are_kept_for_review(self):
        transfers = [SimpleNamespace(id=index, transfer_date=date(2026, 1, 5), amount_cents=1000,
                                     source_id='checking', destination_id='vault') for index in (1, 2)]
        result = self.preview([bank_row(), bank_row()], transfers)
        self.assertEqual(len(result['rows']), 2)
        self.assertEqual(result['rows'][0]['matches'], [1, 2])
        self.assertTrue(all('Possible duplicate' in ' '.join(r['issues']) for r in result['rows']))

    def test_roundup_unknown_counterparty_and_other_transactions_are_visible(self):
        result = self.preview([bank_row(description='Roundup EXAMPLE STORE', amount='-0.25'),
                               bank_row(description='To Unknown Vault'), bank_row(description='Example Store')])
        self.assertEqual(result['rows'][0]['kind'], 'Roundup transfer candidate')
        self.assertIsNone(result['rows'][0]['destination'])
        self.assertIn('destination', ' '.join(result['rows'][0]['issues']))
        self.assertEqual(result['rows'][2]['kind'], 'Other transaction')

    def test_invalid_rows_are_visible_and_headers_are_normalized(self):
        data = csv_bytes([['bad', 'Example', '', 'NaN', 'bad', '']],
                         [' date ', 'DESCRIPTION', 'Type', 'amount', 'Current balance', 'STATUS'])
        rows = read_movement_csv(data)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]['date'])
        self.assertIsNone(rows[0]['amount'])
        self.assertGreaterEqual(len(rows[0]['issues']), 4)
        missing_status = read_movement_csv(csv_bytes([['2026-01-05', 'Example', '-1']], ['Date','Description','Amount']))
        self.assertFalse(missing_status[0]['posted'])

    def test_bad_headers_encoding_and_limits(self):
        for data in (b'wrong,header\n1,2\n', b'Date,Date,Amount\na,b,1\n', b'\xff'):
            with self.assertRaises(ValueError):
                read_movement_csv(data)
        with patch('movement_review.MAX_ROWS', 1):
            with self.assertRaises(ValueError):
                read_movement_csv(csv_bytes([bank_row(), bank_row()]))
        with patch('movement_review.MAX_BYTES', 1):
            with self.assertRaises(ValueError):
                read_movement_csv(csv_bytes([bank_row()]))


class MovementPreviewRouteTests(unittest.TestCase):
    setUp = balance_tests.AccountBalanceTests.setUp

    def prepare(self):
        with session_scope(self.engine) as db:
            source = db.get(PaymentAccount, self.account.id)
            rename_account(db, source, 'SoFi Checking (2695)')
            change_funding_policy(db, source, 'available', confirmed=True)
            vault = create_account(db, 'Emergency', 'vault', 'Savings')
            before_source = record_balance(db, source, 10000, date(2026, 1, 1))
            before_vault = record_balance(db, vault, 0, date(2026, 1, 1))
            self.transfer = record_transfer(db, source.id, vault.id, 1000, date(2026, 1, 5), 'x'*64,
                                            before_source.id, before_vault.id, confirmed=True)

    def post(self, rows=None, filename='SoFi_Checking-2695.csv', **fields):
        self.client.get('/imports/review')
        with self.client.session_transaction() as cookie:
            token = cookie['movement_review_token']
        data = {'token':token, 'file':(io.BytesIO(csv_bytes(rows or [bank_row()])), filename), **fields}
        return self.client.post('/imports/review', data=data, content_type='multipart/form-data')

    def test_preview_is_read_only_does_not_save_upload_or_contact_sheets(self):
        self.prepare()
        statements = []
        def capture(conn, cursor, statement, params, context, many):
            statements.append(statement.strip().split()[0].upper())
        event.listen(self.engine, 'before_cursor_execute', capture)
        try:
            with patch('account_routes.create_database_engine', return_value=self.engine), \
                 patch('werkzeug.datastructures.FileStorage.save', side_effect=AssertionError('Must not save CSV')), \
                 patch('gspread.authorize', side_effect=AssertionError('Must not connect to Sheets')):
                response = self.post()
            self.assertEqual(response.status_code, 200)
            self.assertIn(('Possible manual transfer: #'+str(self.transfer.id)).encode(), response.data)
            self.assertIn(b'-$10.00', response.data)
            self.assertFalse(set(statements) & {'INSERT','UPDATE','DELETE','CREATE','ALTER','DROP'})
        finally:
            event.remove(self.engine, 'before_cursor_execute', capture)
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM account_transfers')), 1)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM account_balances')), 4)

    def test_unrecognized_filename_asks_for_account_and_explicit_choice_works(self):
        self.prepare()
        self.assertEqual(self.post(filename='export.csv').status_code, 400)
        self.assertEqual(self.post(filename='export.csv', file_account_id=self.account.id).status_code, 200)
        self.assertEqual(self.post(file_account_id='missing').status_code, 400)

    def test_csrf_file_type_and_html_escaping(self):
        self.prepare()
        self.assertEqual(self.client.post('/imports/review', data={}).status_code, 400)
        self.assertEqual(self.post(filename='export.xlsx').status_code, 400)
        response = self.post(rows=[bank_row(description='<script>bad</script>')])
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'&lt;script&gt;bad&lt;/script&gt;', response.data)
        self.assertNotIn(b'<script>bad</script>', response.data)

    def test_pending_and_missing_status_have_no_manual_match_suggestion(self):
        self.prepare()
        response = self.post(rows=[bank_row(status='Pending'), bank_row(status='')])
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'2 excluded by status', response.data)
        self.assertNotIn(b'Possible manual transfer:', response.data)

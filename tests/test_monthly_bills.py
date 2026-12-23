from datetime import date
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from alembic import command
from alembic.config import Config
from flask import Flask
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from account_routes import accounts
from account_repository import create_account, record_balance
from bill_funding_lab import funding_plan, release_funding
from bill_funding_models import BillSetAside, SentBillPayment
from bill_models import BillOccurrence, BillSchedule, SubscriptionSchedule
from bill_repository import create_bill, update_bill
from bill_routes import bills
from database import PROJECT_ROOT, backup_sqlite_database, create_database_engine, session_scope
from debt_bill_repository import save_debt_bill_link
from debt_models import DebtAccount, DebtBalance, DebtBillLink, DebtCyclePlan
from debt_repository import create_debt
from debt_routes import debts
from income_routes import income
from income_repository import create_income_source, create_official_pay_date
from monthly_bill_repository import (enable_monthly_bill, confirm_month_amount,
                                     estimate_amount, amount_basis_text)
from subscription_repository import outgoing_forecast


class MonthlyBillTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.url = 'sqlite:///' + str(self.root / 'synthetic.sqlite3')
        self.config = Config(str(PROJECT_ROOT / 'alembic.ini'))
        self.config.attributes['database_url'] = self.url
        command.upgrade(self.config, 'head')
        self.engine = create_database_engine(self.url)
        self.addCleanup(self.engine.dispose)
        app = Flask(__name__, template_folder=str(PROJECT_ROOT / 'templates'))
        app.config.update(TESTING=True, SECRET_KEY='synthetic', DATABASE_URL=self.url)
        app.add_url_rule('/', endpoint='home', view_func=lambda: 'Upload')
        for blueprint in (income, bills, accounts, debts):
            app.register_blueprint(blueprint)
        self.client = app.test_client()
        with session_scope(self.engine) as db:
            self.seed = create_bill(db, 'Synthetic utility', 5000, date(2027, 4, 30))
        self.path = f'/bills/{self.seed.id}/monthly'

    def enable(self):
        with session_scope(self.engine) as db:
            self.schedule = enable_monthly_bill(db, db.get(BillOccurrence, self.seed.id),
                                                5000, confirmed=True, today=date(2027, 1, 1))

    def test_bills_views_collapse_recurring_rows_and_keep_occurrence_history(self):
        self.enable()
        with session_scope(self.engine) as db:
            outgoing_forecast(db, date(2027, 4, 1), 61)
            subscription = create_bill(db, "Example subscription", 1000, date(2027, 4, 15), kind="subscription")
            subscription_id = subscription.id
            bill_ids = list(db.scalars(select(BillOccurrence.id).where(
                BillOccurrence.bill_schedule_id == self.schedule.id)))
        only_bills = self.client.get("/bills?view=bills").data
        only_subscriptions = self.client.get("/bills?view=subscriptions").data
        all_rows = self.client.get("/bills?view=occurrences").data
        bill_rows = [f'id="bill-{bill_id}"'.encode() for bill_id in bill_ids]
        self.assertEqual(len(bill_rows), 2)
        self.assertEqual(sum(row in only_bills for row in bill_rows), 1)
        self.assertFalse(any(row in only_subscriptions for row in bill_rows))
        self.assertTrue(all(row in all_rows for row in bill_rows))
        self.assertIn(f'id="bill-{subscription_id}"'.encode(), only_subscriptions)
        self.assertNotIn(f'id="bill-{subscription_id}"'.encode(), only_bills)

    def test_rename_recurring_bill_preserves_schedule_and_payment_history(self):
        self.enable()
        with session_scope(self.engine) as db:
            account = create_account(db, "Checking")
            key = f"monthly:{self.schedule.id}:2027-04-01"
            db.add(SentBillPayment(bill_key=key, active_key=key, occurrence_id=self.seed.id,
                                   bill_name=self.seed.name, account_id=account.id,
                                   amount_cents=5000, sent_date=date(2027, 4, 30)))
            db.get(BillSchedule, self.schedule.id).sheets_category = "Utility category"
        self.assertIn(b'#rename-bill', self.client.get("/bills").data)
        page = self.client.get(self.path)
        token = re.search(rb'name="token" value="([^"]+)"', page.data)[1].decode()
        form = dict(token=token, action="rename", name="Renamed utility", previous_name=self.seed.name)
        self.assertEqual(self.client.post(self.path, data=dict(form, previous_name="Stale")).status_code, 400)
        with patch("monthly_bill_repository.date", wraps=date) as app_date:
            app_date.today.return_value = date(2027, 4, 1)
            self.assertEqual(self.client.post(self.path, data=form).status_code, 303)
        self.assertIn(b"Renamed utility", self.client.get("/bills").data)
        self.assertIn(b"Payment history", self.client.get(self.path).data)
        with session_scope(self.engine) as db:
            schedule = db.get(BillSchedule, self.schedule.id)
            payment = db.scalar(select(SentBillPayment))
            charge = db.get(BillOccurrence, self.seed.id)
            self.assertEqual((schedule.name, schedule.sheets_category), ("Renamed utility", "Utility category"))
            self.assertEqual((charge.name, charge.amount_cents), ("Renamed utility", 5000))
            self.assertEqual((payment.occurrence_id, payment.bill_name), (charge.id, self.seed.name))

    def test_edit_recurring_schedule_preserves_paid_charge_and_applies_to_future_bills(self):
        self.enable()
        with session_scope(self.engine) as db:
            old_account = create_account(db, "Old checking")
            new_account = create_account(db, "New checking")
            new_account_id = new_account.id
            key = f"monthly:{self.schedule.id}:2027-04-01"
            db.add(SentBillPayment(bill_key=key, active_key=key, occurrence_id=self.seed.id,
                                  bill_name=self.seed.name, account_id=old_account.id,
                                  amount_cents=5000, sent_date=date(2027, 4, 30)))
            outgoing_forecast(db, date(2027, 5, 1), 31)
        self.assertIn(b'#edit-schedule', self.client.get("/bills").data)
        page = self.client.get(self.path)
        token = re.search(rb'name="token" value="([^"]+)"', page.data)[1].decode()
        with patch("monthly_bill_repository.date", wraps=date) as app_date:
            app_date.today.return_value = date(2027, 4, 1)
            result = self.client.post(self.path, data=dict(
                token=token, action="edit_schedule", due_day="31", previous_due_day="30",
                payment_account_id=new_account_id))
        self.assertEqual(result.status_code, 303)
        with session_scope(self.engine) as db:
            outgoing_forecast(db, date(2027, 6, 1), 61)
            charges = {row.bill_month: row for row in db.scalars(select(BillOccurrence))}
            self.assertIsNone(charges[date(2027, 4, 1)].payment_account_id)
            self.assertEqual(charges[date(2027, 5, 1)].due_date, date(2027, 5, 31))
            self.assertEqual(charges[date(2027, 6, 1)].due_date, date(2027, 6, 30))
            self.assertEqual(charges[date(2027, 7, 1)].due_date, date(2027, 7, 31))
            self.assertEqual(charges[date(2027, 5, 1)].payment_account_id, new_account_id)
            self.assertEqual(db.scalar(select(SentBillPayment)).occurrence_id, self.seed.id)

    def test_track_existing_bill_as_debt_reuses_schedule_and_recorded_payment(self):
        self.enable()
        original = self.confirm(2027, 4, 4500)
        url = f"/bills/{self.seed.id}/track-debt"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'value="45.00"', page.data)
        token = re.search(rb'name="token" value="([^"]+)"', page.data)[1].decode()
        fields = dict(token=token, debt_type="vehicle_loan", apr="8.5", balance="1200",
                      balance_date=date.today().isoformat(), minimum_payment="45")
        self.assertEqual(self.client.post(url, data=fields).status_code, 400)
        saved = self.client.post(url, data={**fields, "confirm": "yes", "original_amount": "2500"})
        self.assertEqual(saved.status_code, 303)
        self.assertEqual(self.client.post(url, data={**fields, "confirm": "yes"}).status_code, 400)
        with session_scope(self.engine) as db:
            debt = db.scalar(select(DebtAccount))
            link = db.scalar(select(DebtBillLink))
            self.assertEqual((debt.name, debt.minimum_payment_cents, debt.next_due_date),
                             ("Synthetic utility", 4500, date(2027, 4, 30)))
            self.assertEqual((link.bill_schedule_id, link.baseline_cents), (self.schedule.id, 5000))
            self.assertEqual(db.get(BillOccurrence, original.id).amount_cents, 4500)
            self.assertEqual(db.scalar(select(DebtBalance)).amount_cents, 120000)
            self.assertEqual(debt.original_amount_cents, 250000)
        page = self.client.get(saved.location)
        terms_token = re.search(rb'name="token" value="([^"]+)"', page.data)[1].decode()
        updated = self.client.post(saved.location, data=dict(
            token=terms_token, action="loan_terms", confirm="yes", original_amount="2500",
            remaining_term_months="65", interest_method="Daily simple interest"))
        self.assertEqual(updated.status_code, 303)
        with session_scope(self.engine) as db:
            debt = db.scalar(select(DebtAccount))
            self.assertEqual((debt.remaining_term_months, debt.interest_method), (65, "Daily simple interest"))
            self.assertEqual(len(db.scalars(select(DebtBalance)).all()), 1)

    def test_sheets_preview_fills_bill_and_subscription_inputs_only(self):
        with session_scope(self.engine) as db:
            create_bill(db, "Example subscription", 1500, date(2027, 4, 20), kind="subscription")
            payment = create_bill(db, "Example card", 20000, date(2027, 4, 12))
            schedule = enable_monthly_bill(db, payment, 20000, confirmed=True)
            debt = create_debt(db, dict(name="Example card", debt_type="credit_card"))
            link = save_debt_bill_link(db, debt.id, schedule.id, 20000, expected_revision=0,
                                       request_key="summary-debt", note="Statement", confirmed=True)
            db.add(DebtCyclePlan(link_id=link.id, bill_month=date(2027, 4, 1), remaining_cents=11200,
                                 extra_cents=9400))
            future_bill = create_bill(db, "Future loan", 7000, date(2027, 5, 12))
            future_schedule = enable_monthly_bill(db, future_bill, 7000, confirmed=True)
            future_schedule.sheets_category = "Future loan category"
            future_debt = create_debt(db, dict(name="Future loan", debt_type="vehicle_loan"))
            save_debt_bill_link(db, future_debt.id, future_schedule.id, 7000, expected_revision=0,
                                request_key="future-summary-debt", note="Statement", confirmed=True)
            create_debt(db, dict(name="Open card", debt_type="credit_card"))
            paid = create_debt(db, dict(name="Paid card", debt_type="credit_card"))
            paid.status = "paid_off"
            create_account(db, "52-Week Plan", purpose="Weekly savings")
        self.client.application.config["BUDGET_WORKBOOK_IDS"] = {"2027": "april-test-workbook-id"}
        sheet = Mock()
        def read_cells(cells, **kwargs):
            if cells in ("H18:N18", "H51:N51"):
                return [["DESCRIPTION", "DUE", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]]
            if cells in ("U18:Y18", "U42:Y42"):
                return [["DESCRIPTION", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]]
            return []
        sheet.get.side_effect = read_cells
        url = "/bills/sheets?month=2027-04"
        with patch("bill_routes.open_budget_worksheet", return_value=sheet):
            preview = self.client.get(url)
            self.assertEqual(preview.status_code, 200)
            self.assertIn(b"Synthetic utility", preview.data)
            self.assertIn(b"Example subscription", preview.data)
            self.assertIn(b"<td>Debt</td><td>19</td><td>Example card</td><td>2027-04-12</td><td>$112.00</td>", preview.data)
            self.assertIn(b"<td>Debt</td><td>20</td><td>Future loan category</td>", preview.data)
            self.assertNotIn(b"Paid card", preview.data)
            self.assertIn(b"<td>Savings</td><td>43</td><td>52-week Plan</td>", preview.data)
            sheet.batch_update.assert_not_called()
            fields = dict(re.findall(r'name="(token|version)" value="([^"]+)"', preview.get_data(as_text=True)))
            self.assertEqual(self.client.post(url, data=fields).status_code, 400)
            self.assertEqual(self.client.post(url, data={**fields, "confirm": "yes"}).status_code, 303)
            bill_date = (date(2027, 4, 30) - date(1899, 12, 30)).days
            subscription_date = (date(2027, 4, 20) - date(1899, 12, 30)).days
            sheet.batch_update.assert_called_once_with([
                {"range": "H19:J19", "values": [["Synthetic utility", bill_date, 50.0]]},
                {"range": "H52:J52", "values": [["Example subscription", subscription_date, 15.0]]},
                {"range": "U19:V19", "values": [["Example card", 112.0]]},
                {"range": "U20:V20", "values": [["Future loan category", ""]]},
                {"range": "U21:V21", "values": [["Open card", ""]]},
                {"range": "U43:V43", "values": [["52-week Plan", ""]]},
            ], raw=True)

    def test_opening_only_keeps_other_sections_unchecked_accounts_and_formulas(self):
        with session_scope(self.engine) as db:
            checking = create_account(db, "Checking")
            record_balance(db, checking, 12000, date(2027, 3, 31), today=date(2027, 4, 1))
        self.client.application.config["BUDGET_WORKBOOK_IDS"] = {"2027": "april-test-workbook-id"}
        sheet = Mock(spreadsheet_id="april-test-workbook-id")
        cells = {"B88:C88": [["ACCOUNT", "INITIAL BAL."]],
                 "B89:B100": [["Checking"], ["Other"], ["Linked"]],
                 "C89:C100": [[75], [90], ["=A1"]]}
        sheet.get.side_effect = lambda key, **kwargs: cells[key]
        url = "/bills/sheets?month=2027-04&setup=1"
        with patch("bill_routes.open_budget_worksheet", return_value=sheet):
            page=self.client.get(url)
            self.assertIn("$75.00",page.text)
            self.assertIn("$120.00",page.text)
            self.assertIn("+45.00",page.text)
            self.assertNotIn("Planned summary changes",page.text)
            form=dict(re.findall(r'name="(token|version)" value="([^"]+)"',page.text))
            form.update(confirm="yes",opening_89="120.00",opening_90="5",opening_91="6")
            self.assertEqual(self.client.post(url,data=form).status_code,400)
            sheet.batch_update.assert_not_called()
            form["update_account"]=["89","91"]
            self.assertEqual(self.client.post(url,data=form).status_code,303)
            sheet.batch_update.assert_called_once_with([{"range":"C89","values":[[120.0]]}],raw=True)
            cells["C89:C100"][0]=[120]
            self.assertEqual(self.client.post(url,data=form).status_code,400)
            sheet.batch_update.assert_called_once()

    def test_set_up_month_uses_pre_month_balances_and_accepts_preview_overrides(self):
        with session_scope(self.engine) as db:
            create_income_source(db, "WSP")
            checking = create_account(db, "Checking")
            create_account(db, "Savings")
            record_balance(db, checking, 12000, date(2027, 3, 31), today=date(2027, 4, 1))
            record_balance(db, checking, 99999, date(2027, 4, 1), today=date(2027, 4, 1))
        self.client.application.config["BUDGET_WORKBOOK_IDS"] = {"2027": "april-test-workbook-id"}
        sheet = Mock(spreadsheet_id="april-test-workbook-id")
        sheet.batch_get.return_value = []
        sheet.get.side_effect = lambda cells, **kwargs: {
            "H18:N18": [["DESCRIPTION", "DUE", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]],
            "B88:C88": [["ACCOUNT", "INITIAL BAL."]],
            "B89:B100": [["Checking"], ["Savings"]],
            "B18:E18": [["DESCRIPTION", "", "DATE", "PLANNED"]],
        }.get(cells, [])
        url = "/bills/sheets?month=2027-04&setup=1&section=opening&section=income&section=bill"
        with patch("bill_routes.open_budget_worksheet", return_value=sheet):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            html = response.get_data(as_text=True)
            self.assertIn('value="120.00"', html)
            self.assertNotIn('value="999.99"', html)
            self.assertIn("No pre-month balance found", html)
            self.assertIn("<td>WSP expense reimbursement</td><td>—</td><td>Blank</td>", html)
            fields = dict(re.findall(r'name="(token|version)" value="([^"]+)"', html))
            saved = self.client.post(url, data={**fields, "confirm": "yes",
                                               "update_account": ["89","90"], "opening_89": "125.50", "opening_90": "20"})
            self.assertEqual(saved.status_code, 303)
        self.assertEqual(sheet.batch_update.call_args.args[0][-3:], [
            {"range": "B19", "values": [["WSP expense reimbursement"]]},
            {"range": "C89", "values": [[125.5]]}, {"range": "C90", "values": [[20.0]]},
        ])

    def test_january_type_carryover_reads_december_cutover_and_preserves_existing_values(self):
        self.client.application.config.update(
            BUDGET_WORKBOOK_IDS={"2027": "january-test-workbook-id"}, BUDGET_DEC_2026_CUTOVER="2026-12-01")
        current = Mock(spreadsheet_id="january-test-workbook-id")
        previous = Mock()
        current.get.side_effect = lambda cells, **kwargs: {
            "B88:C88": [["ACCOUNT", "INITIAL BAL."]],
        }.get(cells, [])
        header = ["DESCRIPTION", "DUE", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]
        expense_header = ["DESCRIPTION", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]
        current.batch_get.return_value = [
            [header, ["Utility"], ["New bill"]],
            [header, ["Utility"]],
            [], [],
            [expense_header, ["Gas", "", "", "", "WANT"], ["Groceries"], ["New expense"],
             ["Pets", "", "", "", '=IF(TRUE,"","")'], ["Clothes"]],
        ]
        previous.batch_get.return_value = [
            [header, ["UTILITY", "", "", "", "", "NEED"]],
            [header, ["Utility", "", "", "", "", "WANT"]],
            [], [],
            [expense_header, ["Pets", "", "", "", "NEED"], ["Groceries", "", "", "", "NEED"],
             ["Gas", "", "", "", "NEED"], ["Clothes"]],
        ]
        url = "/bills/sheets?month=2027-01&setup=1&section=bill&section=subscription&section=expense"
        with patch("bill_routes.open_budget_worksheet", side_effect=lambda _, name, tab, **kw:
                   {"JAN": current, "DEC 26": previous}[tab]):
            preview = self.client.get(url)
            self.assertEqual(preview.status_code, 200)
            self.assertIn(b"Types from the previous month", preview.data)
            current.batch_update.assert_not_called()
            fields = dict(re.findall(r'name="(token|version)" value="([^"]+)"', preview.get_data(as_text=True)))
            form = dict(fields, confirm="yes")
            previous.batch_get.return_value[0][1][-1] = "WANT"
            self.assertEqual(self.client.post(url, data=form).status_code, 400)
            current.batch_update.assert_not_called()
            previous.batch_get.return_value[0][1][-1] = "NEED"
            self.assertEqual(self.client.post(url, data=form).status_code, 303)
        current.batch_update.assert_called_once_with([
            {"range": "M19", "values": [["NEED"]]},
            {"range": "M52", "values": [["WANT"]]},
            {"range": "S20", "values": [["NEED"]]},
        ], raw=True)

    def test_biweekly_debt_fills_blank_planned_cell_and_respects_last_installment(self):
        with session_scope(self.engine) as db:
            debt = create_debt(db, dict(name="Example installment", debt_type="other_installment"))
            debt_id = debt.id
        debt_url = f"/debts/{debt_id}"
        self.assertEqual(self.client.get(debt_url).status_code, 200)
        with self.client.session_transaction() as cookie:
            token = cookie["debt_token_" + debt_id]
        fields = dict(token=token, action="payment_terms", confirm="yes", payment_frequency="biweekly",
                      minimum_payment="26.61", next_due_date="2026-12-21")
        self.assertEqual(self.client.post(debt_url, data=dict(fields, biweekly_last_due_date="2027-03-02")).status_code, 400)
        self.assertEqual(self.client.post(debt_url, data=dict(fields, biweekly_last_due_date="2027-03-29")).status_code, 303)

        self.client.application.config["BUDGET_WORKBOOK_IDS"] = {"2027": "installment-test-workbook-id"}
        sheet = Mock()
        planned = ""
        sheet.get.side_effect = lambda cells, **kwargs: {
            "H18:N18": [["DESCRIPTION", "DUE", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]],
            "U18:Y18": [["DESCRIPTION", "PLANNED", "ACTUAL", "DIFF.", "TYPE"]],
            "U19:V37": [["Example installment", planned]],
        }.get(cells, [])
        with patch("bill_routes.open_budget_worksheet", return_value=sheet):
            january = "/bills/sheets?month=2027-01"
            preview = self.client.get(january).get_data(as_text=True)
            self.assertIn("2027-01-04</td><td>$53.22", preview)
            confirmation = dict(re.findall(r'name="(token|version)" value="([^"]+)"', preview))
            self.assertEqual(self.client.post(january, data=dict(confirmation, confirm="yes")).status_code, 303)
            self.assertIn({"range": "V19", "values": [[53.22]]}, sheet.batch_update.call_args.args[0])
            self.assertIn(b"2027-03-01</td><td>$79.83", self.client.get("/bills/sheets?month=2027-03").data)
            self.assertNotIn(b"Example installment", self.client.get("/bills/sheets?month=2027-04").data)
            planned = "=123"
            self.assertNotIn(b"Example installment", self.client.get(january).data)

    def test_recurring_bill_conversion_preserves_forecast_occurrences(self):
        self.enable()
        with session_scope(self.engine) as db:
            outgoing_forecast(db, date(2027, 4, 1), 95)
            original = {row.id: row.due_date for row in db.scalars(select(BillOccurrence))}
        self.assertIn(b"Change to subscription", self.client.get(self.path).data)
        with self.client.session_transaction() as cookie:
            token = cookie['monthly_bill_token_' + self.seed.id]
        fields = dict(token=token, action="convert_subscription")
        self.assertEqual(self.client.post(self.path, data=fields).status_code, 400)
        response = self.client.post(self.path, data={**fields, "confirm_convert": "yes"})
        self.assertEqual(response.status_code, 303)
        self.assertEqual(self.client.get(response.location).status_code, 200)
        with session_scope(self.engine) as db:
            schedule = db.scalar(select(SubscriptionSchedule))
            self.assertEqual((schedule.frequency, schedule.anchor_date, schedule.amount_cents),
                             ("monthly", date(2027, 4, 30), 5000))
            self.assertIsNone(db.get(BillSchedule, self.schedule.id))
            outgoing_forecast(db, date(2027, 4, 1), 95)
            charges = list(db.scalars(select(BillOccurrence)))
            self.assertEqual({row.id: row.due_date for row in charges}, original)
            self.assertTrue(all(row.kind == "subscription" and row.subscription_schedule_id == schedule.id
                                for row in charges))

    def confirm(self, year, month, amount, today=date(2027, 3, 31), **kwargs):
        with session_scope(self.engine) as db:
            return confirm_month_amount(db, db.get(BillSchedule, self.schedule.id),
                                        date(year, month, 1), amount, confirmed=True, today=today, **kwargs)

    def test_explicit_opt_in_and_idempotent_monthly_forecast(self):
        with session_scope(self.engine) as db:
            self.assertEqual(len(outgoing_forecast(db, date(2027, 4, 1), 365)['rows']), 1)
        self.enable()
        with session_scope(self.engine) as db:
            first = outgoing_forecast(db, date(2027, 4, 1), 365)
            self.assertEqual(len(first['rows']), 12)
            self.assertEqual(first['total'], 60000)
            self.assertEqual(len(outgoing_forecast(db, date(2027, 4, 1), 365)['rows']), 12)
            self.assertTrue(all(r.amount_confirmed_at is None for r in first['rows']))
            self.assertTrue(all(r.amount_basis == 'starting' for r in first['rows']))

    def test_previous_three_calendar_months_excludes_estimates_and_old_history(self):
        self.enable()
        self.confirm(2026, 12, 99999)
        self.confirm(2027, 1, 10000)
        self.confirm(2027, 2, 20000)
        with session_scope(self.engine) as db:
            schedule = db.get(BillSchedule, self.schedule.id)
            self.assertEqual(estimate_amount(db, schedule, date(2027, 4, 1)), (15000, 'history_2'))
            self.assertEqual(estimate_amount(db, schedule, date(2027, 5, 1)), (20000, 'history_1'))
            self.assertEqual(estimate_amount(db, schedule, date(2027, 6, 1)), (5000, 'starting'))
        self.confirm(2027, 3, 30000)
        with session_scope(self.engine) as db:
            schedule = db.get(BillSchedule, self.schedule.id)
            self.assertEqual(estimate_amount(db, schedule, date(2027, 4, 1)), (20000, 'history_3'))

    def test_zero_half_cent_rounding_and_year_boundary(self):
        self.enable()
        self.confirm(2026, 11, 0)
        self.confirm(2026, 12, 1)
        with session_scope(self.engine) as db:
            self.assertEqual(estimate_amount(db, db.get(BillSchedule, self.schedule.id), date(2027, 1, 1)),
                             (1, 'history_2'))

    def test_history_correction_updates_future_estimates_but_preserves_today_past_and_confirmed(self):
        self.enable()
        with session_scope(self.engine) as db:
            outgoing_forecast(db, date(2027, 4, 1), 150)
        self.confirm(2027, 5, 12345, today=date(2027, 4, 30))
        self.confirm(2027, 3, 9000, today=date(2027, 4, 30))
        with session_scope(self.engine) as db:
            rows = {r.bill_month.month: r for r in db.scalars(select(BillOccurrence).where(
                BillOccurrence.bill_schedule_id == self.schedule.id))}
            self.assertEqual(rows[4].amount_cents, 5000)  # due today: retain earlier estimate
            self.assertEqual(rows[5].amount_cents, 12345)  # explicit future confirmation
            self.assertEqual(rows[6].amount_cents, 10673)  # March + May, half-cent up
            self.assertEqual(rows[7].amount_cents, 12345)  # April unconfirmed, May confirmed
        self.confirm(2027, 3, 10000, today=date(2027, 4, 30))
        with session_scope(self.engine) as db:
            june = db.scalar(select(BillOccurrence).where(BillOccurrence.bill_schedule_id == self.schedule.id,
                                                         BillOccurrence.bill_month == date(2027, 6, 1)))
            self.assertEqual(june.amount_cents, 11173)

    def test_confirm_existing_bill_is_explicit_same_month_and_preserves_identity(self):
        self.enable()
        with session_scope(self.engine) as db:
            old = create_bill(db, 'Manually entered old utility', 1234, date(2027, 2, 12))
            identity = old.id, old.created_at, old.due_date
        confirmed = self.confirm(2027, 2, 2345, existing_bill_id=old.id)
        self.assertEqual((confirmed.id, confirmed.created_at, confirmed.due_date), identity)
        self.assertEqual(confirmed.amount_basis, 'confirmed')
        with self.assertRaises(ValueError):
            self.confirm(2027, 3, 3456, existing_bill_id=old.id)
        with session_scope(self.engine) as db:
            duplicate = create_bill(db, 'Duplicate same month', 100, date(2027, 2, 2))
        with self.assertRaises(ValueError):
            self.confirm(2027, 2, 100, existing_bill_id=duplicate.id)

    def test_other_bill_history_never_contributes_and_duplicate_month_is_constrained(self):
        self.enable()
        with session_scope(self.engine) as db:
            other = create_bill(db, 'Other utility', 100, date(2027, 3, 15))
            other_schedule = enable_monthly_bill(db, other, 100, confirmed=True)
            confirm_month_amount(db, other_schedule, date(2027, 3, 1), 99999, confirmed=True)
            self.assertEqual(estimate_amount(db, db.get(BillSchedule, self.schedule.id), date(2027, 4, 1)),
                             (5000, 'starting'))
        with self.assertRaises(IntegrityError):
            with session_scope(self.engine) as db:
                duplicate = create_bill(db, 'Duplicate month', 1, date(2027, 4, 10))
                duplicate.bill_schedule_id, duplicate.bill_month = self.schedule.id, date(2027, 4, 1)

    def test_failed_confirmation_rolls_back_new_history_and_recalculation(self):
        self.enable()
        with self.assertRaises(RuntimeError):
            with session_scope(self.engine) as db:
                confirm_month_amount(db, db.get(BillSchedule, self.schedule.id), date(2027, 3, 1),
                                     9999, confirmed=True, today=date(2027, 1, 1))
                raise RuntimeError('Synthetic write failure')
        with session_scope(self.engine) as db:
            rows = list(db.scalars(select(BillOccurrence)))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].amount_cents, 5000)
            self.assertIsNone(rows[0].amount_confirmed_at)

    def test_route_validation_tokens_history_and_forecast_basis(self):
        self.assertEqual(self.client.post(self.path, data={}).status_code, 400)
        self.client.get(self.path)
        with self.client.session_transaction() as cookie:
            token = cookie['monthly_bill_token_' + self.seed.id]
        fields = dict(token=token, starting_estimate='50', confirm='yes')
        self.assertEqual(self.client.post(self.path, data={**fields, 'starting_estimate': 'bad'}).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=fields).status_code, 303)
        self.assertEqual(self.client.post(self.path, data=fields).status_code, 400)
        self.client.get(self.path)
        with self.client.session_transaction() as cookie:
            token = cookie['monthly_bill_token_' + self.seed.id]
        values = dict(token=token, month='2027-03', amount='12.34', confirm='yes')
        self.assertEqual(self.client.post(self.path, data={**values, 'month': 'bad'}).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=values).status_code, 303)
        html = self.client.get(self.path)
        self.assertIn(b'Confirmed amount (not payment status)', html.data)
        self.assertIn(b'available history (1 of previous 3 months)', html.data)
        self.assertEqual(self.client.get('/bills/missing/monthly').status_code, 404)

    def test_validation_and_direct_edit_guard(self):
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                enable_monthly_bill(db, db.get(BillOccurrence, self.seed.id), 1)
        self.enable()
        for amount in (None, -1, True, 1.5):
            with self.assertRaises(ValueError):
                self.confirm(2027, 3, amount)
        with self.assertRaises(ValueError):
            with session_scope(self.engine) as db:
                old = db.get(BillOccurrence, self.seed.id)
                update_bill(db, old, old.name, old.amount_cents, old.due_date)

    def test_backup_preserves_schedule_confirmation_and_guarded_downgrade(self):
        self.enable()
        self.confirm(2027, 3, 4321)
        backup = self.root / 'backup.sqlite3'
        backup_sqlite_database(self.engine, backup)
        restored = create_database_engine('sqlite:///' + str(backup))
        try:
            with session_scope(restored) as db:
                schedule = db.get(BillSchedule, self.schedule.id)
                self.assertEqual(estimate_amount(db, schedule, date(2027, 4, 1)), (4321, 'history_1'))
                historical = db.scalar(select(BillOccurrence).where(BillOccurrence.bill_month == date(2027, 3, 1)))
                self.assertIsNotNone(historical.amount_confirmed_at)
            with restored.connect() as conn:
                self.assertEqual(conn.scalar(text('PRAGMA integrity_check')), 'ok')
                self.assertEqual(conn.execute(text('PRAGMA foreign_key_check')).all(), [])
        finally:
            restored.dispose()
        with self.assertRaises(RuntimeError):
            command.downgrade(self.config, '0007_subscription_schedules')
        with self.engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT version_num FROM alembic_version')), '0045_subscription_savings')

    def test_migration_preserves_old_columns_and_starts_unconfirmed(self):
        command.downgrade(self.config, '0007_subscription_schedules')
        with self.engine.connect() as conn:
            columns = ','.join(row[1] for row in conn.execute(text('PRAGMA table_info(bill_occurrences)')))
            before = conn.execute(text('SELECT '+columns+' FROM bill_occurrences')).all()
        command.upgrade(self.config, 'head')
        with self.engine.connect() as conn:
            self.assertEqual(conn.execute(text('SELECT '+columns+' FROM bill_occurrences')).all(), before)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM bill_schedules')), 0)
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM bill_occurrences WHERE amount_confirmed_at IS NOT NULL OR bill_schedule_id IS NOT NULL')), 0)

    def test_new_bill_entry_monthly_and_short_month_anchor(self):
        self.client.get('/bills')
        with self.client.session_transaction() as cookie:
            token = cookie['bill_form_token']
        values = dict(token=token, kind='bill', name='Monthly example', amount='10.01',
                      due_date='2027-01-31', funding_buffer_days='0', recurrence='monthly')
        self.assertEqual(self.client.post('/bills', data={**values, 'recurrence': 'weekly'}).status_code, 400)
        self.assertEqual(self.client.post('/bills', data=values).status_code, 303)
        with session_scope(self.engine) as db:
            rows = [r for r in outgoing_forecast(db, date(2027, 1, 1), 90)['rows']
                    if r.name == 'Monthly example']
            self.assertEqual([r.due_date for r in rows], [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)])
            self.assertEqual([r.amount_cents for r in rows], [1001, 1001, 1001])
            self.assertTrue(all(r.amount_confirmed_at is None for r in rows))

    def test_confirmation_metadata_and_schedule_kind_are_database_constrained(self):
        self.enable()
        for statement in ("amount_basis='confirmed'", "amount_confirmed_at='2027-01-01'",
                          "kind='subscription'", "bill_month=NULL"):
            with self.assertRaises(IntegrityError):
                with self.engine.begin() as conn:
                    conn.execute(text('UPDATE bill_occurrences SET '+statement+' WHERE id=:id'), {'id': self.seed.id})

    def test_yearly_regular_bill_repeats_in_its_renewal_month_only(self):
        self.client.get('/bills')
        with self.client.session_transaction() as cookie:
            token = cookie['bill_form_token']
        response = self.client.post('/bills', data=dict(token=token, kind='bill', name='Registration',
            amount='240', due_date='2027-04-30', funding_buffer_days='3', recurrence='yearly'))
        self.assertEqual(response.status_code, 303)
        self.assertIn(b'aria-label="Annual history and amount for ', self.client.get('/bills').data)
        with session_scope(self.engine) as db:
            rows = outgoing_forecast(db, date(2027, 5, 2), 365)['rows']
            self.assertEqual([(row.due_date, row.amount_cents) for row in rows if row.name == 'Registration'],
                             [(date(2028, 4, 30), 24000)])

    def test_last_owed_month_keeps_history_and_set_asides_but_stops_future_funding(self):
        self.enable()
        with session_scope(self.engine) as db:
            account = create_account(db, "Example savings")
            payroll = create_income_source(db, "Example pay")
            for day in (date(2027, 5, 21), date(2027, 6, 18), date(2027, 7, 2)):
                create_official_pay_date(db, payroll.id, day)
            charges = outgoing_forecast(db, date(2027, 4, 1), 100)["rows"]
            june = next(row for row in charges if row.bill_month == date(2027, 6, 1))
            june_key = f"monthly:{self.schedule.id}:{june.bill_month}"
            db.add(BillSetAside(account_id=account.id, bill_key=june_key, bill_name=june.name,
                               amount_cents=3000, kept_cents=3000))
            sent_key = f"monthly:{self.schedule.id}:2027-05-01"
            db.add(SentBillPayment(bill_key=sent_key, active_key=sent_key, bill_name=june.name,
                                   account_id=account.id, amount_cents=5000, sent_date=date(2027, 5, 14)))
            june_id = june.id

        def token():
            self.client.get(self.path)
            with self.client.session_transaction() as cookie:
                return cookie[f"monthly_bill_token_{self.seed.id}"]

        form = dict(action="stop_recurrence", token=token(), last_owed_month="2027-05",
                    previous_last_owed_month="")
        self.assertEqual(self.client.post(self.path, data=form).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(form, confirm_stop="yes")).status_code, 303)
        stale = self.client.post(self.path, data=dict(form, token=token(), confirm_stop="yes",
                                                    last_owed_month="2027-06"))
        self.assertEqual(stale.status_code, 400)
        self.assertIn(b"last owed month changed", stale.data)
        history = self.client.get(self.path).data
        self.assertIn(b"Last owed billing month: May 2027", history)
        self.assertIn(b"After last owed month", history)
        self.assertIn(b"Payment history", history)
        self.assertIn(b"2027-05-14", history)
        with session_scope(self.engine) as db:
            self.assertEqual([row.due_date for row in outgoing_forecast(db, date(2027, 4, 1), 180)["rows"]],
                             [date(2027, 4, 30), date(2027, 5, 30)])
            later = db.get(BillOccurrence, june_id)
            self.assertEqual((later.amount_cents, later.funding_needed_cents), (5000, 0))
            plan = funding_plan(db, "next", "", today=date(2027, 5, 25))
            self.assertFalse(plan["groups"] or plan["unassigned"])
            active = plan["active"][0]
            self.assertEqual((active.bill_key, active.amount_cents, active.released_at), (june_key, 3000, None))
            self.assertEqual(plan["pending"][0].bill_key, sent_key)
            plan = funding_plan(db, "current", "")
            release_funding(db, cycle="current", default_id="", version=plan["version"],
                            allocation_id=str(active.id))
            self.assertIsNotNone(active.released_at)

    def test_yearly_stop_requires_renewal_month_and_excludes_the_following_year(self):
        with session_scope(self.engine) as db:
            schedule = enable_monthly_bill(db, db.get(BillOccurrence, self.seed.id), 5000,
                                           confirmed=True, frequency="yearly")
        self.client.get(self.path)
        with self.client.session_transaction() as cookie:
            token = cookie[f"monthly_bill_token_{self.seed.id}"]
        values = dict(token=token, action="stop_recurrence", previous_last_owed_month="", confirm_stop="yes")
        self.assertEqual(self.client.post(self.path, data=dict(values, last_owed_month="2028-05")).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(values, last_owed_month="2028-04")).status_code, 303)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(BillSchedule, schedule.id).last_owed_month, date(2028, 4, 1))
            last = outgoing_forecast(db, date(2028, 4, 1), 60)
            later = outgoing_forecast(db, date(2029, 4, 1), 60)
            self.assertEqual([row.due_date for row in last["rows"]], [date(2028, 4, 30)])
            self.assertEqual(later["rows"], [])

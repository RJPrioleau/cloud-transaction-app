from datetime import date
import re
import unittest
from unittest.mock import Mock, patch

from gspread.utils import a1_to_rowcol

from database import session_scope
from debt_repository import create_debt, record_debt_balance
from debt_routes import debts
import tests.test_account_balances as account_tests


class DebtSnowballSheetTests(unittest.TestCase):
    def setUp(self):
        account_tests.AccountBalanceTests.setUp(self)
        app = self.client.application
        app.register_blueprint(debts)
        app.config.update(BUDGET_CREDENTIALS_FILE="synthetic.json", BUDGET_SPREADSHEET_NAME="Test workbook")
        self.path = "/debts/snowball-sheet"
        self.cells = [[""] * 85 for _ in range(25)]
        self.cells[1][1] = "DEBT SNOWBALL"
        self.cells[21][1] = "EXTRA MONTHLY PAYMENT"
        for offset in range(20):
            for index, label in enumerate(("BALANCE", "MIN. PAYMENT", "INTEREST RATE"), 18):
                self.cells[index][6 + offset * 4] = label
        self.cells[5][6] = "Old worksheet debt name"
        self.cells[19][8] = 80
        self.cells[5][10] = "Unrelated debt"
        self.cells[21][3] = 37
        self.cells[24][2] = "=SUM(1,2)"
        self.sheet = Mock(title="DEBT SNOWBALL", spreadsheet_id="test-book", id=123,
                          url="https://docs.google.com/spreadsheets/d/test-book/edit#gid=123")
        self.sheet.get.return_value = self.cells
        self.sheet.batch_update.side_effect = self.apply_updates
        opener = patch("debt_routes.open_snowball_sheet", return_value=("Test workbook", self.sheet))
        self.open_sheet = opener.start()
        self.addCleanup(opener.stop)
        with session_scope(self.engine) as db:
            self.debt = create_debt(db, dict(name="App loan", debt_type="vehicle_loan", apr="12.3456"))
            record_debt_balance(db, self.debt.id, 25000, date.today(), "Example")

    def apply_updates(self, changes, *, raw):
        self.assertTrue(raw)
        for item in changes:
            row, column = a1_to_rowcol(item["range"])
            self.cells[row - 1][column - 1] = item["values"][0][0]

    def form(self):
        page = self.client.get(self.path)
        self.assertEqual(page.status_code, 200, page.data)
        with self.client.session_transaction() as cookie:
            token = cookie["snowball_sheet_token"]
        version = re.search(rb'name="version" value="([a-f0-9]+)"', page.data).group(1).decode()
        return page, dict(token=token, version=version)

    def test_link_existing_slot_and_confirm_only_reviewed_input_updates(self):
        page, form = self.form()
        self.assertIn(b"Old worksheet debt name", page.data)
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="link", slot=1, debt_id=self.debt.id)).status_code, 303)
        self.sheet.batch_update.assert_not_called()
        page, form = self.form()
        self.assertIn(b"12.3456%", page.data)
        self.assertIn(b"$80.00", page.data)
        self.assertIn(b"Missing", page.data)
        self.assertEqual(self.client.post(self.path, data=dict(form, action="update")).status_code, 400)
        self.cells[18][8] = 100
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="update", confirm="yes")).status_code, 400)
        self.sheet.batch_update.assert_not_called()
        _, form = self.form()
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="update", confirm="yes")).status_code, 303)
        updates = self.sheet.batch_update.call_args.args[0]
        self.assertEqual({item["range"]: item["values"][0][0] for item in updates},
                         {"G6": "App loan", "I19": 250, "I21": .123456})
        self.assertEqual(self.cells[19][8], 80)
        self.assertEqual(self.cells[5][10], "Unrelated debt")
        self.assertEqual(self.cells[21][3], 37)
        self.assertEqual(self.cells[24][2], "=SUM(1,2)")
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="update", confirm="yes")).status_code, 400)
        _, form = self.form()
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="unlink", debt_id=self.debt.id)).status_code, 303)
        self.assertEqual(self.sheet.batch_update.call_count, 1)

    def test_formula_input_blocks_link_and_sandbox_never_opens_workbook(self):
        self.cells[18][8] = "=SUM(1,2)"
        _, form = self.form()
        self.assertEqual(self.client.post(self.path, data=dict(
            form, action="link", slot=1, debt_id=self.debt.id)).status_code, 400)
        self.sheet.batch_update.assert_not_called()
        self.open_sheet.reset_mock()
        self.client.application.config["SANDBOX_WORKSPACE"] = object()
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.open_sheet.assert_not_called()

    def test_annual_preview_keeps_workbook_selected_after_confirmation(self):
        self.client.application.config["BUDGET_WORKBOOK_IDS"] = {"2027": "test-book"}
        path = self.path + "?year=2027"
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.open_sheet.assert_called_once_with("synthetic.json", "test-book", None, write=False)
        with self.client.session_transaction() as cookie:
            token = cookie["snowball_sheet_token"]
        version = re.search(rb'name="version" value="([a-f0-9]+)"', page.data)[1].decode()
        result = self.client.post(path, data=dict(token=token, version=version, action="link",
                                                  slot=1, debt_id=self.debt.id))
        self.assertEqual(result.status_code, 303)
        self.assertEqual(result.location, path)

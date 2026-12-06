from datetime import date
import re
from unittest.mock import Mock, patch

from expense_budget import EXPENSE_HEADERS
from expense_routes import expenses
from tests import test_account_balances
import unittest


class JanuaryDate(date):
    @classmethod
    def today(cls):
        return cls(2027, 1, 10)


class ExpenseBudgetTests(unittest.TestCase):
    def setUp(self):
        test_account_balances.AccountBalanceTests.setUp(self)
        app = self.client.application
        app.register_blueprint(expenses)
        app.config["BUDGET_WORKBOOK_IDS"] = {"2027": "january-test-workbook-id", "2026": "previous-test-workbook-id"}
        clock = patch("expense_routes.date", JanuaryDate)
        clock.start()
        self.addCleanup(clock.stop)
        self.path = "/expenses?month=2027-01"
        self.token = test_account_balances.AccountBalanceTests.token(self, self.path, "expense_budget_token")

    def post(self, action, path=None, **fields):
        return self.client.post(path or self.path, data=dict(token=self.token, action=action, **fields))

    def test_zero_tracks_actual_without_an_over_budget_flag_or_planned_cell(self):
        self.assertEqual(self.post("add", name="Gas", amount="0").status_code, 303)
        self.assertEqual(self.post("save_month", target_1="0").status_code, 303)
        sheet = Mock()
        sheet.get.side_effect = lambda cells, **kwargs: {
            "O18:S18": [EXPENSE_HEADERS], "O19:Q64": [["Gas", "", 50]], "O19:P64": [],
        }[cells]
        with patch("expense_routes.open_budget_worksheet", return_value=sheet):
            actual = self.client.get(self.path + "&view=actuals")
            self.assertIn(b"$50.00", actual.data)
            self.assertIn(b"No budget set", actual.data)
            self.assertNotIn(b"$50.00 over", actual.data)
            self.assertIn(b'data-amount="47.50"', actual.data)
            preview = self.client.get(self.path + "&view=sheet")
            version = re.search(r'name="version" value="([^"]+)"', preview.get_data(as_text=True))[1]
            self.assertEqual(self.post("write_sheet", version=version, confirm="yes").status_code, 303)
            sheet.batch_update.assert_called_once_with([{"range": "O19:P19", "values": [["Gas", ""]]}], raw=True)

    def test_plan_suggestion_and_confirmed_sheet_update(self):
        self.assertEqual(self.post("add", name="Gas", amount="400.00").status_code, 303)
        self.assertEqual(self.post("add", name=" GAS ", amount="10.00").status_code, 400)
        self.assertEqual(self.post("save_month", target_1="380.00").status_code, 303)
        self.assertEqual(self.post("default", category=1, amount="425.00").status_code, 303)
        self.assertIn(b'value="380.00"', self.client.get(self.path).data)
        self.assertIn(b'value="425.00"', self.client.get("/expenses?month=2027-02").data)

        saved = [["Unrelated", 15], ["Gas", 400]]
        sheets = {}
        for month, actual in (("JAN", 390), ("DEC", 430), ("NOV", 410), ("OCT", 360)):
            sheet = Mock()
            sheet.get.side_effect = lambda cells, actual=actual, **kwargs: {
                "O18:S18": [EXPENSE_HEADERS], "O19:Q64": [["Gas", 400, actual]], "O19:P64": saved,
            }[cells]
            sheets[month] = sheet
        with patch("expense_routes.open_budget_worksheet",
                   side_effect=lambda credentials, name, month, **kwargs: sheets[month]):
            actual_page = self.client.get(self.path + "&view=actuals&reduction=5")
            self.assertEqual(actual_page.status_code, 200)
            self.assertIn(b"$10.00 over", actual_page.data)
            self.assertIn(b'data-amount="380.00"', actual_page.data)
            preview_path = self.path + "&view=sheet"
            preview = self.client.get(preview_path)
            self.assertEqual(preview.status_code, 200)
            sheets["JAN"].batch_update.assert_not_called()
            version = re.search(r'name="version" value="([^"]+)"', preview.get_data(as_text=True))[1]
            self.assertEqual(self.post("write_sheet", preview_path, version=version).status_code, 400)
            self.assertEqual(self.post("write_sheet", preview_path, version=version, confirm="yes").status_code, 303)
            sheets["JAN"].batch_update.assert_called_once_with(
                [{"range": "P20", "values": [[380.0]]}], raw=True)
        self.assertEqual(self.post("retire", category=1).status_code, 303)
        self.assertIn(b'value="380.00"', self.client.get(self.path).data)
        self.assertNotIn(b'name="target_1"', self.client.get("/expenses?month=2027-02").data)

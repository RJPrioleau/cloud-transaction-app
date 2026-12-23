import csv
from datetime import date, datetime
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import app
from alembic import command
from alembic.config import Config
from category_rules import category_choices, load_rules
from database import PROJECT_ROOT
from workbook_routing import annual_destination, destination_workbook_year


class UploadRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_home_page_shows_upload_form(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'action="/upload"', response.data)
        self.assertIn(b'multipart/form-data', response.data)

    def test_cycle_completion_requires_every_clearance_and_receipt(self):
        row = dict(annual_target=None, earlier=False, amount_cents=1000, remaining=0,
                   sent=SimpleNamespace(id=12, cleared_at=datetime(2026,12,7)))
        plan = dict(payday=date(2026,12,4),cutoff=date(2026,12,18),groups={"checking":[row]},
                    unassigned=[],posted_ids=set())
        with patch("app.funding_plan",return_value=plan):
            self.assertNotIn(b"Cycle complete",self.client.get("/").data)
            plan["posted_ids"].add(12)
            self.assertIn(b"Cycle complete",self.client.get("/").data)
            self.assertNotIn(b"Cycle complete",self.client.get("/?cycle=next").data)
            plan["unassigned"].append(dict(row,sent=None))
            self.assertNotIn(b"Cycle complete",self.client.get("/").data)
            plan["unassigned"].clear()
            plan["groups"].clear()
            self.assertNotIn(b"Cycle complete",self.client.get("/").data)

    def test_dashboard_shows_cycle_progress_and_next_funding(self):
        due = dict(annual_target=None, earlier=False, amount_cents=1000, remaining=500, sent=None)
        sent = dict(due, sent=SimpleNamespace(cleared_at=None))
        posted = dict(due, sent=SimpleNamespace(cleared_at=datetime(2026, 12, 7)))
        plan = dict(payday=date(2026, 12, 4), cutoff=date(2026, 12, 18),
                    groups={"checking": [due, sent, posted]}, unassigned=[
                        dict(due, earlier=True), dict(due, annual_target={"due_now": False}),
                    ])
        with patch("app.funding_plan", return_value=plan) as build:
            current = self.client.get("/").data
            self.assertEqual(build.call_args.args[1], "current")
            self.assertIn(b"<strong>3</strong> payments in this cycle", current)
            for css_class in (b"action-count", b"sent-count", b"posted-count"):
                self.assertIn(b'class="' + css_class + b'">1</strong>', current)
            self.assertIn(b"1 still open from earlier funding deadlines", current)

            previous = self.client.get("/?cycle=previous").data
            self.assertEqual(build.call_args.args[1], "previous")
            self.assertIn(b"Previous pay cycle", previous)
            self.assertIn(b"/bills/lab?cycle=previous", previous)
            self.assertNotIn(b"Next pay cycle preview", previous)
            upcoming = self.client.get("/?cycle=next").data
            self.assertEqual(build.call_args.args[1], "next")
            self.assertIn(b"Next pay cycle preview", upcoming)
            self.assertIn(b"<strong>1</strong> expected to need funding", upcoming)

    def test_december_cutover_routes_to_the_next_workbook_and_keeps_earlier_dates(self):
        config = dict(BUDGET_WORKBOOK_IDS={"2026": "december-test-workbook-id", "2027": "january-test-workbook-id"},
                      BUDGET_DEC_2026_CUTOVER="2026-12-05")
        earlier = annual_destination(config, date(2026, 12, 4))
        cutover = annual_destination(config, date(2026, 12, 5))
        january = annual_destination(config, date(2027, 1, 1))
        self.assertEqual((earlier.workbook_id, earlier.month), ("december-test-workbook-id", "DEC"))
        self.assertEqual((cutover.workbook_id, cutover.month), (january.workbook_id, "DEC 26"))
        self.assertEqual(annual_destination(config, datetime(2026, 12, 5, 12)), cutover)
        self.assertEqual(destination_workbook_year(cutover, date(2026, 12, 5)), 2027)

    def test_unmatched_upload_reviews_only_new_rows_and_can_remember_one_rule(self):
        sheet = Mock()
        duplicate = [""] * 16
        duplicate[7], duplicate[10], duplicate[14], duplicate[15] = (
            "01/04/2027", "3.00", "SoFi Checking (2695)", "Unmatched duplicate")
        sheet.get_all_values.return_value = [[""]] * 68 + [duplicate]

        def upload(rows):
            return self.client.post("/upload", data={
                "file": (io.BytesIO(("Date,Description,Amount\n" + rows).encode()), "SoFi Checking-2695.csv"),
            })

        original = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            db_url = "sqlite:///" + str(Path(temporary) / "review.sqlite3")
            config = Config(str(PROJECT_ROOT / "alembic.ini"))
            config.attributes["database_url"] = db_url
            command.upgrade(config, "head")
            try:
                os.chdir(temporary)
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"), patch.dict(
                        app.config, DATABASE_URL=db_url, BUDGET_WORKBOOK_IDS={"2027": "january-test-workbook-id"}), patch(
                        "app.open_budget_worksheet", return_value=sheet):
                    preview = upload("01/01/2027,SHELL GAS,-10.00\n01/02/2027,Corner Mart 123,-5.00\n"
                                     "01/03/2027,One-off store,-2.00\n01/04/2027,Unmatched duplicate,-3.00\n")
                    self.assertIn(b"Review unmatched transactions", preview.data)
                    self.assertNotIn(b"SHELL GAS", preview.data)
                    self.assertNotIn(b"Unmatched duplicate", preview.data)
                    sheet.batch_update.assert_not_called()
                    key = re.search(rb'name="key" value="([^"]+)"', preview.data)[1].decode()
                    values = dict(key=key, category_1="Groceries", prefix_1="Corner Mart", remember_1="yes")
                    self.assertEqual(self.client.post("/upload/review", data=values).status_code, 400)
                    sheet.batch_update.assert_not_called()
                    values["category_2"] = "Household"
                    values["add_category_2"] = "yes"
                    result = self.client.post("/upload/review", data=values)
                    self.assertIn(b"Processed 4 transactions", result.data)
                    self.assertIn({"range": "I70:I72", "values": [["Gas"], ["Groceries"], ["Household"]]},
                                  sheet.batch_update.call_args.args[0])
                    self.assertEqual([(row.prefix, row.category) for row in load_rules(db_url)],
                                     [("corner mart", "Groceries")])
                    self.assertEqual(category_choices(db_url), {"Household"})
                    self.assertEqual(self.client.post("/upload/review", data=values).status_code, 400)
                    future = upload("01/05/2027,CORNER MART 999,-8.00\n")
                    self.assertIn(b"Processed 1 transactions", future.data)
                    self.assertIn({"range": "I70:I70", "values": [["Groceries"]]}, sheet.batch_update.call_args.args[0])
            finally:
                os.chdir(original)
    def test_mixed_posted_years_are_preflighted_and_written_separately(self):
        workbook_ids = {"2026": "december-test-workbook-id", "2027": "january-test-workbook-id"}
        december, january = Mock(), Mock()
        december.get_all_values.return_value = []
        january.get_all_values.return_value = []
        source = (
            b"Date,Posted Date,Description,Amount,Status\n"
            b"01/02/2027,01/02/2027,SHELL JAN,-10.00,Posted\n"
            b"12/28/2026,12/30/2026,SHELL DEC,-12.00,Posted\n"
            b"12/30/2026,01/03/2027,SHELL PENDING,-15.00,Pending\n"
        )

        def upload():
            return self.client.post("/upload", data={
                "month": "AUTO", "file": (io.BytesIO(source), "SoFi Checking-2695.csv"),
            })

        original_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary_directory:
            try:
                os.chdir(temporary_directory)
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"), patch.dict(
                        app.config, BUDGET_WORKBOOK_IDS=workbook_ids, BUDGET_DEC_2026_CUTOVER=None
                ), patch("app.open_budget_worksheet") as open_sheet:
                    open_sheet.side_effect = [december, RuntimeError("Month unavailable")]
                    self.assertIn(b"Could not open 2027 budget workbook / JAN", upload().data)
                    december.batch_update.assert_not_called()
                    open_sheet.side_effect = [december, january]
                    january.get_all_values.side_effect = RuntimeError("Cannot read month")
                    self.assertIn(b"No worksheet writes were attempted", upload().data)
                    december.batch_update.assert_not_called()
                    january.get_all_values.side_effect = None
                    january.get_all_values.reset_mock()
                    open_sheet.reset_mock(side_effect=True)
                    open_sheet.side_effect = [december, january]
                    december.batch_update.side_effect = lambda _: january.get_all_values.assert_called()
                    response = upload()
                    self.assertIn(b"across 2 destinations", response.data)
                    self.assertIn(b"2026 budget workbook / DEC", response.data)
                    self.assertIn(b"2027 budget workbook / JAN", response.data)
                    self.assertNotIn(b"SHELL PENDING", response.data)
                    self.assertIn({"range": "H69:H69", "values": [["12/30/2026"]]},
                                  december.batch_update.call_args.args[0])
                    self.assertIn({"range": "H69:H69", "values": [["01/02/2027"]]},
                                  january.batch_update.call_args.args[0])
                    open_sheet.assert_any_call("credentials.json", "2026 budget workbook", "DEC",
                                               spreadsheet_id=workbook_ids["2026"])
                    open_sheet.assert_any_call("credentials.json", "2027 budget workbook", "JAN",
                                               spreadsheet_id=workbook_ids["2027"])
            finally:
                os.chdir(original_directory)

    def test_upload_without_file_asks_for_selection(self):
        response = self.client.post("/upload", data={"month": "SEP"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_data(as_text=True),
            "No file selected. Please select at least one file.",
        )

    @patch("app.open_budget_worksheet")
    @patch("app.os.makedirs")
    @patch("app.process_uploaded_files", return_value=([], None))
    def test_missing_credentials_shows_configured_path_without_connecting(
        self, process_files, make_directories, open_worksheet
    ):
        with tempfile.TemporaryDirectory() as temporary_directory:
            missing_path = str(Path(temporary_directory) / "missing-credentials.json")
            with patch("app.CREDENTIALS_FILE", missing_path):
                response = self.client.post(
                    "/upload",
                    data={
                        "month": "SEP",
                        "file": (io.BytesIO(b"example"), "SoFi Checking-2695.csv"),
                    },
                )

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("Google credentials are missing", html)
        self.assertIn(f"Expected service account credentials at: {missing_path}", html)
        self.assertIn('<a href="/">Back to Upload</a>', html)
        open_worksheet.assert_not_called()

    @patch("app.os.makedirs")
    def test_upload_rejects_unsupported_file_type(self, make_directories):
        response = self.client.post(
            "/upload",
            data={"month": "SEP", "file": (io.BytesIO(b"example"), "export.txt")},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_data(as_text=True),
            "Invalid file type detected. Please upload only .csv or .xlsx files.",
        )

    @patch("werkzeug.datastructures.FileStorage.save")
    @patch("app.os.makedirs")
    def test_upload_reports_unrecognized_account(self, make_directories, save_file):
        response = self.client.post(
            "/upload",
            data={"month": "SEP", "file": (io.BytesIO(b"example"), "unknown.csv")},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_data(as_text=True),
            "Could not detect account from filename: unknown.csv",
        )

    @patch("budget_sheet.gspread.authorize")
    @patch("budget_sheet.Credentials.from_service_account_file")
    def test_multiple_files_are_sorted_and_deduplicated_together(
        self, load_credentials, authorize
    ):
        worksheet = Mock()
        worksheet.get_all_values.return_value = []
        authorize.return_value.open.return_value.worksheet.return_value = worksheet

        original_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary_directory:
            try:
                os.chdir(temporary_directory)
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"):
                    response = self.client.post(
                        "/upload",
                        data={
                            "month": "SEP",
                            "file": [
                                (
                                    io.BytesIO(
                                        b"Date,Description,Amount\n"
                                        b"09/03/2026,SHELL SERVICE,-42.10\n"
                                    ),
                                    "SoFi Checking-2695-first.csv",
                                ),
                                (
                                    io.BytesIO(
                                        b"Date,Description,Amount\n"
                                        b"09/01/2026,APPLE.COM/BILL,-5.99\n"
                                        b"09/03/2026,SHELL SERVICE,-42.10\n"
                                    ),
                                    "SoFi Checking-2695-second.csv",
                                ),
                            ],
                        },
                    )

                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn("Processed 3 transactions from 2 file(s)", html)
                self.assertIn("Added: <strong>2</strong>", html)
                self.assertIn("Skipped duplicates: <strong>1</strong>", html)
                worksheet.batch_update.assert_called_once_with([
                    {"range": "H69:H70", "values": [["09/01/2026"], ["09/03/2026"]]},
                    {"range": "I69:I70", "values": [["Apple Music"], ["Gas"]]},
                    {"range": "K69:K70", "values": [[5.99], [42.1]]},
                    {"range": "O69:O70", "values": [["SoFi Checking (2695)"]] * 2},
                    {"range": "P69:P70", "values": [["APPLE.COM/BILL"], ["SHELL SERVICE"]]},
                ])
                report_paths = list(Path("reports").glob("*.csv"))
                self.assertEqual(len(report_paths), 1)
                with report_paths[0].open(newline="", encoding="utf-8") as report_file:
                    rows = list(csv.reader(report_file))
                self.assertEqual([row[0] for row in rows[1:]], ["ADDED", "ADDED", "DUPLICATE"])
                self.assertEqual([row[1] for row in rows[1:]], ["09/01/2026", "09/03/2026", "09/03/2026"])
                with Path("logs/upload_log.csv").open(newline="", encoding="utf-8") as log_file:
                    log_rows = list(csv.reader(log_file))
                self.assertEqual(len(log_rows), 2)
                self.assertEqual(log_rows[1][1:6], ["SEP", "2", "3", "2", "1"])
            finally:
                os.chdir(original_directory)

    @patch("budget_sheet.gspread.authorize")
    @patch("budget_sheet.Credentials.from_service_account_file")
    def test_failed_sheet_write_does_not_create_report_or_log(
        self, load_credentials, authorize
    ):
        worksheet = Mock()
        worksheet.get_all_values.return_value = []
        worksheet.batch_update.side_effect = RuntimeError("Worksheet write rejected")
        authorize.return_value.open.return_value.worksheet.return_value = worksheet

        original_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary_directory:
            try:
                os.chdir(temporary_directory)
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"):
                    response = self.client.post(
                        "/upload",
                        data={
                            "month": "SEP",
                            "file": (
                                io.BytesIO(
                                    b"Date,Description,Amount\n"
                                    b"09/01/2026,SHELL SERVICE,-42.10\n"
                                ),
                                "SoFi Checking-2695.csv",
                            ),
                        },
                    )

                html = response.get_data(as_text=True)
                self.assertIn("Something went wrong", html)
                self.assertIn("Worksheet write rejected", html)
                self.assertIn('<a href="/">Back to Upload</a>', html)
                self.assertNotIn("Download Report", html)
                worksheet.batch_update.assert_called_once()
                self.assertEqual(list(Path("reports").iterdir()), [])
                self.assertEqual(list(Path("logs").iterdir()), [])
            finally:
                os.chdir(original_directory)

    @patch("budget_sheet.gspread.authorize")
    @patch("budget_sheet.Credentials.from_service_account_file")
    def test_duplicate_only_upload_skips_sheet_write_and_still_produces_report(
        self, load_credentials, authorize
    ):
        existing_row = [""] * 16
        existing_row[7] = "09/02/2026"
        existing_row[10] = "5.99"
        existing_row[14] = "SoFi Checking (2695)"
        existing_row[15] = "APPLE.COM/BILL"
        worksheet = Mock()
        worksheet.get_all_values.return_value = [[] for _ in range(68)] + [existing_row]
        authorize.return_value.open.return_value.worksheet.return_value = worksheet

        original_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary_directory:
            try:
                os.chdir(temporary_directory)
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"):
                    response = self.client.post(
                        "/upload",
                        data={
                            "month": "SEP",
                            "file": (
                                io.BytesIO(
                                    b"Date,Description,Amount\n"
                                    b"09/02/2026,APPLE.COM/BILL,-5.99\n"
                                ),
                                "SoFi Checking-2695.csv",
                            ),
                        },
                    )

                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn("Processed 1 transactions", html)
                self.assertIn("Added: <strong>0</strong>", html)
                self.assertIn("Skipped duplicates: <strong>1</strong>", html)
                self.assertIn("No new transactions were added.", html)
                self.assertNotIn("<tr class='added-row'>", html)
                self.assertIn("<tr class='duplicate-row'>", html)
                worksheet.batch_update.assert_not_called()

                report_paths = list(Path("reports").glob("*.csv"))
                self.assertEqual(len(report_paths), 1)
                with report_paths[0].open(newline="", encoding="utf-8") as report_file:
                    self.assertEqual(list(csv.reader(report_file)), [
                        ["Status", "Date", "Amount", "Account", "Description", "Budget Name"],
                        ["DUPLICATE", "09/02/2026", "5.99", "SoFi Checking (2695)", "APPLE.COM/BILL", "Apple Music"],
                    ])
                with Path("logs/upload_log.csv").open(newline="", encoding="utf-8") as log_file:
                    log_rows = list(csv.reader(log_file))
                self.assertEqual(len(log_rows), 2)
                self.assertEqual(log_rows[1][1:6], ["SEP", "1", "1", "0", "1"])
                self.assertEqual(log_rows[1][6], report_paths[0].name)
            finally:
                os.chdir(original_directory)

    @patch("budget_sheet.gspread.authorize")
    @patch("budget_sheet.Credentials.from_service_account_file")
    def test_upload_writes_only_new_transactions_and_reports_duplicates(
        self, load_credentials, authorize
    ):
        existing_row = [""] * 16
        existing_row[7] = "09/02/2026"
        existing_row[10] = "5.99"
        existing_row[14] = "SoFi Checking (2695)"
        existing_row[15] = "APPLE.COM/BILL"
        worksheet = Mock()
        worksheet.get_all_values.return_value = [[] for _ in range(68)] + [existing_row]
        authorize.return_value.open.return_value.worksheet.return_value = worksheet

        bank_export = (
            b"Date,Description,Amount\n"
            b"09/02/2026,APPLE.COM/BILL,-5.99\n"
            b"09/01/2026,SHELL SERVICE,-42.10\n"
        )
        original_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary_directory:
            try:
                os.chdir(temporary_directory)
                # Authentication is mocked; this placeholder satisfies the local file check.
                Path("credentials.json").write_text("{}", encoding="utf-8")
                with patch("app.CREDENTIALS_FILE", "credentials.json"):
                    response = self.client.post(
                        "/upload",
                        data={
                            "month": "SEP",
                            "file": (io.BytesIO(bank_export), "SoFi Checking-2695.csv"),
                        },
                    )

                self.assertEqual(response.status_code, 200)
                html = response.get_data(as_text=True)
                self.assertIn("Processed 2 transactions", html)
                self.assertIn("Added: <strong>1</strong>", html)
                self.assertIn("Skipped duplicates: <strong>1</strong>", html)
                self.assertIn("totaling <strong>$42.10</strong>", html)
                self.assertIn("totaling <strong>$5.99</strong>", html)
                self.assertIn("<td>SHELL SERVICE</td>", html)
                self.assertRegex(html, r"<td>Gas</td>\s*<td>1</td>\s*<td>\$42\.10</td>\s*<td>0</td>\s*<td>\$0\.00</td>")
                self.assertRegex(html, r"<td>Apple Music</td>\s*<td>0</td>\s*<td>\$0\.00</td>\s*<td>1</td>\s*<td>\$5\.99</td>")
                self.assertIn("<th>Budget Name</th>", html)
                self.assertIn("<td>Gas</td>", html)
                self.assertIn("<td>Apple Music</td>", html)
                self.assertIn("<td>APPLE.COM/BILL</td>", html)

                worksheet.batch_update.assert_called_once_with([
                    {"range": "H70:H70", "values": [["09/01/2026"]]},
                    {"range": "I70:I70", "values": [["Gas"]]},
                    {"range": "K70:K70", "values": [[42.1]]},
                    {"range": "O70:O70", "values": [["SoFi Checking (2695)"]]},
                    {"range": "P70:P70", "values": [["SHELL SERVICE"]]},
                ])
                report_paths = list(Path("reports").glob("*.csv"))
                self.assertEqual(len(report_paths), 1)
                with report_paths[0].open(newline="", encoding="utf-8") as report_file:
                    self.assertEqual(list(csv.reader(report_file)), [
                        ["Status", "Date", "Amount", "Account", "Description", "Budget Name"],
                        ["ADDED", "09/01/2026", "42.10", "SoFi Checking (2695)", "SHELL SERVICE", "Gas"],
                        ["DUPLICATE", "09/02/2026", "5.99", "SoFi Checking (2695)", "APPLE.COM/BILL", "Apple Music"],
                    ])
                with Path("logs/upload_log.csv").open(newline="", encoding="utf-8") as log_file:
                    log_rows = list(csv.reader(log_file))
                self.assertEqual(len(log_rows), 2)
                self.assertEqual(log_rows[1][1:6], ["SEP", "1", "2", "1", "1"])
                self.assertEqual(log_rows[1][6], report_paths[0].name)
                self.assertIn(f'/download/{report_paths[0].name}', html)
            finally:
                os.chdir(original_directory)


class ReportReviewTests(unittest.TestCase):
    def test_duplicate_only_misc_review_escapes_description_and_shows_separate_totals(self):
        from flask import render_template
        from upload_report import build_misc_review

        review = build_misc_review([], [
            {"budget_name": "MISC", "description": "Example <store> & shop", "amount": 12.34}
        ])
        with app.test_request_context():
            html = render_template(
                "report.html", processed_count=1, file_count=1, month="TEST",
                added_count=0, duplicate_count=1, total_added_amount=0,
                total_duplicate_amount=12.34, budget_summary=[], misc_review=review,
                report_html="", report_filename="example.csv",
            )

        self.assertIn('id="misc-review"', html)
        self.assertRegex(
            html,
            r"<td>Example &lt;store&gt; &amp; shop</td>\s*<td>0</td>\s*<td>\$0\.00</td>\s*<td>1</td>\s*<td>\$12\.34</td>",
        )
        self.assertNotIn("Example <store>", html)


class ResetTestRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def confirmation_data(self):
        response = self.client.get("/reset-test")
        self.assertEqual(response.status_code, 200)
        with self.client.session_transaction() as state:
            token = state["reset_test_token"]
        return {"token": token, "confirmed": "yes"}

    @patch("app.open_budget_worksheet")
    def test_confirmation_page_never_connects_to_sheets(self, open_worksheet):
        response = self.client.get("/reset-test")
        self.assertIn(b"69", response.data)
        self.assertIn(b"383", response.data)
        self.assertIn(b'name="confirmed"', response.data)
        open_worksheet.assert_not_called()

    @patch("app.open_budget_worksheet")
    def test_unconfirmed_invalid_and_live_month_requests_never_connect(self, open_worksheet):
        self.assertEqual(self.client.post("/reset-test", data={}).status_code, 400)
        for case in ("missing_token", "wrong_token", "missing_confirmation", "live_month"):
            with self.subTest(case=case):
                data = self.confirmation_data()
                if case == "missing_token":
                    data.pop("token")
                elif case == "wrong_token":
                    data["token"] = "wrong"
                elif case == "missing_confirmation":
                    data.pop("confirmed")
                else:
                    data["month"] = "SEP"
                self.assertEqual(self.client.post("/reset-test", data=data).status_code, 400)
        open_worksheet.assert_not_called()

    @patch("app.clear_test_imports", return_value=5)
    @patch("app.open_budget_worksheet")
    @patch("app.os.path.isfile", return_value=True)
    def test_confirmed_reset_targets_test_and_cannot_be_replayed(
        self, file_exists, open_worksheet, clear_imports
    ):
        from app import CREDENTIALS_FILE, SPREADSHEET_NAME
        data = self.confirmation_data()
        response = self.client.post("/reset-test", data=data)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"have been cleared", response.data)
        open_worksheet.assert_called_once_with(CREDENTIALS_FILE, SPREADSHEET_NAME, "TEST")
        clear_imports.assert_called_once_with(open_worksheet.return_value)
        self.assertEqual(self.client.post("/reset-test", data=data).status_code, 400)
        clear_imports.assert_called_once()

    @patch("app.clear_test_imports", side_effect=RuntimeError("Reset rejected"))
    @patch("app.open_budget_worksheet")
    @patch("app.os.path.isfile", return_value=True)
    def test_failed_reset_does_not_report_success(self, file_exists, open_worksheet, clear_imports):
        data = self.confirmation_data()
        response = self.client.post("/reset-test", data=data)
        self.assertEqual(response.status_code, 500)
        self.assertIn(b"Reset rejected", response.data)
        self.assertNotIn(b"have been cleared", response.data)


class ReportDownloadTests(unittest.TestCase):
    def test_download_returns_csv_contents_as_attachment(self):
        report_bytes = b"Status,Date,Amount,Account,Description\r\n"
        with tempfile.TemporaryDirectory() as temporary_directory:
            report_folder = Path(temporary_directory) / "reports"
            report_folder.mkdir()
            (report_folder / "example.csv").write_bytes(report_bytes)

            with patch.object(app, "root_path", temporary_directory):
                with app.test_client().get("/download/example.csv") as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, report_bytes)
                    self.assertEqual(
                        response.headers["Content-Disposition"],
                        "attachment; filename=example.csv",
                    )

    def test_download_rejects_missing_report_and_parent_directory_path(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            (Path(temporary_directory) / "reports").mkdir()
            (Path(temporary_directory) / "outside.csv").write_text(
                "outside report folder", encoding="utf-8"
            )

            with patch.object(app, "root_path", temporary_directory):
                for url in ("/download/missing.csv", "/download/..%2Foutside.csv"):
                    with self.subTest(url=url):
                        with app.test_client().get(url) as response:
                            self.assertEqual(response.status_code, 404)
                            self.assertNotIn(b"outside report folder", response.data)


if __name__ == "__main__":
    unittest.main()

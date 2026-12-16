from contextlib import closing
from datetime import date, datetime, timedelta
import io
import re
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask
from sqlalchemy import select

from account_models import PaymentAccount
from account_repository import latest_balances
from account_routes import accounts
from bill_funding_lab import funding_plan
from bill_funding_models import BillClearanceUndo, SentBillPayment
from bill_models import SubscriptionSchedule
from bill_routes import bills
from database import PROJECT_ROOT, create_database_engine, session_scope
from cleared_payment_sheet import suggest_sheet_category
from funding_routes import funding
from import_models import ImportRow
from import_repository import apply_row, evidence, save_import
from import_routes import imports
from income_routes import income
from movement_review import read_movement_csv
from recurring_dates import scheduled_dates
from sandbox_routes import configure_sandbox
from sandbox_workspace import SandboxWorkspace, SheetsTestWorkbook
from statement_repository import balance_proposal
from tests.test_movement_review import csv_bytes
from transaction_processor import MONTH_CHOICES


class SandboxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = SandboxWorkspace(self.root / "sandbox")
        self.engine = create_database_engine(self.workspace.database_url)
        self.addCleanup(self.engine.dispose)
        self.client = self.make_client()

    def make_client(self, test_workbook=None):
        app = Flask(__name__, template_folder=str(PROJECT_ROOT / "templates"))
        app.config.update(TESTING=True, SECRET_KEY="synthetic", DATABASE_URL="sqlite:///never-used.sqlite3")
        app.add_url_rule("/", "home", lambda: "Live home")
        app.add_url_rule("/upload", "upload", lambda: self.fail("Live upload was used"), methods=["POST"])
        for blueprint in (income, bills, accounts, imports, funding):
            app.register_blueprint(blueprint)
        configure_sandbox(app, self.workspace, test_workbook)
        return app.test_client()

    def token(self, key):
        with self.client.session_transaction() as cookie:
            return cookie[key]

    def plan(self):
        with session_scope(self.engine) as db:
            return funding_plan(db, "current", "")

    def import_export(self, stage):
        exported = self.client.get(f"/sandbox/exports/{stage}")
        self.assertEqual(exported.status_code, 200)
        filename = exported.headers["Content-Disposition"].split('"')[1]
        self.client.get("/imports/saved")
        response = self.client.post("/imports/saved", data={
            "token": self.token("saved_import_token"), "confirm_save": "yes",
            "file": (io.BytesIO(exported.data), filename),
        })
        self.assertEqual(response.status_code, 303)
        balance_url = response.location
        batch_id = balance_url.split("/")[-2]
        with session_scope(self.engine) as db:
            proposal = balance_proposal(db, batch_id)
        self.client.get(balance_url)
        response = self.client.post(balance_url, data={
            "token": self.token("saved_import_token"), "row_id": proposal["suggested"],
            "previous": proposal["current"].id, "confirmed": "yes",
            "confirm": "yes", "latest_confirmed": "yes",
        })
        self.assertEqual(response.status_code, 303)
        with session_scope(self.engine) as db:
            balance_id = balance_proposal(db, batch_id)["current"].id
            rows = db.scalars(select(ImportRow).where(ImportRow.batch_id == batch_id)).all()
            posted = [row.id for row in rows if row.bank_posted]
        for row_id in posted:
            path = f"/imports/saved/{batch_id}/rows/{row_id}"
            self.client.get(path)
            response = self.client.post(path, data={
                "token": self.token("saved_import_token"), "action": "new", "confirm_apply": "yes",
                f"balance_{proposal['account'].id}": balance_id,
            })
            self.assertEqual(response.status_code, 303)
        return batch_id

    def test_demo_pending_posted_local_sheet_and_reset(self):
        self.assertEqual(self.client.post("/upload").status_code, 404)
        overview = self.client.get("/", follow_redirects=True)
        self.assertIn(b"Load demo scenario", overview.data)
        token = self.token("sandbox_form_token")
        self.assertEqual(self.client.post("/sandbox/scenario", data={"token": token, "action": "seed"}).status_code, 303)
        self.client.get("/bills/lab")
        lab_token = self.token("bill_lab_token")
        plan = self.plan()
        checking = next(account.id for account in plan["accounts"].values() if account.name == "Demo Checking")
        adobe = plan["groups"][checking][0]
        self.assertEqual(self.client.post("/bills/lab", data={
            "token": lab_token, "version": plan["version"], "destination": checking,
            "bill": adobe["key"], "keep": "20", "transfer_amount": "0", "confirm": "yes",
        }).status_code, 303)
        self.assertEqual(self.client.post("/bills/lab", data={
            "token": lab_token, "version": self.plan()["version"], "destination": checking,
            "bill_key": adobe["key"], "action": "sent", "sent_amount": "20", "sent_date": date.today().isoformat(),
        }).status_code, 303)

        pending_batch = self.import_export("pending")
        pending_page = self.client.get("/bills/lab").data
        self.assertIn(b"No matching confirmed withdrawal yet.", pending_page)
        for path in ("/sandbox/", "/bills/lab", "/imports/saved", f"/imports/saved/{pending_batch}", "/accounts"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'aria-label="Main navigation"', page.data)
            self.assertIn(b'href="/bills/lab"', page.data)
            self.assertIn(b'href="/imports/saved"', page.data)
            self.assertIn(b'href="/sandbox/"', page.data)
        with session_scope(self.engine) as db:
            rows = db.scalars(select(ImportRow).where(ImportRow.batch_id == pending_batch)).all()
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row.bank_posted and "ADOBE" not in evidence(row)["description"] for row in rows))
        self.assertEqual(len(read_movement_csv(self.client.get("/sandbox/exports/pending").data)), 2)

        posted_batch = self.import_export("posted")
        with session_scope(self.engine) as db:
            movements = {evidence(row)["description"]: row.movement_id for row in db.scalars(
                select(ImportRow).where(ImportRow.batch_id == posted_batch))}
        plan = self.plan()
        payment = plan["pending"][0]
        self.assertIn(b"ADOBE  *ADOBE DEMO", self.client.get("/bills/lab").data)
        form = {
            "token": lab_token, "version": plan["version"], "action": "clear",
            "payment_id": payment.id, "movement_id": movements["DEMO OFFICE SUPPLIES"],
        }
        self.assertEqual(self.client.post("/bills/lab", data=form).status_code, 303)
        plan = self.plan()
        self.assertEqual(plan["reserved"].get(checking, 0), 0)
        self.assertIn(b"Undo clearance", self.client.get("/bills/lab").data)
        wrong = plan["needs_sheets"][0]
        wrong_clearance = f"{wrong.cleared_movement_id}:{wrong.cleared_at.isoformat()}"
        undone = {**form, "version": plan["version"], "action": "undo_clearance"}
        self.assertEqual(self.client.post("/bills/lab", data=undone).status_code, 303)
        self.assertEqual(self.client.post("/bills/lab", data=undone).status_code, 400)
        plan = self.plan()
        self.assertEqual(plan["pending"][0].id, payment.id)
        self.assertEqual(plan["reserved"][checking], 2000)
        self.assertEqual(plan["balances"][checking].amount_cents, 6025)
        with session_scope(self.engine) as db:
            correction = db.scalar(select(BillClearanceUndo))
            self.assertEqual(correction.movement_id, movements["DEMO OFFICE SUPPLIES"])
        form.update(version=plan["version"], movement_id=movements["ADOBE  *ADOBE DEMO"])
        self.assertEqual(self.client.post("/bills/lab", data=form).status_code, 303)
        sheet_url = f"/bills/lab/payments/{payment.id}/sheets"
        with patch("funding_routes.open_budget_worksheet") as live_sheet:
            review = self.client.get(sheet_url)
            self.assertIn(b"Sandbox budget", review.data)
            sheet_form = {
                "token": self.token("payment_sheet_token"), "confirm": "yes", "category": "Adobe",
                "clearance": wrong_clearance,
            }
            self.assertEqual(self.client.post(sheet_url, data=sheet_form).status_code, 409)
            self.assertEqual(self.workspace.posted_rows(), [])
            match = self.plan()["needs_sheets"][0]
            sheet_form["clearance"] = f"{match.cleared_movement_id}:{match.cleared_at.isoformat()}"
            schedule_id = match.bill_key.split(":")[1]
            sheet_form.update(category="Software subscriptions", remember_category="yes", schedule_id=schedule_id)
            response = self.client.post(sheet_url, data=sheet_form)
            self.assertIn(b"Posted to row 69", response.data)
            self.assertIn(b"Saved for future Adobe payments.", response.data)
            live_sheet.assert_not_called()
        self.assertIn(b"Posted to Sheets", self.client.get("/bills/lab").data)
        self.assertIn(b"ADOBE  *ADOBE DEMO", self.client.get("/sandbox/").data)
        plan = self.plan()
        self.assertEqual(plan["balances"][checking].amount_cents, 6025)
        self.assertEqual(len(self.workspace.posted_rows()), 1)
        self.assertEqual(self.workspace.posted_rows()[0][2][15], "ADOBE  *ADOBE DEMO")
        self.assertEqual(self.client.post("/bills/lab", data={**undone, "version": plan["version"]}).status_code, 400)

        with session_scope(self.engine) as db:
            schedule = db.get(SubscriptionSchedule, schedule_id)
            next_due = next(scheduled_dates(schedule.anchor_date, "monthly", schedule.anchor_date + timedelta(days=1),
                                           schedule.anchor_date + timedelta(days=35)))
            paid_on = next_due - timedelta(days=1)
            account = db.get(PaymentAccount, checking)
            batch, _ = save_import(db, account, "Demo-Checking-next.csv", csv_bytes([
                [paid_on.isoformat(), "CARD SUBSCRIPTION REF 92817", "Withdrawal", "-20.00", "40.25", "Posted"],
            ]))
            row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
            reviewed = apply_row(db, row.id, confirmed=True, today=paid_on,
                                 expected_versions={checking: latest_balances(db)[checking].id})
            key = f"subscription:{schedule_id}:{next_due}"
            followup = SentBillPayment(bill_key=key, active_key=key, bill_name="Adobe", account_id=checking,
                                       amount_cents=2000, sent_date=paid_on, cleared_movement_id=reviewed.movement_id,
                                       cleared_at=datetime.combine(paid_on, datetime.min.time()))
            db.add(followup)
        second_url = f"/bills/lab/payments/{followup.id}/sheets"
        second_review = self.client.get(second_url)
        self.assertIn(b'name="category" list="categories" value="Software subscriptions"', second_review.data)
        self.assertIn(b"CARD SUBSCRIPTION REF 92817", second_review.data)
        month, number, cells = self.workspace.posted_rows()[0]
        sheet = self.workspace.worksheet(month)
        def rename(label):
            sheet.batch_update([{"range": f"I{number}", "values": [[label]]}])

        rename("Adobe monthly")
        preview = self.client.get(second_url)
        self.assertIn(b"Remember Adobe monthly", preview.data)
        version = re.search(rb'name="version" value="([a-f0-9]+)"', preview.data)[1].decode()
        decision = dict(token=self.token("payment_sheet_token"), schedule_id=schedule_id,
                        payment_id=followup.id, version=version, choice="keep")
        endpoint = "/bills/remember-sheet-name"
        self.assertEqual(self.client.post(endpoint, data=decision).status_code, 303)
        self.assertNotIn(b"Remember Adobe monthly", self.client.get(second_url).data)
        rename("Adobe creative")
        decision["choice"] = "remember"
        self.assertEqual(self.client.post(endpoint, data=decision).status_code, 409)
        preview = self.client.get(second_url)
        self.assertIn(b"Remember Adobe creative", preview.data)
        decision["version"] = re.search(rb'name="version" value="([a-f0-9]+)"', preview.data)[1].decode()
        before = self.workspace.posted_rows()
        self.assertEqual(self.client.post(endpoint, data=decision).status_code, 303)
        self.assertEqual(self.workspace.posted_rows(), before)
        self.assertEqual(self.client.post(endpoint, data=decision).status_code, 409)
        self.assertIn(b'name="category" list="categories" value="Adobe creative"', self.client.get(second_url).data)
        from saved_import_sheets import sheet_entries
        with session_scope(self.engine) as db:
            ready, _, _ = sheet_entries(db, batch, self.client.application.config, [])
            self.assertEqual(ready[0]["transaction"]["budget_name"], "Adobe creative")
        response = self.client.post(second_url, data={
            "token": self.token("payment_sheet_token"), "confirm": "yes", "category": "One-time software",
            "clearance": f"{followup.cleared_movement_id}:{followup.cleared_at.isoformat()}",
        })
        self.assertIn(b"Posted to row 69", response.data)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(SubscriptionSchedule, schedule_id).sheets_category, "Adobe creative")

        self.assertEqual(self.client.post("/sandbox/scenario", data={"action": "reset", "confirm": "yes"}).status_code, 400)
        self.assertEqual(self.client.post("/sandbox/scenario", data={"token": token, "action": "reset"}).status_code, 400)
        self.assertEqual(self.client.post("/sandbox/scenario", data={
            "token": token, "action": "reset", "confirm": "yes",
        }).status_code, 303)
        self.assertFalse(self.plan()["accounts"])
        self.assertEqual(self.workspace.posted_rows(), [])
        self.assertIsNone(self.workspace.scenario_date())
        self.assertEqual(self.client.get("/sandbox/exports/posted").status_code, 404)
        with closing(self.workspace.connect()) as db:
            for table in ("bill_occurrences", "official_pay_dates", "import_rows", "sent_bill_payments",
                          "bill_set_asides", "bill_payment_sheet_receipts", "bill_clearance_undos"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone(), (0,))

    def test_sheets_test_uploads_demo_and_retries_in_the_pinned_workbook(self):
        workbook = SheetsTestWorkbook("synthetic-sheets-workbook-id", "synthetic.json")
        self.client = self.make_client(workbook)
        sheet_store = SandboxWorkspace(self.root / "mock-workbook")
        month = MONTH_CHOICES[date.today().month - 1]
        overview = self.client.get("/sandbox/")
        self.assertIn(b"cloud_transaction_sheets_test", overview.headers["Set-Cookie"].encode())
        self.assertIn(workbook.url.encode(), overview.data)
        self.assertNotIn(b"Simulated worksheet", overview.data)
        reset = dict(token=self.token("sandbox_form_token"), action="seed")
        self.assertEqual(self.client.post("/sandbox/scenario", data=reset).status_code, 303)
        self.client.get("/imports/saved")
        exported = self.client.get("/sandbox/exports/posted").data
        refused = self.client.post("/imports/saved", data=dict(
            token=self.token("saved_import_token"), confirm_save="yes",
            file=(io.BytesIO(exported.replace(b"ADOBE", b"OTHER")), "Demo-Checking-posted.csv")))
        self.assertEqual(refused.status_code, 400)
        self.assertIn(b"Upload a demo CSV downloaded from this Sheets test workspace", refused.data)
        self.client.get("/bills/lab")
        plan = self.plan()
        account = next(a for a in plan["accounts"].values() if a.name == "Demo Checking")
        key = plan["groups"][account.id][0]["key"]

        def lab(**data):
            response = self.client.post("/bills/lab", data=dict(
                token=self.token("bill_lab_token"), version=self.plan()["version"], **data))
            self.assertEqual(response.status_code, 303)

        lab(destination=account.id, bill=key, keep="20", transfer_amount="0", confirm="yes")
        lab(action="sent", destination=account.id, bill_key=key, sent_amount="20",
            sent_date=date.today().isoformat())
        self.import_export("pending")
        batch = self.import_export("posted")
        with session_scope(self.engine) as db:
            movement = next(row.movement_id for row in db.scalars(
                select(ImportRow).where(ImportRow.batch_id == batch))
                if "ADOBE" in evidence(row)["description"])
        lab(action="clear", payment_id=self.plan()["pending"][0].id, movement_id=movement)
        payment = self.plan()["needs_sheets"][0]
        url = f"/bills/lab/payments/{payment.id}/sheets"
        self.assertIn(workbook.url.encode(), self.client.get(url).data)
        form = dict(token=self.token("payment_sheet_token"), confirm="yes", category="Adobe",
                    clearance=f"{payment.cleared_movement_id}:{payment.cleared_at.isoformat()}")
        with patch("sandbox_workspace.open_budget_worksheet", return_value=sheet_store.worksheet(month)) as open_sheet:
            self.assertIn(b"Posted to row 69", self.client.post(url, data=form).data)
            self.assertIn(b"No duplicate was added", self.client.post(url, data=form).data)
            self.assertEqual(open_sheet.call_count, 2)
            open_sheet.assert_called_with("synthetic.json", None, month, spreadsheet_id=workbook.spreadsheet_id)
        self.assertEqual(self.workspace.posted_rows(), [])
        self.assertEqual(len(sheet_store.posted_rows()), 1)
        self.assertIn(b"TEST", exported)
        self.assertEqual(self.client.post("/sandbox/scenario", data=dict(
            reset, action="reset", confirm="yes")).status_code, 303)
        self.assertEqual(len(sheet_store.posted_rows()), 1)

    def test_refuses_to_initialize_over_an_unmarked_database(self):
        other = self.root / "outside"
        other.mkdir()
        path = other / "sandbox.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE keep_me (data TEXT)")
            db.execute("INSERT INTO keep_me VALUES ('preserved')")
        with self.assertRaisesRegex(RuntimeError, "sandbox marker"):
            SandboxWorkspace(other)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("SELECT data FROM keep_me").fetchone(), ("preserved",))

    def test_initial_suggestion_uses_a_whole_known_bill_keyword(self):
        self.assertEqual(suggest_sheet_category("Adobe", "Card payment ADOBE ref #12345", 20), "Adobe")
        self.assertEqual(suggest_sheet_category("Adobe", "Card payment AdobeX ref #12345", 20), "")

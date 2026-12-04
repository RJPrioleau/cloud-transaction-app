from contextlib import closing
from datetime import date
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from flask import Flask
from sqlalchemy import select

from account_routes import accounts
from bill_funding_lab import funding_plan
from bill_funding_models import BillClearanceUndo
from bill_routes import bills
from database import PROJECT_ROOT, create_database_engine, session_scope
from funding_routes import funding
from import_models import ImportRow
from import_repository import evidence
from import_routes import imports
from income_routes import income
from movement_review import read_movement_csv
from sandbox_routes import configure_sandbox
from sandbox_workspace import SandboxWorkspace
from statement_repository import balance_proposal


class SandboxTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.workspace = SandboxWorkspace(self.root / "sandbox")
        self.engine = create_database_engine(self.workspace.database_url)
        self.addCleanup(self.engine.dispose)
        app = Flask(__name__, template_folder=str(PROJECT_ROOT / "templates"))
        app.config.update(TESTING=True, SECRET_KEY="synthetic", DATABASE_URL="sqlite:///never-used.sqlite3")
        app.add_url_rule("/", "home", lambda: "Live home")
        app.add_url_rule("/upload", "upload", lambda: self.fail("Live upload was used"), methods=["POST"])
        for blueprint in (income, bills, accounts, imports, funding):
            app.register_blueprint(blueprint)
        configure_sandbox(app, self.workspace)
        self.client = app.test_client()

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
            response = self.client.post(sheet_url, data=sheet_form)
            self.assertIn(b"Posted to row 69", response.data)
            live_sheet.assert_not_called()
        self.assertIn(b"Posted to Sheets", self.client.get("/bills/lab").data)
        self.assertIn(b"ADOBE  *ADOBE DEMO", self.client.get("/sandbox/").data)
        plan = self.plan()
        self.assertEqual(plan["balances"][checking].amount_cents, 6025)
        self.assertEqual(len(self.workspace.posted_rows()), 1)
        self.assertEqual(self.workspace.posted_rows()[0][2][15], "ADOBE  *ADOBE DEMO")
        self.assertEqual(self.client.post("/bills/lab", data={**undone, "version": plan["version"]}).status_code, 400)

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

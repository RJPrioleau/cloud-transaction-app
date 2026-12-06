"""Persistent local-only storage for the disposable test app."""
from contextlib import closing
import csv
from datetime import date, timedelta
import io
import json
from pathlib import Path
import sqlite3

from alembic import command
from alembic.config import Config
from sqlalchemy import text

from account_repository import change_funding_policy, create_account, record_balance
from budget_sheet import open_budget_worksheet
from bill_repository import create_bill
from database import PROJECT_ROOT, create_database_engine, session_scope
from income_repository import create_income_source, create_official_pay_date
from subscription_repository import configure_schedule
from transaction_processor import MONTH_CHOICES


class SheetsTestWorkbook:
    """Target a single configured test workbook by ID."""

    name = "Google Sheets test workbook"

    def __init__(self, spreadsheet_id, credentials_path):
        self.spreadsheet_id = spreadsheet_id
        self.credentials_path = credentials_path
        self.url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"

    def worksheet(self, month):
        if month not in MONTH_CHOICES:
            raise ValueError("Choose a month tab in the Google Sheets test workbook.")
        return open_budget_worksheet(self.credentials_path, None, month, spreadsheet_id=self.spreadsheet_id)


class SandboxWorkspace:
    def __init__(self, root):
        root = Path(root).absolute()
        if root.resolve() != root:
            raise RuntimeError("The sandbox directory must not be redirected.")
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "sandbox.sqlite3"
        if self.path.resolve() != self.path:
            raise RuntimeError("The sandbox database must not be redirected.")
        self.database_url = "sqlite:///" + str(self.path)
        new = not self.path.exists()
        with closing(self.connect()) as db, db:
            if new:
                db.execute("CREATE TABLE sandbox_metadata (id INTEGER PRIMARY KEY CHECK (id = 1), scenario_date TEXT)")
                db.execute("INSERT INTO sandbox_metadata (id) VALUES (1)")
                db.execute("""CREATE TABLE sandbox_sheet_rows (
                    worksheet TEXT NOT NULL, row_number INTEGER NOT NULL, cells TEXT NOT NULL,
                    PRIMARY KEY (worksheet, row_number)
                )""")
            self.verify(db)
        config = Config(str(PROJECT_ROOT / "alembic.ini"))
        config.attributes["database_url"] = self.database_url
        command.upgrade(config, "head")

    def connect(self):
        if self.path.resolve() != self.path:
            raise RuntimeError("The sandbox database must not be redirected.")
        return sqlite3.connect(self.path)

    def verify(self, db):
        marker = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sandbox_metadata'").fetchone()
        if not marker or db.execute("SELECT id FROM sandbox_metadata").fetchall() != [(1,)]:
            raise RuntimeError("Refusing to use a database without the sandbox marker.")

    def scenario_date(self):
        with closing(self.connect()) as db:
            value, = db.execute("SELECT scenario_date FROM sandbox_metadata WHERE id=1").fetchone()
        return date.fromisoformat(value) if value else None

    def demo_export(self, stage, *, tagged=False):
        with closing(self.connect()) as db:
            raw_date, = db.execute("SELECT scenario_date FROM sandbox_metadata WHERE id=1").fetchone()
            if raw_date is None:
                return None
            tag = ""
            if tagged:
                account = db.execute("SELECT id FROM payment_accounts WHERE name = 'Demo Checking'").fetchone()
                if account is None:
                    return None
                tag = " TEST " + account[0].split("-", 1)[0].upper()
        return scenario_csv(date.fromisoformat(raw_date), stage, tag)

    def seed(self):
        engine = create_database_engine(self.database_url)
        try:
            with session_scope(engine) as db:
                today = date.today()
                seeded = db.execute(text(
                    "UPDATE sandbox_metadata SET scenario_date=:today WHERE id=1 AND scenario_date IS NULL"
                ), {"today": today.isoformat()})
                if not seeded.rowcount:
                    raise ValueError("The demo scenario is already loaded.")
                previous_day = today - timedelta(days=1)
                checking = create_account(db, "Demo Checking")
                bills = create_account(db, "Demo Bill Savings")
                holding = create_account(db, "Demo Pay Holding")
                for account, cents in ((checking, 12000), (bills, 5000), (holding, 50000)):
                    change_funding_policy(db, account, "available", confirmed=True)
                    record_balance(db, account, cents, previous_day, "Synthetic starting balance")
                payroll = create_income_source(db, "Demo Payroll")
                payroll.expected_net_cents = 50000
                for offset in (-1, 13, 27):
                    create_official_pay_date(db, payroll.id, today + timedelta(days=offset))
                for name, cents, offset, destination, kind in (
                    ("Adobe", 2000, 3, checking, "subscription"),
                    ("Netflix", 1500, 4, bills, "subscription"),
                    ("Demo Lights", 15000, 6, bills, "bill"),
                    ("Demo Cable", 10000, 8, bills, "bill"),
                ):
                    due = today + timedelta(days=offset)
                    bill = create_bill(db, name, cents, due, 1, kind=kind, payment_account_id=destination.id)
                    if name == "Adobe":
                        configure_schedule(db, bill, "monthly", cents, due, confirmed=True, today=today)
        finally:
            engine.dispose()

    def reset(self):
        with closing(self.connect()) as db, db:
            self.verify(db)
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("BEGIN IMMEDIATE")
            tables = db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                AND name NOT LIKE 'sqlite_%' AND name NOT IN ('alembic_version', 'sandbox_metadata')""").fetchall()
            for (name,) in tables:
                db.execute('DELETE FROM "' + name.replace('"', '""') + '"')
            db.execute("UPDATE sandbox_metadata SET scenario_date=NULL WHERE id=1")
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("Sandbox reset could not be verified.")

    def worksheet(self, month):
        return SandboxWorksheet(self, month)

    def posted_rows(self):
        with closing(self.connect()) as db:
            return [(month, number, json.loads(cells)) for month, number, cells in db.execute(
                "SELECT worksheet,row_number,cells FROM sandbox_sheet_rows ORDER BY worksheet,row_number"
            )]


class SandboxWorksheet:
    """The small worksheet interface used by cleared-payment posting."""

    def __init__(self, workspace, month):
        self.workspace = workspace
        self.month = month

    def get_all_values(self):
        with closing(self.workspace.connect()) as db:
            stored = db.execute("SELECT row_number,cells FROM sandbox_sheet_rows WHERE worksheet=? ORDER BY row_number",
                                (self.month,)).fetchall()
        rows = [[] for _ in range(stored[-1][0])] if stored else []
        for number, cells in stored:
            rows[number - 1] = json.loads(cells)
        return rows

    def get(self, cell, *, value_render_option):
        rows = self.get_all_values()
        column, number = ord(cell[0]) - ord("A"), int(cell[1:])
        return [[rows[number - 1][column]]] if number <= len(rows) and rows[number - 1] else []

    def batch_update(self, changes):
        rows = {}
        with closing(self.workspace.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for change in changes:
                first = change["range"].split(":", 1)[0]
                column, start = ord(first[0]) - ord("A"), int(first[1:])
                for number, (value,) in enumerate(change["values"], start):
                    if number not in rows:
                        stored = db.execute("SELECT cells FROM sandbox_sheet_rows WHERE worksheet=? AND row_number=?",
                                            (self.month, number)).fetchone()
                        rows[number] = json.loads(stored[0]) if stored else [""] * 16
                    rows[number][column] = str(value)
            db.executemany("INSERT OR REPLACE INTO sandbox_sheet_rows VALUES (?,?,?)",
                           [(self.month, number, json.dumps(cells)) for number, cells in rows.items()])


def scenario_csv(scenario_date, stage, tag=""):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("Date", "Description", "Type", "Amount", "Current balance", "Status"))
    if stage == "pending":
        writer.writerow((scenario_date - timedelta(days=1), "DEMO MARKET", "Withdrawal", "-12.50", "107.50", "Posted"))
        writer.writerow((scenario_date, "DEMO COFFEE", "Withdrawal", "-7.25", "100.25", "Posted"))
    else:
        writer.writerow((scenario_date, "ADOBE  *ADOBE DEMO" + tag, "Withdrawal", "-20.00", "80.25", "Posted"))
        writer.writerow((scenario_date, "DEMO OFFICE SUPPLIES", "Withdrawal", "-20.00", "60.25", "Posted"))
    return stream.getvalue()

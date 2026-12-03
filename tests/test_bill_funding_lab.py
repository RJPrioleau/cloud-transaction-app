from datetime import date, timedelta
import unittest

from sqlalchemy import event, select

from account_models import AccountTransfer
from account_repository import create_account, latest_balances, record_balance
from bill_funding_lab import confirm_funding, funding_plan
from bill_funding_models import BillSetAside
from bill_repository import create_bill
from database import session_scope
from funding_routes import funding
from income_repository import create_income_source, create_official_pay_date
import tests.test_account_balances as account_tests


class BillFundingLabTests(unittest.TestCase):
    def setUp(self):
        account_tests.AccountBalanceTests.setUp(self)
        self.client.application.register_blueprint(funding)
        self.today = date.today()
        self.path = "/bills/lab"
        with session_scope(self.engine) as db:
            payroll = create_income_source(db, "Example payroll")
            for days in (-4, 10, 24):
                create_official_pay_date(db, payroll.id, self.today + timedelta(days=days))
            checking = create_account(db, "Example checking")
            destination = create_account(db, "Main Bills")
            source = create_account(db, "Pay holding", kind="vault", purpose="Hold paycheck")
            self.checking, self.destination, self.source = checking.id, destination.id, source.id
            for account, cents in ((checking, 2000), (destination, 5000), (source, 50000)):
                record_balance(db, account, cents, self.today)
            for name, cents, days, account in (
                ("Netflix", 1500, 3, destination),
                ("Cable", 10000, 6, destination),
                ("Lights", 15000, 10, destination),
                ("Adobe", 2000, 1, checking),
                ("Next cycle bill", 3000, 11, destination),
                ("Due earlier this week", 2000, -2, destination),
            ):
                create_bill(db, name, cents, self.today + timedelta(days=days), 0, payment_account_id=account.id)

    def plan(self, cycle="current"):
        with session_scope(self.engine) as db:
            return funding_plan(db, cycle, "", today=self.today)

    def token(self):
        with self.client.session_transaction() as cookie:
            return cookie["bill_lab_token"]

    def test_balance_update_returns_to_the_same_lab_plan(self):
        lab = f"{self.path}?cycle=next&default={self.destination}"
        account = f"/accounts/{self.checking}?lab_cycle=next&lab_default={self.destination}"
        self.assertIn(account.replace("&", "&amp;").encode(), self.client.get(lab).data)
        page = self.client.get(account)
        self.assertIn(b"Back to Bill Pay Lab", page.data)
        self.assertIn(b"Record balance and return to Bill Pay Lab", page.data)
        with self.client.session_transaction() as cookie:
            token = cookie[f"account_detail_token_{self.checking}"]
        data = dict(token=token, action="balance", balance="25.00",
                    balance_date=self.today.isoformat(), confirm_balance="yes")
        response = self.client.post(account, data=data, follow_redirects=True)
        self.assertEqual(response.history[0].location, lab)
        self.assertIn(b"Balance recorded.", response.data)
        self.assertIn(b"$25.00", response.data)

    def test_grouped_transfer_and_checking_set_aside_persist(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'value="265.00"', response.data)
        self.assertNotIn(b'Next cycle bill', response.data)
        self.assertIn(b'Next cycle bill', self.client.get(self.path + "?cycle=next").data)
        plan = self.plan()
        self.assertIn("Due earlier this week", [row["name"] for row in plan["groups"][self.destination]])
        data = {
            "token": self.token(), "version": plan["version"], "destination": self.destination,
            "bill": [row["key"] for row in plan["groups"][self.destination] if row["due_date"] >= self.today],
            "keep": "0", "transfer_amount": "265.00", "source": self.source,
            "transfer_date": self.today.isoformat(), "confirm": "yes",
        }
        insufficient = self.client.post(self.path, data={**data, "source": self.checking})
        self.assertEqual(insufficient.status_code, 400)
        self.assertIn(b"Nothing was saved.", insufficient.data)
        self.assertIn(b"Example checking can cover $20.00 after existing set-asides.", insufficient.data)
        self.assertIn(b"This transfer needs $265.00.", insufficient.data)
        self.assertEqual(self.client.post(self.path, data=data).status_code, 400)
        data["override"] = "yes"
        self.assertEqual(self.client.post(self.path, data=data).status_code, 303)
        stale = self.client.post(self.path, data=data)
        self.assertEqual(stale.status_code, 400)
        self.assertIn(b"This plan was out of date.", stale.data)
        plan = self.plan()
        self.assertTrue(all(row["remaining"] == 0 for row in plan["groups"][self.destination]
                            if row["due_date"] >= self.today))
        self.assertEqual(self.client.post(self.path, data={
            "token": self.token(), "version": plan["version"], "destination": self.checking,
            "bill": plan["groups"][self.checking][0]["key"], "keep": "20", "transfer_amount": "0",
            "confirm": "yes",
        }).status_code, 303)
        with session_scope(self.engine) as db:
            transfers = list(db.scalars(select(AccountTransfer)))
            self.assertEqual([transfer.amount_cents for transfer in transfers], [26500])
            balances = latest_balances(db)
            self.assertEqual(balances[self.destination].amount_cents, 31500)
            self.assertEqual(balances[self.checking].amount_cents, 2000)
            set_asides = list(db.scalars(select(BillSetAside)))
            self.assertEqual(sum(item.amount_cents for item in set_asides), 28500)
            self.assertEqual(sum(item.kept_cents for item in set_asides), 2000)
        plan = self.plan()
        adobe = next(item for item in plan["active"] if item.bill_name == "Adobe")
        self.assertEqual(self.client.post(self.path, data={
            "token": self.token(), "version": plan["version"], "action": "release", "allocation_id": adobe.id,
        }).status_code, 303)
        self.assertEqual(self.plan()["groups"][self.checking][0]["remaining"], 2000)

    def test_mixed_funding_rolls_back_transfer_if_allocation_write_fails(self):
        plan = self.plan()
        rows = [row for row in plan["groups"][self.destination] if row["due_date"] >= self.today]

        def break_allocation(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("INSERT INTO bill_set_asides"):
                raise RuntimeError("Injected set-aside failure")

        event.listen(self.engine, "before_cursor_execute", break_allocation)
        try:
            with self.assertRaisesRegex(RuntimeError, "Injected set-aside failure"):
                with session_scope(self.engine) as db:
                    confirm_funding(db, cycle="current", default_id="", version=plan["version"],
                        destination=self.destination, selected=[row["key"] for row in rows],
                        kept=3000, transfer_amount=23500, source=self.source, transfer_date=self.today,
                        confirmed=True, override=True, today=self.today)
        finally:
            event.remove(self.engine, "before_cursor_execute", break_allocation)
        with session_scope(self.engine) as db:
            self.assertEqual(list(db.scalars(select(AccountTransfer))), [])
            self.assertEqual(list(db.scalars(select(BillSetAside))), [])
            balances = latest_balances(db)
            self.assertEqual(balances[self.source].amount_cents, 50000)
            self.assertEqual(balances[self.destination].amount_cents, 5000)

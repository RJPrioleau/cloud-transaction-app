from datetime import date, datetime, timedelta
import re
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import event, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError

from account_models import AccountTransfer, PaymentAccount
from account_repository import create_account, latest_balances, record_balance
from bill_funding_lab import clear_sent_payment, confirm_funding, funding_plan, mark_payment_sent
from bill_funding_models import AnnualFundingSettings, BillSetAside, SentBillPayment, SplitBillWithdrawal
from bill_repository import create_bill
from database import session_scope
from debt_bill_repository import save_debt_bill_link
from debt_repository import create_debt
from debt_models import DebtCyclePlan
from funding_routes import funding
from import_models import ImportMovement, ImportRow, SavedImportSheetPost
from import_repository import apply_row, save_import
from income_repository import create_income_source, create_official_pay_date
from monthly_bill_repository import confirm_month_amount, enable_monthly_bill
from subscription_repository import configure_schedule
import tests.test_account_balances as account_tests
from tests.test_movement_review import csv_bytes
from transaction_processor import MONTH_CHOICES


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

    def test_previous_cycle_uses_distinct_paydays_and_inclusive_deadline(self):
        path = self.path + '?cycle=previous'
        self.assertIn(b"Review the pay calendar", self.client.get(path).data)
        start, end = self.today - timedelta(days=18), self.today - timedelta(days=4)
        with session_scope(self.engine) as db:
            payroll = create_income_source(db, "Second payroll")
            for day in (start, end):
                create_official_pay_date(db, payroll.id, day)
            create_bill(db, "Prior boundary", 100, start, 0)
            create_bill(db, "Covered by previous", 200, end + timedelta(days=3), 3)
            create_bill(db, "Later deadline", 300, end + timedelta(days=1), 0)
        plan = self.plan("previous")
        self.assertEqual((plan["payday"], plan["cutoff"]), (start, end))
        self.assertEqual([r["name"] for r in plan["history"]], ["Covered by previous"])
        page = self.client.get(path).data
        self.assertIn(b"Covered by previous", page)
        self.assertNotIn(b"Confirm bill amounts", page)
        self.assertNotIn(b"Account coverage", page)
        self.assertEqual(self.client.post(path).status_code, 405)

    def test_lab_shows_progress_and_shortfall_without_next_cycle_charges(self):
        page = self.client.get(self.path)
        self.assertIn(b'class="cycle-bar"', page.data)
        self.assertIn(b'Account coverage', page.data)
        self.assertIn(b'Main Bills', page.data)
        self.assertIn(b'Underfunded', page.data)
        self.assertIn(b'Replenish $235.00', page.data)
        self.assertIn(b'Covered', page.data)

    def test_autopay_only_clears_after_user_confirms_a_reviewed_withdrawal(self):
        with session_scope(self.engine) as db:
            bill = create_bill(db, "Example autopay", 1800, self.today, 0, payment_account_id=self.destination)
            schedule = enable_monthly_bill(db, bill, 1800, confirmed=True)
            bill_id = bill.id
            key = f"monthly:{schedule.id}:{self.today.replace(day=1)}"
            db.add(BillSetAside(bill_key=key, bill_name=bill.name, account_id=self.destination,
                               amount_cents=1800, kept_cents=1800))
        url = f"/bills/{bill_id}/payment-fee"
        self.assertIn(b"Autopay", self.client.get(url).data)
        with self.client.session_transaction() as cookie:
            token = cookie["bill_form_token"]
        fields = dict(token=token, fee="0.00", previous_fee="0.00", previous_autopay="no", autopay="yes")
        self.assertEqual(self.client.post(url, data=fields).status_code, 303)
        self.assertIn(b"Autopay expected", self.client.get(self.path).data)
        with session_scope(self.engine) as db:
            balance_id = latest_balances(db)[self.destination].id
            self.assertIsNone(db.scalar(select(SentBillPayment)))
            batch, _ = save_import(db, db.get(PaymentAccount, self.destination), "autopay.csv", csv_bytes([
                [str(self.today), "Example bank withdrawal", "WITHDRAWAL", "-18.00", "32.00", "Posted"],
            ]))
            row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
            reviewed = apply_row(db, row.id, confirmed=True, today=self.today,
                                 same_day={self.destination: "included"},
                                 expected_versions={self.destination: balance_id})
            movement_id = reviewed.movement_id
        self.assertIn(b"Example bank withdrawal", self.client.get(self.path).data)
        form = dict(token=self.token(), version=self.plan()["version"], destination=self.destination,
                    action="clear_autopay", bill_key=key, movement_id=movement_id)
        self.assertEqual(self.client.post(self.path, data=form).status_code, 400)
        self.assertFalse(self.plan()["needs_sheets"])
        self.assertEqual(self.client.post(self.path, data=dict(form, confirm_autopay="yes")).status_code, 303)
        payment = self.plan()["needs_sheets"][0]
        self.assertEqual(payment.cleared_movement_id, movement_id)
        self.assertFalse(self.plan()["posted_sheets"])
        with session_scope(self.engine) as db:
            self.assertIsNotNone(db.scalar(select(BillSetAside)).released_at)
            self.assertEqual(latest_balances(db)[self.destination].id, balance_id)

    def test_posted_other_account_requires_confirmation_and_updates_future_schedule(self):
        with session_scope(self.engine) as db:
            bill=create_bill(db,"Example policy",1800,self.today,0,payment_account_id=self.destination)
            schedule=enable_monthly_bill(db,bill,1800,confirmed=True)
            key=f"monthly:{schedule.id}:{self.today.replace(day=1)}"
            batch,_=save_import(db,db.get(PaymentAccount,self.checking),"checking.csv",csv_bytes([
                [str(self.today),"Example insurer","WITHDRAWAL","-18.00","2.00","Posted"]]))
            bank=db.scalar(select(ImportRow).where(ImportRow.batch_id==batch.id))
            balance=latest_balances(db)[self.checking].id
            reviewed=apply_row(db,bank.id,confirmed=True,today=self.today,
                same_day={self.checking:"included"},expected_versions={self.checking:balance})
            mid=reviewed.movement_id
            db.add(SavedImportSheetPost(movement_id=mid,row_id=bank.id,workbook_id="example",
                worksheet="DEC 26",category=bill.name,outcome="added"))
        self.assertIn(b"Review payment from Example checking",self.client.get(self.path).data)
        fields=dict(token=self.token(),version=self.plan()["version"],action="clear_other_account",
                    bill_key=key,movement_id=mid,change_default="yes")
        self.assertEqual(self.client.post(self.path,data=fields).status_code,400)
        fields['other_account']='yes'
        self.assertEqual(self.client.post(self.path,data=fields).status_code,303)
        self.assertEqual(self.client.post(self.path,data=fields).status_code,400)
        with session_scope(self.engine) as db:
            self.assertEqual(latest_balances(db)[self.checking].id,balance)
            self.assertEqual(db.get(type(schedule),schedule.id).payment_account_id,self.checking)
        payment,receipt=self.plan()["posted_sheets"][0]
        self.assertEqual(payment.account_id,self.checking)
        self.assertEqual(receipt.category,'Example policy')

    def test_adjusted_amount_requires_fresh_match(self):
        from bill_funding_lab import apply_adjustment
        payment = Mock(amount_cents=1800)
        match = dict(movement=Mock(id="bank", amount_cents=-500))
        with patch("bill_funding_lab.adjusted_withdrawal", return_value=match):
            for movement, amount in [("bank", "501"), ("other", "500")]:
                with self.assertRaises(ValueError):
                    apply_adjustment(None, self.plan(), {}, payment, movement, amount, False)
                self.assertEqual(payment.amount_cents, 1800)
            apply_adjustment(None, self.plan(), {}, payment, "bank", "500", False)
            self.assertEqual(payment.amount_cents, 500)

    def test_clear_bill_with_two_withdrawals_already_in_sheets(self):
        with session_scope(self.engine) as db:
            bill = create_bill(db, "Example split", 4400, self.today, 0, kind="subscription",
                               payment_account_id=self.destination)
            schedule = configure_schedule(db, bill, "monthly", 4393, self.today, confirmed=True)
            schedule.requires_two_withdrawals = True
            key = f"subscription:{schedule.id}:{self.today}"
            db.add(BillSetAside(bill_key=key, bill_name=bill.name, account_id=self.destination,
                               amount_cents=4400, kept_cents=4400))
            batch, _ = save_import(db, db.get(PaymentAccount, self.destination), "split.csv", csv_bytes([
                [str(self.today), "Example part A", "WITHDRAWAL", "-13.98", "36.02", "Posted"],
                [str(self.today), "Example part B", "WITHDRAWAL", "-29.95", "6.07", "Posted"],
                [str(self.today), "Other candidate", "WITHDRAWAL", "-5.00", "1.07", "Posted"],
            ]))
            balance_id = latest_balances(db)[self.destination].id
            movement_ids = []
            for row in db.scalars(select(ImportRow).where(ImportRow.batch_id == batch.id).order_by(ImportRow.id)).all():
                reviewed = apply_row(db, row.id, confirmed=True, today=self.today,
                                     same_day={self.destination: "included"},
                                     expected_versions={self.destination: balance_id})
                movement_ids.append(reviewed.movement_id)
                db.add(SavedImportSheetPost(movement_id=reviewed.movement_id, row_id=row.id,
                                           workbook_id="example", worksheet="DEC 26",
                                           category=bill.name, outcome="added"))
        self.assertIn(b"Clear with multiple withdrawals already in Sheets", self.client.get(self.path).data)
        form = dict(token=self.token(), version=self.plan()["version"], destination=self.destination,
                    action="clear_posted_split", bill_key=key, split_movement=movement_ids, confirm_split="yes")
        with patch("funding_routes.open_budget_worksheet", side_effect=AssertionError("Unexpected Sheets access")):
            for invalid in (movement_ids[:1], movement_ids):
                self.assertEqual(self.client.post(self.path, data=dict(form, split_movement=invalid)).status_code, 400)
            self.assertEqual(self.client.post(self.path, data=dict(form, split_movement=movement_ids[:2],
                                                                  confirm_split="")).status_code, 400)
            self.assertEqual(self.client.post(self.path, data=dict(form, split_movement=movement_ids[:2])).status_code, 303)
            payment, receipt = self.plan()["posted_sheets"][0]
            response = self.client.get(f"{self.path}/payments/{payment.id}/sheets")
            self.assertEqual(response.status_code, 303)
        self.assertEqual((payment.amount_cents, receipt.worksheet), (4393, "DEC 26"))
        self.assertIsNotNone(payment.cleared_at)
        with session_scope(self.engine) as db:
            self.assertCountEqual(db.scalars(select(SplitBillWithdrawal.movement_id)).all(), movement_ids[:2])
            self.assertIsNotNone(db.scalar(select(BillSetAside)).released_at)
            self.assertEqual(latest_balances(db)[self.destination].id, balance_id)

    def test_future_month_extra_can_be_added_revised_and_removed_in_both_cycles(self):
        class December(date):
            @classmethod
            def today(cls):
                return date(2040, 12, 23)

        with session_scope(self.engine) as db:
            payroll = create_income_source(db, "Year end")
            for payday in (date(2040, 12, 18), date(2041, 1, 1), date(2041, 1, 15)):
                create_official_pay_date(db, payroll.id, payday)
            for day in (4, 12):
                name = f"Future debt {day}"
                debt = create_debt(db, dict(name=name, debt_type="vehicle_loan"))
                bill = create_bill(db, name, 2500, date(2041, 1, day), 3, payment_account_id=self.destination)
                schedule = enable_monthly_bill(db, bill, 2500, confirmed=True, today=December.today())
                save_debt_bill_link(db, debt.id, schedule.id, 2500, expected_revision=0,
                                    request_key=name, note="Regular payment", confirmed=True)
        with patch("bill_funding_lab.date", December):
            for cycle, day in (("current", 4), ("next", 12)):
                url = self.path + "?cycle=" + cycle
                for extra in (500, 200, 0):
                    page = self.client.get(url)
                    self.assertIn(f"Plan this payment for Future debt {day}", page.text)
                    with session_scope(self.engine) as db:
                        plan = funding_plan(db, cycle, "")
                    row = next(r for r in plan["groups"][self.destination] if r["name"] == f"Future debt {day}")
                    self.assertEqual(row["lender_due"], 2500)
                    form = dict(token=self.token(), action="save_debt_plan", bill_key=row["key"],
                                version=plan["version"], remaining_due="25", optional_extra=str(extra))
                    self.assertEqual(self.client.post(url, data=form).status_code, 303)
                    with session_scope(self.engine) as db:
                        updated = funding_plan(db, cycle, "")
                    saved = next(r for r in updated["groups"][self.destination] if r["key"] == row["key"])
                    self.assertEqual(saved["amount_cents"], 2500 + 100 * extra)

    def test_cycle_review_confirms_only_entered_amounts(self):
        keys = {}
        with session_scope(self.engine) as db:
            for name, days, confirmed in (
                ("Statement arrived", 2, False), ("Nothing due", 3, False),
                ("Still waiting", 4, False), ("Reviewed early", 5, True),
                ("Next statement", 15, False),
            ):
                bill = create_bill(db, name, 5000, self.today + timedelta(days=days), 0)
                schedule = enable_monthly_bill(db, bill, 5000, confirmed=True, today=self.today)
                if confirmed:
                    confirm_month_amount(db, schedule, bill.bill_month, 5000, confirmed=True, today=self.today)
                keys[name] = f"monthly:{schedule.id}:{bill.bill_month}"

        url = f"{self.path}/confirm-amounts"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        for name in ("Statement arrived", "Nothing due", "Still waiting"):
            self.assertIn(name, page.get_data(as_text=True))
        for name in ("Reviewed early", "Next statement", "Adobe"):
            self.assertNotIn(name, page.get_data(as_text=True))
        self.assertIn("Next statement", self.client.get(f"{url}?cycle=next").get_data(as_text=True))
        with self.client.session_transaction() as cookie:
            token = cookie["bill_lab_amount_token"]
        form = {"token": token, "version": self.plan()["version"], "confirm": "yes"}
        form.update({f"amount_{keys[name]}": amount for name, amount in (
            ("Statement arrived", "62.50"), ("Nothing due", "invalid"), ("Still waiting", ""),
        )})
        self.assertEqual(self.client.post(url, data=form).status_code, 400)
        self.assertIn("Statement arrived", self.client.get(url).get_data(as_text=True))
        form[f"amount_{keys['Nothing due']}"] = "0.00"
        self.assertEqual(self.client.post(url, data=form).status_code, 303)
        remaining = self.client.get(url).get_data(as_text=True)
        self.assertIn("Still waiting", remaining)
        self.assertNotIn("Statement arrived", remaining)
        self.assertNotIn("Nothing due", remaining)
        with session_scope(self.engine) as db:
            self.assertIsNone(db.scalar(select(BillSetAside)))

    def test_reserve_current_annual_renewal_in_protected_account(self):
        due = self.today + timedelta(days=20)
        with session_scope(self.engine) as db:
            db.add(AnnualFundingSettings(id=1, account_id=self.destination))
            bill = create_bill(db, "Annual dues", 30000, due)
            schedule = enable_monthly_bill(db, bill, 30000, confirmed=True, today=self.today, frequency="yearly")
            key = f"yearly:{schedule.id}:{due.replace(day=1)}"
        page = self.client.get(self.path)
        self.assertIn(b"Already funded elsewhere", page.data)
        version = self.plan()["version"]
        fields = dict(token=self.token(), version=version, action="reserve_annual_renewal",
                      bill_key=key, reserve_account=self.source, confirm_reserve="yes")
        self.assertEqual(self.client.post(self.path, data=fields).status_code, 400)
        self.assertEqual(self.client.post(self.path, data={**fields, "override": "yes"}).status_code, 303)
        plan = self.plan()
        renewal = next(row for row in plan["groups"][self.destination] if row["key"] == key)
        self.assertEqual((renewal["assigned"], renewal["renewal_remaining"], renewal["conflict"]), (30000, 0, False))
        self.assertEqual(plan["reserved"][self.source], 30000)
        self.assertEqual(plan["annual_account_id"], self.destination)
        with session_scope(self.engine) as db:
            allocation = db.scalar(select(BillSetAside).where(BillSetAside.bill_key == key))
            self.assertTrue(allocation.renewal_reserve)
            self.assertEqual(allocation.account_id, self.source)
            self.assertEqual(latest_balances(db)[self.source].amount_cents, 50000)
            self.assertIsNone(db.scalar(select(AccountTransfer)))
            with self.assertRaisesRegex(ValueError, "payment account"):
                mark_payment_sent(db, cycle="current", default_id="", version=plan["version"],
                                  destination=self.destination, bill_key=key, amount=30000, sent_date=self.today)
        self.assertEqual(self.client.post(self.path, data={**fields, "override": "yes"}).status_code, 400)

    def test_annual_bills_use_savings_and_carry_partial_monthly_targets_to_renewal(self):
        jan, feb, apr = date(2027, 1, 4), date(2027, 2, 6), date(2027, 4, 25)
        due = date(2027, 4, 30)
        with session_scope(self.engine) as db:
            payroll = create_income_source(db, "Annual planning payroll")
            for day in (date(2027, 1, 1), date(2027, 1, 15), date(2027, 2, 5), date(2027, 2, 19),
                        date(2027, 4, 23), date(2027, 5, 7), date(2027, 5, 21)):
                create_official_pay_date(db, payroll.id, day)
            account = db.get(PaymentAccount, self.destination)
            record_balance(db, account, 50000, jan, today=jan)
            registration = create_bill(db, "Registration", 24000, due, 3, payment_account_id=self.checking)
            schedule = enable_monthly_bill(db, registration, 24000, confirmed=True, today=jan, frequency="yearly")
            service = create_bill(db, "Yearly plan", 12000, due, 3, kind="subscription")
            configure_schedule(db, service, "yearly", 12000, due, confirmed=True, today=jan)
            key = f"yearly:{schedule.id}:{due.replace(day=1)}"

        def get_plan(day, cycle="current"):
            with session_scope(self.engine) as db:
                return funding_plan(db, cycle, "", today=day)

        def annual_row(plan):
            return next(row for row in plan["groups"][self.destination] if row["key"] == key)

        class JanuaryDate(date):
            @classmethod
            def today(cls):
                return jan

        with patch("bill_funding_lab.date", JanuaryDate):
            self.client.get(self.path)
            configured = self.client.post(self.path, data=dict(token=self.token(), version=get_plan(jan)["version"],
                action="save_annual_savings", annual_account=self.destination))
            self.assertEqual(configured.status_code, 303)
            self.assertIn(b"Set aside now", self.client.get(self.path).data)
        january = get_plan(jan)
        self.assertEqual(annual_row(january)["remaining"], 6000)
        self.assertEqual([r["remaining"] for r in january["groups"][self.destination] if r["name"] == "Yearly plan"],
                         [3000])
        with patch("bill_funding_lab.date", JanuaryDate):
            partial = self.client.post(self.path, data={
                "token": self.token(), "version": january["version"], "destination": self.destination,
                "bill": key, "keep": "20", "transfer_amount": "0", "confirm": "yes",
                "annual_amount_" + key: "20",
            })
            self.assertEqual(partial.status_code, 303)
        later_in_january = annual_row(get_plan(date(2027, 1, 16)))
        self.assertEqual((later_in_january["annual_target"]["target"], later_in_january["remaining"]),
                         (6000, 4000))
        self.assertEqual(later_in_january["renewal_remaining"], 22000)
        self.assertEqual(annual_row(get_plan(feb))["remaining"], 7334)
        renewal = annual_row(get_plan(apr))
        self.assertTrue(renewal["annual_target"]["due_now"])
        self.assertEqual(renewal["remaining"], 22000)
        with session_scope(self.engine) as db:
            saved = db.scalar(select(BillSetAside).where(BillSetAside.bill_key == key))
            self.assertEqual(saved.funding_month, date(2027, 1, 1))
        class RenewalDate(date):
            @classmethod
            def today(cls):
                return apr

        april = get_plan(apr)
        with session_scope(self.engine) as db:
            confirm_funding(db, cycle="current", default_id="", version=april["version"],
                            destination=self.destination, selected=[key], kept=22000, transfer_amount=0,
                            source="", transfer_date=None, confirmed=True, override=False, today=apr)
        with patch("bill_funding_lab.date", RenewalDate):
            review = dict(cycle="current", default_id="", version=get_plan(apr)["version"])
            with self.assertRaisesRegex(ValueError, "full annual renewal"):
                with session_scope(self.engine) as db:
                    mark_payment_sent(db, destination=self.destination, bill_key=key,
                                      amount=22000, sent_date=apr, **review)
            with session_scope(self.engine) as db:
                mark_payment_sent(db, destination=self.destination, bill_key=key,
                                  amount=24000, sent_date=apr, **review)
                account = db.get(PaymentAccount, self.destination)
                batch, _ = save_import(db, account, "registration.csv", csv_bytes([
                    [str(apr), "Annual registration", "WITHDRAWAL", "-240.00", "260.00", "Posted"],
                ]))
                bank_row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
                movement = apply_row(db, bank_row.id, confirmed=True, today=apr,
                                     expected_versions={self.destination: latest_balances(db)[self.destination].id})
                movement_id = movement.movement_id
            pending = get_plan(apr)
            with session_scope(self.engine) as db:
                clear_sent_payment(db, cycle="current", default_id="", version=pending["version"],
                                   payment_id=str(pending["pending"][0].id), movement_id=movement_id)
        self.assertEqual(get_plan(apr)["reserved"][self.destination], 0)
        may = get_plan(date(2027, 5, 8))
        next_registration = next(row for row in may["groups"][self.destination] if row["name"] == "Registration")
        self.assertEqual(next_registration["remaining"], 2000)
        self.assertEqual(next_registration["assigned"], 0)

    def test_strategy_handoff_prefills_then_allows_changing_debt_and_amount(self):
        with session_scope(self.engine) as db:
            names = ("Suggested debt", "Other debt")
            debts = [create_debt(db, dict(name=name, debt_type="vehicle_loan")) for name in names]
            links = []
            for debt in debts:
                bill = create_bill(db, debt.name, 20000, self.today, 0, payment_account_id=self.destination)
                schedule = enable_monthly_bill(db, bill, 20000, confirmed=True, today=self.today)
                links.append(save_debt_bill_link(db, debt.id, schedule.id, 20000, expected_revision=0,
                    request_key=debt.name, note="Regular payment", confirmed=True))
            month = self.today.replace(day=1)
            db.add(DebtCyclePlan(link_id=links[1].id, bill_month=month, remaining_cents=5000, extra_cents=1000))
            recommended_id = debts[0].id
            first_link, second_link = [link.id for link in links]
        url = self.path + "/debt-extra"
        response = self.client.post(url, data=dict(action="prefill", recommended_debt=recommended_id,
                                                  billing_month=month.strftime("%Y-%m"), extra="50.00"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Lender remaining due for Suggested debt', response.data)
        self.assertIn(b'name="extra" inputmode="decimal" value="50.00"', response.data)
        with session_scope(self.engine) as db:
            self.assertIsNone(db.get(DebtCyclePlan, (first_link, month)))
            self.assertEqual(db.get(DebtCyclePlan, (second_link, month)).extra_cents, 1000)
        original = re.search(rb'name="reviewed_option" value="([^"]+)"', response.data).group(1).decode()
        other = re.search(rb'<option value="([^"]+)"\s*>Other debt', response.data).group(1).decode()
        values = dict(token=self.token(), billing_month=month.strftime("%Y-%m"), option=other,
                      reviewed_option=original, extra="35.00")
        self.assertEqual(self.client.post(url, data=dict(values, action="save", remaining_due="50")).status_code, 400)
        reviewed = self.client.post(url, data=dict(values, action="select"))
        self.assertIn(b'Lender remaining due for Other debt', reviewed.data)
        self.assertIn(b'name="remaining_due" inputmode="decimal" value="50.00"', reviewed.data)
        self.assertEqual(self.client.post(url, data=dict(values, reviewed_option=other, action="save",
                                                        remaining_due="50")).status_code, 303)
        with session_scope(self.engine) as db:
            self.assertIsNone(db.get(DebtCyclePlan, (first_link, month)))
            stored = db.get(DebtCyclePlan, (second_link, month))
            self.assertEqual((stored.remaining_cents, stored.extra_cents), (5000, 3500))
            self.assertEqual(list(db.scalars(select(BillSetAside))), [])

    def test_december_due_bill_routes_by_january_withdrawal_and_pins_retry_workbook(self):
        due, posted = date(2026, 12, 30), date(2027, 1, 2)
        with session_scope(self.engine) as db:
            account = create_account(db, "Rollover checking")
            record_balance(db, account, 5000, due, today=posted)
            bill = create_bill(db, "Rollover bill", 2000, due, 3, payment_account_id=account.id)
            batch, _ = save_import(db, account, "example.csv", csv_bytes([
                [str(posted), "Rollover withdrawal", "WITHDRAWAL", "-20.00", "30.00", "Posted"],
            ]))
            row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
            movement = apply_row(db, row.id, confirmed=True, today=posted,
                                 expected_versions={account.id: latest_balances(db)[account.id].id})
            key = f"bill:{bill.id}"
            payment = SentBillPayment(bill_key=key, active_key=key, occurrence_id=bill.id, bill_name=bill.name,
                                      account_id=account.id, amount_cents=2000, sent_date=due,
                                      cleared_movement_id=movement.movement_id,
                                      cleared_at=datetime.combine(posted, datetime.min.time()))
            db.add(payment)
            db.flush()
            payment_id = payment.id
        credentials = self.root / "synthetic.json"
        credentials.touch()
        workbook_ids = {"2027": "january-test-workbook-id"}
        self.client.application.config.update(BUDGET_CREDENTIALS_FILE=str(credentials),
                                              BUDGET_WORKBOOK_IDS=workbook_ids)
        url = f"{self.path}/payments/{payment_id}/sheets"
        response = self.client.get(url)
        self.assertIn(b"2027 budget workbook", response.data)
        self.assertIn(b"<dd>JAN</dd>", response.data)
        with self.client.session_transaction() as cookie:
            token = cookie["payment_sheet_token"]
        payload = dict(token=token, confirm="yes", category="Adobe", workbook_id=workbook_ids["2027"], worksheet="JAN",
                       clearance=f"{payment.cleared_movement_id}:{payment.cleared_at.isoformat()}")
        sheet = Mock(spreadsheet_id=workbook_ids["2027"])
        sheet.get_all_values.return_value = []
        with patch("funding_routes.open_budget_worksheet", return_value=sheet) as open_sheet:
            self.assertIn(b"Posted to row 69", self.client.post(url, data=payload).data)
            open_sheet.assert_called_once_with(str(credentials), "2027 budget workbook", "JAN",
                                               spreadsheet_id=workbook_ids["2027"])
            workbook_ids["2027"] = "different-test-workbook-id"
            sheet.spreadsheet_id = workbook_ids["2027"]
            self.assertEqual(self.client.post(url, data=dict(
                payload, workbook_id=workbook_ids["2027"])).status_code, 409)
            sheet.batch_update.assert_called_once()
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(type(bill), bill.id).due_date, due)
            self.assertEqual(db.get(SentBillPayment, payment_id).sheets_workbook_id, "january-test-workbook-id")

    def test_payment_fee_override_funds_and_matches_one_total(self):
        with session_scope(self.engine) as db:
            bill = create_bill(db, "Fee example", 2000, self.today, 0, payment_account_id=self.destination)
            schedule = enable_monthly_bill(db, bill, 2000, confirmed=True, today=self.today)
            bill_id = bill.id
            key = f"monthly:{schedule.id}:{self.today.replace(day=1)}"
        settings = f"/bills/{bill_id}/payment-fee"
        self.assertEqual(self.client.get(settings).status_code, 200)
        with self.client.session_transaction() as cookie:
            settings_token = cookie["bill_form_token"]
        self.assertEqual(self.client.post(settings, data=dict(
            token=settings_token, previous_fee="0.00", fee="5")).status_code, 303)
        self.assertIn(b"Includes $5.00 payment fee", self.client.get(self.path).data)
        fee = dict(token=self.token(), version=self.plan()["version"], bill_key=key, action="save_payment_fee")
        self.assertEqual(self.client.post(self.path, data=dict(fee, payment_fee="0")).status_code, 303)
        self.assertNotIn(b"Includes $5.00 payment fee", self.client.get(self.path).data)
        self.assertEqual(self.client.post(self.path, data=dict(
            fee, version=self.plan()["version"], payment_fee="2.50")).status_code, 303)
        form = dict(token=self.token(), version=self.plan()["version"], destination=self.destination,
                    bill=key, keep="22.50", transfer_amount="0", confirm="yes")
        self.assertEqual(self.client.post(self.path, data=form).status_code, 303)
        sent = dict(token=self.token(), version=self.plan()["version"], destination=self.destination,
                    bill_key=key, action="sent", sent_date=str(self.today))
        self.assertEqual(self.client.post(self.path, data=dict(sent, sent_amount="20")).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(sent, sent_amount="22.50")).status_code, 303)
        self.assertEqual(self.client.post(settings, data=dict(
            token=settings_token, previous_fee="5.00", fee="7")).status_code, 303)
        with session_scope(self.engine) as db:
            account = db.get(PaymentAccount, self.destination)
            batch, _ = save_import(db, account, "example.csv", csv_bytes([
                [str(self.today), "Bill with fee", "WITHDRAWAL", "-22.50", "27.50", "Posted"],
            ]))
            bank_row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
            movement = apply_row(db, bank_row.id, confirmed=True,
                                 same_day={self.destination: "apply"},
                                 expected_versions={self.destination: latest_balances(db)[self.destination].id})
            movement_id = movement.movement_id
        plan = self.plan()
        payment = plan["pending"][0]
        self.assertEqual((payment.payment_cents, payment.fee_cents, payment.amount_cents), (2000, 250, 2250))
        self.assertEqual(self.client.post(self.path, data=dict(
            token=self.token(), version=plan["version"], action="clear",
            payment_id=payment.id, movement_id=movement_id)).status_code, 303)
        sheets = self.client.get(f"{self.path}/payments/{payment.id}/sheets")
        self.assertIn(b"$20.00 payment + $2.50 fee", sheets.data)
        self.assertIn(b"$22.50", sheets.data)

    def test_hybrid_minimum_respects_posted_fees_extras_and_existing_reservations(self):
        import json
        from debt_models import HybridPlan
        from debt_routes import debts
        self.client.application.register_blueprint(debts)
        month=self.today.replace(day=1)
        period=month.isoformat()[:7]
        with session_scope(self.engine) as db:
            debt=create_debt(db,dict(name="Test vehicle",debt_type="vehicle_loan"))
            bill=create_bill(db,"Test vehicle",20000,self.today,0,payment_account_id=self.destination)
            schedule=enable_monthly_bill(db,bill,20000,confirmed=True,today=self.today)
            schedule.default_fee_cents=500
            link=save_debt_bill_link(db,debt.id,schedule.id,20000,expected_revision=0,
                request_key="hybrid-test",note="Regular payment",confirmed=True)
            key=f"monthly:{schedule.id}:{month}"
            db.add(BillSetAside(bill_key=key,bill_name=bill.name,account_id=self.destination,
                                amount_cents=7500,kept_cents=7500))
            db.add(DebtCyclePlan(link_id=link.id,bill_month=month,remaining_cents=20000,extra_cents=1000))
            settings=dict(minimums={period:{debt.id:15000}},
                          posted={debt.id:[dict(day=str(month),amount=5000)]})
            db.add(HybridPlan(id=1,revision=1,settings=json.dumps(settings)))
        def row():
            return next(r for r in self.plan()["groups"][self.destination] if r["key"]==key)
        self.assertEqual(row()["remaining"],4000)
        self.assertIn(b'Edit minimum in Hybrid payoff',self.client.get(self.path).data)
        with session_scope(self.engine) as db:
            settings['minimums'][period][debt.id]=0
            db.get(HybridPlan,1).settings=json.dumps(settings)
        self.assertEqual((row()['amount_cents'],row()['excess']),(1500,6000))
        with session_scope(self.engine) as db:
            settings['minimums']={}
            db.get(HybridPlan,1).settings=json.dumps(settings)
        self.assertEqual(row()['remaining'],14000)

    def test_autopay_then_manual_extra_requires_two_distinct_withdrawals(self):
        from bill_funding_lab import clear_autopay, csv_bill_choices, cycle_progress, undo_clearance
        with session_scope(self.engine) as db:
            debt = create_debt(db, dict(name="Laptop", debt_type="other_installment"))
            bill = create_bill(db, "Laptop", 1800, self.today, 0, payment_account_id=self.destination)
            schedule = enable_monthly_bill(db, bill, 1800, confirmed=True, today=self.today)
            schedule.autopay = True
            link = save_debt_bill_link(db, debt.id, schedule.id, 1800, expected_revision=0,
                                       request_key="steps-test", note="Regular payment", confirmed=True)
            month = self.today.replace(day=1)
            key = f"monthly:{schedule.id}:{month}"
            db.add(DebtCyclePlan(link_id=link.id, bill_month=month, remaining_cents=1800, extra_cents=500))
            db.add(BillSetAside(bill_key=key, bill_name=bill.name, account_id=self.destination,
                                amount_cents=2300, kept_cents=2300))
            batch, _ = save_import(db, db.get(PaymentAccount, self.destination), "steps.csv", csv_bytes([
                [str(self.today), "Regular", "WITHDRAWAL", "-18.00", "32.00", "Posted"],
                [str(self.today), "Extra", "WITHDRAWAL", "-5.00", "27.00", "Posted"]]))
            movements = []
            for bank in db.scalars(select(ImportRow).where(ImportRow.batch_id == batch.id).order_by(ImportRow.row_number)):
                reviewed = apply_row(db, bank.id, confirmed=True, today=self.today,
                                     same_day={self.destination: "included"},
                                     expected_versions={self.destination: latest_balances(db)[self.destination].id})
                movements.append(reviewed.movement_id)
        regular, extra = movements
        def review():
            return dict(cycle='current', default_id='', version=self.plan()['version'])
        self.assertIn(b'Waiting for Autopay', self.client.get(self.path).data)
        send = dict(destination=self.destination, bill_key=key, amount=500, sent_date=self.today)
        with self.assertRaises(ValueError), session_scope(self.engine) as db:
            mark_payment_sent(db, **review(), **send)
        with session_scope(self.engine) as db:
            plan = self.plan()
            for movement, expected in [(regular, True), (extra, False)]:
                choices = csv_bill_choices(db, plan, db.get(ImportMovement, movement))
                self.assertEqual(any(c['row']['key'] == key for c in choices), expected)
            clear_autopay(db, **review(), destination=self.destination, bill_key=key,
                          movement_id=regular, confirmed=True)
        plan = self.plan()
        parent = plan['needs_sheets'][0]
        self.assertEqual(plan['reserved'][self.destination], 500)
        self.assertIn(key, plan['locked_keys'])
        self.assertIn(b'Manual payment needed', self.client.get(self.path).data)
        self.assertEqual(cycle_progress(plan)['posted'], 0)
        with session_scope(self.engine) as db:
            mark_payment_sent(db, **review(), **send)
        pending = self.plan()['pending'][0]
        with self.assertRaises(ValueError), session_scope(self.engine) as db:
            undo_clearance(db, **review(), payment_id=str(parent.id))
        with self.assertRaises(ValueError), session_scope(self.engine) as db:
            clear_sent_payment(db, **review(), payment_id=str(pending.id), movement_id=regular)
        with session_scope(self.engine) as db:
            clear_sent_payment(db, **review(), payment_id=str(pending.id), movement_id=extra)
        plan = self.plan()
        self.assertEqual(plan['reserved'].get(self.destination, 0), 0)
        self.assertEqual(len(plan['needs_sheets']), 2)
        self.assertEqual(cycle_progress(plan)['posted'], 1)
        self.assertEqual(plan['balances'][self.destination].amount_cents, 5000)
        # Isolate this obligation to check the two independent receipt requirements.
        step = cycle_progress(plan)['steps'][0]
        isolated = dict(plan, groups={self.destination: [step]}, unassigned=[], posted_ids={pending.id})
        self.assertFalse(cycle_progress(isolated)['complete'])
        isolated['posted_ids'].add(parent.id)
        self.assertTrue(cycle_progress(isolated)['complete'])
        with session_scope(self.engine) as db:
            undo_clearance(db, **review(), payment_id=str(pending.id))
        restored = self.plan()
        self.assertEqual(restored['reserved'][self.destination], 500)
        self.assertIsNotNone(cycle_progress(restored)['steps'][0]['manual_after'])
        self.assertEqual(restored['pending'][0].id, pending.id)

    def test_debt_plan_keeps_set_aside_until_excess_is_explicitly_released(self):
        with session_scope(self.engine) as db:
            debt = create_debt(db, dict(name="Example vehicle", debt_type="vehicle_loan"))
            bill = create_bill(db, "Example vehicle", 20000, self.today, 0, payment_account_id=self.destination)
            schedule = enable_monthly_bill(db, bill, 20000, confirmed=True, today=self.today)
            link = save_debt_bill_link(db, debt.id, schedule.id, 20000, expected_revision=0,
                                      request_key="vehicle-test", note="Regular payment", confirmed=True)
            key = f"monthly:{schedule.id}:{self.today.replace(day=1)}"
            db.add(BillSetAside(bill_key=key, bill_name=bill.name, account_id=self.destination,
                               amount_cents=7500, kept_cents=7500))
        self.assertIn(b"Plan this payment for Example vehicle", self.client.get(self.path).data)
        data = dict(token=self.token(), version=self.plan()["version"], action="save_debt_plan",
                    bill_key=key, remaining_due="0", optional_extra="0")
        self.assertEqual(self.client.post(self.path, data=data).status_code, 303)
        with session_scope(self.engine) as db:
            db.get(type(schedule), schedule.id).default_fee_cents = 500
        zero = next(row for row in self.plan()["groups"][self.destination] if row["key"] == key)
        self.assertEqual((zero["amount_cents"], zero["fee_cents"]), (0, 0))
        with session_scope(self.engine) as db:
            db.get(type(schedule), schedule.id).default_fee_cents = 0
        data = dict(data, version=self.plan()["version"], optional_extra="25.00")
        self.assertEqual(self.client.post(self.path, data=data).status_code, 303)
        self.assertEqual(self.client.post(self.path, data=data).status_code, 400)
        plan = self.plan()
        row = next(row for row in plan["groups"][self.destination] if row["key"] == key)
        self.assertEqual((row["amount_cents"], row["assigned"], row["excess"]), (2500, 7500, 5000))
        self.assertIn(b"Release $50.00 excess", self.client.get(self.path).data)
        self.assertEqual(self.client.post(self.path, data=dict(
            token=self.token(), version=plan["version"], destination=self.destination, bill_key=key,
            action="release_debt_excess")).status_code, 303)
        plan = self.plan()
        row = next(row for row in plan["groups"][self.destination] if row["key"] == key)
        self.assertEqual((row["assigned"], row["remaining"], row["excess"]), (2500, 0, 0))
        self.assertEqual(self.client.post(self.path, data=dict(
            data, version=plan["version"], optional_extra="20")).status_code, 303)
        plan = self.plan()
        payload = dict(token=self.token(), version=plan["version"], destination=self.destination,
                       bill_key=key, action="sent", sent_date=str(self.today))
        self.assertEqual(self.client.post(self.path, data=dict(payload, sent_amount="25")).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(payload, sent_amount="20")).status_code, 303)
        with session_scope(self.engine) as db:
            self.assertEqual(db.get(type(link), link.id).baseline_cents, 20000)
            self.assertEqual(latest_balances(db)[self.destination].amount_cents, 5000)
            account = db.get(PaymentAccount, self.destination)
            batch, _ = save_import(db, account, "vehicle.csv", csv_bytes([
                [str(self.today), "Bank vehicle payment", "WITHDRAWAL", "-20.00", "30.00", "Posted"],
            ]))
            bank_row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id))
            movement = apply_row(db, bank_row.id, confirmed=True,
                                 same_day={self.destination: "apply"},
                                 expected_versions={self.destination: latest_balances(db)[self.destination].id})
            movement_id = movement.movement_id
        plan = self.plan()
        self.assertEqual(plan["pending"][0].amount_cents, 2000)
        clearance = dict(token=self.token(), version=plan["version"], action="clear",
                         payment_id=plan["pending"][0].id, movement_id=movement_id)
        self.assertEqual(self.client.post(self.path, data=clearance).status_code, 303)
        plan = self.plan()
        self.assertEqual(plan["reserved"][self.destination], 500)
        self.assertEqual(self.client.post(self.path, data=dict(
            clearance, version=plan["version"], action="undo_clearance")).status_code, 303)
        self.assertEqual(self.plan()["reserved"][self.destination], 2500)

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

    def test_sent_payment_preserves_set_aside_and_can_be_corrected(self):
        self.client.get(self.path)
        plan = self.plan()
        bill_key = plan["groups"][self.checking][0]["key"]
        sent = dict(token=self.token(), version=plan["version"], destination=self.checking,
                    action="sent", bill_key=bill_key, sent_amount="19.99", sent_date=self.today.isoformat())
        self.assertEqual(self.client.post(self.path, data=sent).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(
            token=self.token(), version=plan["version"], destination=self.checking,
            bill=bill_key, keep="20", transfer_amount="0", confirm="yes",
        )).status_code, 303)
        plan = self.plan()
        sent["version"] = plan["version"]
        self.assertEqual(self.client.post(self.path, data={**sent, "sent_amount": "20.01"}).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=sent).status_code, 303)
        self.assertEqual(self.client.post(self.path, data=sent).status_code, 400)
        next_view = self.client.get(self.path + "?cycle=next").data
        self.assertIn(b"Payments awaiting clearance", next_view)
        self.assertIn(b"$19.99", next_view)
        plan = self.plan()
        self.assertEqual(plan["reserved"][self.checking], 2000)
        self.assertEqual(plan["balances"][self.checking].amount_cents, 2000)
        self.assertEqual(self.client.post(self.path, data=dict(
            token=self.token(), version=plan["version"], action="release", allocation_id=plan["active"][0].id,
        )).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=dict(
            token=self.token(), version=plan["version"], action="undo_sent", payment_id=plan["pending"][0].id,
        )).status_code, 303)
        plan = self.plan()
        self.assertEqual(plan["pending"], [])
        self.assertEqual(plan["reserved"][self.checking], 2000)
        self.assertEqual(self.client.post(self.path, data={**sent, "version": plan["version"]}).status_code, 303)
        with session_scope(self.engine) as db:
            payments = list(db.scalars(select(SentBillPayment).order_by(SentBillPayment.id)))
            self.assertIsNotNone(payments[0].voided_at)
            self.assertEqual(payments[1].active_key, bill_key)
            self.assertEqual(list(db.scalars(select(AccountTransfer))), [])

    def test_clearance_matches_one_confirmed_withdrawal_without_reapplying_it(self):
        with session_scope(self.engine) as db:
            checking = db.get(PaymentAccount, self.checking)
            record_balance(db, checking, 4000, self.today)
            create_bill(db, "Other bill", 2000, self.today + timedelta(days=2), 0,
                        payment_account_id=checking.id)
        self.client.get(self.path)
        token = self.token()
        plan = self.plan()
        keys = [row["key"] for row in plan["groups"][self.checking]]
        self.assertEqual(self.client.post(self.path, data=dict(
            token=token, version=plan["version"], destination=self.checking, bill=keys,
            keep="40", transfer_amount="0", confirm="yes",
        )).status_code, 303)
        for key in keys:
            self.assertEqual(self.client.post(self.path, data=dict(
                token=token, version=self.plan()["version"], destination=self.checking,
                action="sent", bill_key=key, sent_amount="20", sent_date=self.today.isoformat(),
            )).status_code, 303)
        with session_scope(self.engine) as db:
            checking = db.get(PaymentAccount, self.checking)
            batch, _ = save_import(db, checking, "checking.csv", csv_bytes([
                [self.today.isoformat(), "Bank Adobe Payment", "WITHDRAWAL", "-20.00", "20.00", "Posted"],
                [self.today.isoformat(), "Still processing", "WITHDRAWAL", "-20.00", "0.00", "Pending"],
            ]))
            row = db.scalar(select(ImportRow).where(ImportRow.batch_id == batch.id, ImportRow.row_number == 2))
            reviewed = apply_row(db, row.id, confirmed=True,
                                 same_day={self.checking: "apply"},
                                 expected_versions={self.checking: latest_balances(db)[self.checking].id})
            movement_id = reviewed.movement_id
        response = self.client.get(self.path)
        self.assertIn(b"Bank Adobe Payment", response.data)
        self.assertNotIn(b"Still processing", response.data)
        plan = self.plan()
        adobe = next(payment for payment in plan["pending"] if payment.bill_name == "Adobe")
        form = dict(token=token, version=plan["version"], action="clear",
                    payment_id=adobe.id, movement_id=movement_id)
        self.assertEqual(self.client.post(self.path, data={**form, "movement_id": "missing"}).status_code, 400)
        self.assertEqual(self.client.post(self.path, data=form).status_code, 303)
        self.assertEqual(self.client.post(self.path, data=form).status_code, 400)
        plan = self.plan()
        self.assertEqual(plan["balances"][self.checking].amount_cents, 2000)
        self.assertEqual(plan["reserved"][self.checking], 2000)
        self.assertEqual(plan["needs_sheets"][0].cleared_movement_id, movement_id)
        form.update(version=plan["version"], payment_id=plan["pending"][0].id)
        self.assertEqual(self.client.post(self.path, data=form).status_code, 400)
        response = self.client.get(self.path)
        self.assertIn(b"Needs Sheets posting", response.data)
        self.assertIn(b"No matching confirmed withdrawal yet.", response.data)

        sheet_path = f"{self.path}/payments/{adobe.id}/sheets"
        credentials = self.root / "synthetic-credentials.json"
        credentials.touch()
        self.client.application.config.update(BUDGET_SPREADSHEET_NAME="Synthetic budget",
                                              BUDGET_CREDENTIALS_FILE=str(credentials))
        worksheet = Mock()
        worksheet.get_all_values.return_value = []
        month = MONTH_CHOICES[self.today.month - 1]
        with patch("funding_routes.open_budget_worksheet", return_value=worksheet) as open_sheet:
            preview = self.client.get(sheet_path)
            self.assertIn(b"Bank Adobe Payment", preview.data)
            self.assertIn(month.encode(), preview.data)
            open_sheet.assert_not_called()
            with self.client.session_transaction() as cookie:
                sheet_token = cookie["payment_sheet_token"]
            match = self.plan()["needs_sheets"][0]
            review = dict(token=sheet_token, category="Adobe", confirm="yes",
                          clearance=f"{match.cleared_movement_id}:{match.cleared_at.isoformat()}")
            self.assertEqual(self.client.post(sheet_path, data={**review, "confirm": ""}).status_code, 400)
            open_sheet.assert_not_called()
            def fail_receipt(conn, cursor, statement, parameters, context, executemany):
                if statement.startswith("INSERT INTO bill_payment_sheet_receipts"):
                    raise OperationalError(statement, parameters, RuntimeError("Synthetic receipt failure"))

            event.listen(Engine, "before_cursor_execute", fail_receipt)
            try:
                response = self.client.post(sheet_path, data=review)
            finally:
                event.remove(Engine, "before_cursor_execute", fail_receipt)
            self.assertEqual(response.status_code, 503)
            self.assertIn(b"Needs Sheets posting", self.client.get(self.path).data)
            blocked_plan = self.plan()
            undo = self.client.post(self.path, data={
                "token": token, "version": blocked_plan["version"], "action": "undo_clearance",
                "payment_id": adobe.id,
            })
            self.assertEqual(undo.status_code, 400)
            self.assertIn(b"previous Sheets posting attempt", undo.data)
            open_sheet.assert_called_once_with(str(credentials), "Synthetic budget", month)
            self.assertIn({"range": "I69:I69", "values": [["Adobe"]]}, worksheet.batch_update.call_args.args[0])

            row = [""] * 16
            row[7], row[8], row[10], row[14], row[15] = (
                self.today.strftime("%m/%d/%Y"), "Adobe", "20.00", "Example checking", "Bank Adobe Payment")
            worksheet.get_all_values.return_value = [[] for _ in range(68)] + [row]
            worksheet.batch_update.reset_mock()
            response = self.client.post(sheet_path, data=review)
            self.assertIn(b"No duplicate was added", response.data)
            worksheet.batch_update.assert_not_called()
            lab = self.client.get(self.path).data
            self.assertNotIn(b"Needs Sheets posting", lab)
            self.assertIn(b"Posted to Sheets", lab)
            self.assertIn(b"Synthetic budget", lab)
            self.assertEqual(self.plan()["posted_sheets"][0][1].category, "Adobe")

            row[8] = "MISC"
            worksheet.batch_update.reset_mock()
            response = self.client.post(sheet_path, data=review)
            self.assertEqual(response.status_code, 409)
            self.assertIn(b"<strong>MISC</strong>", response.data)
            worksheet.batch_update.assert_not_called()

            worksheet.get.return_value = [['="MISC"']]
            corrected_review = {**review, "category": "Subscriptions", "expected_category": "MISC"}
            response = self.client.post(sheet_path, data=corrected_review)
            self.assertEqual(response.status_code, 409)
            worksheet.batch_update.assert_not_called()

            worksheet.get.return_value = [["MISC"]]
            response = self.client.post(sheet_path, data=corrected_review)
            self.assertIn(b"Updated the category", response.data)
            worksheet.batch_update.assert_called_once_with([{"range": "I69", "values": [["Subscriptions"]]}])
            self.assertEqual(self.plan()["posted_sheets"][0][1].category, "Subscriptions")
            row[8] = "Subscriptions"
            worksheet.batch_update.reset_mock()
            response = self.client.post(sheet_path, data={**review, "category": "Subscriptions"})
            self.assertIn(b"No duplicate was added", response.data)
            worksheet.batch_update.assert_not_called()

    def test_older_unposted_payments_stay_in_the_queue(self):
        with session_scope(self.engine) as db:
            movements = [ImportMovement(kind="transaction", account_id=self.checking,
                                       movement_date=self.today, amount_cents=-100) for _ in range(21)]
            db.add_all(movements)
            db.flush()
            for index, movement in enumerate(movements):
                key = f"bill:queue-{index}"
                db.add(SentBillPayment(bill_key=key, active_key=key, bill_name=f"Queue bill {index}",
                                       account_id=self.checking, amount_cents=100, sent_date=self.today,
                                       cleared_movement_id=movement.id,
                                       cleared_at=datetime.combine(self.today, datetime.min.time()) + timedelta(seconds=index)))
        self.assertEqual(len(self.plan()["needs_sheets"]), 21)
        self.assertIn(b"Queue bill 0", self.client.get(self.path).data)

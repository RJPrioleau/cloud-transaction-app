from datetime import date
import unittest

import tests.test_account_balances as account_tests
from bill_funding_models import AnnualFundingSettings, BillSetAside
from bill_repository import create_bill
from database import session_scope
from income_repository import create_income_source, create_official_pay_date
from monthly_bill_repository import enable_monthly_bill
from paycheck_preview import debt_funding_window, forecast_extra_limit, paycheck_preview


class AnnualPaycheckFundingTests(unittest.TestCase):
    setUp = account_tests.AccountBalanceTests.setUp

    def seed(self, amounts, saved_cents=0):
        start, renewal = date(2027, 1, 1), date(2027, 4, 30)
        with session_scope(self.engine) as db:
            db.add(AnnualFundingSettings(id=1, account_id=self.account.id))
            source = create_income_source(db, "Example wages")
            for month, amount in enumerate(amounts, 1):
                payday = create_official_pay_date(db, source.id, date(2027, month, 10))
                payday.expected_net_override_cents = amount
            bill = create_bill(db, "Registration", 24000, renewal, 3)
            schedule = enable_monthly_bill(db, bill, 24000, confirmed=True, today=start, frequency="yearly")
            if saved_cents:
                db.add(BillSetAside(bill_key=f"yearly:{schedule.id}:{renewal.replace(day=1)}",
                                   bill_name=bill.name, account_id=self.account.id,
                                   funding_month=start, amount_cents=saved_cents, kept_cents=saved_cents))
        return start

    def test_monthly_targets_reduce_paycheck_and_debt_money_only_once(self):
        start = self.seed([10000] * 4, saved_cents=2000)
        with session_scope(self.engine) as db:
            preview = paycheck_preview(db, start, 120)
            window = debt_funding_window(db, start, start)
        self.assertEqual([pay["left"] for pay in preview["paychecks"]], [6000, 4000, 4000, 4000])
        allocated = [allocation for pay in preview["paychecks"] for allocation in pay["allocations"]]
        self.assertEqual([entry[2] for entry in allocated], [4000, 6000, 6000, 6000])
        self.assertEqual(allocated[-1][:2], ("Registration renewal", date(2027, 4, 27)))
        self.assertEqual(preview["gaps"], [])
        self.assertEqual(forecast_extra_limit(window, [], {}), 6000)

    def test_missed_monthly_target_catches_up_and_renewal_shows_only_remaining_gap(self):
        start = self.seed([2000, 10000, 10000, 5000])
        with session_scope(self.engine) as db:
            preview = paycheck_preview(db, start, 120)
            january = debt_funding_window(db, start, start)
            february = debt_funding_window(db, date(2027, 2, 1), start)
            april = debt_funding_window(db, date(2027, 4, 1), start)
        self.assertEqual([pay["allocations"][0][2] for pay in preview["paychecks"][:3]], [2000, 7334, 7333])
        renewal = sum(amount for pay in preview["paychecks"] for name, _, amount in pay["allocations"]
                      if name == "Registration renewal")
        self.assertEqual(renewal, 7333)
        self.assertEqual(preview["gaps"], [])
        self.assertEqual(forecast_extra_limit(january, [], {}), 0)
        self.assertFalse(february["gaps"])
        self.assertEqual(forecast_extra_limit(february, [], {}), 2666)
        self.assertFalse(april["gaps"])

    def test_renewal_reports_only_the_shortfall_after_previous_months(self):
        start = self.seed([2000, 6000, 6000, 3000])
        with session_scope(self.engine) as db:
            preview = paycheck_preview(db, start, 120)
            april = debt_funding_window(db, date(2027, 4, 1), start)
        self.assertEqual([(row["name"], row["gap"]) for row in preview["gaps"]], [("Registration renewal", 7000)])
        self.assertEqual(forecast_extra_limit(april, [], {}), 0)

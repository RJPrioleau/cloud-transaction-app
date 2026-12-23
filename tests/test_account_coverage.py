from types import SimpleNamespace as Record
import unittest

from bill_funding_lab import account_coverage


class AccountCoverageTests(unittest.TestCase):
    def setUp(self):
        self.balance = Record(amount_cents=20000)
        self.plan = dict(
            accounts={'b': Record(name='SoFi Savings (Bill Pay)'), 'c': Record(name='Checking')},
            balances={'b': self.balance}, reserved={'b': 8000, 'c': 900},
            active=[Record(account_id='b', bill_key='bill:1', amount_cents=5000),
                    Record(account_id='b', bill_key='other', amount_cents=3000),
                    Record(account_id='c', bill_key='bill:1', amount_cents=900)],
            pending=[Record(account_id='b', bill_key='monthly:1', occurrence_id='1', amount_cents=6000)],
            groups={'b': [dict(sent=None, remaining=1000, earlier=False, off_account_reserves=[], conflict=False),
                          dict(sent=True, remaining=6000), dict(sent=True, remaining=9000)]},
            unassigned=[dict(sent=None, remaining=450)], payday=True, cutoff=True)

    def test_partial_sent_overlap_counts_only_the_unreserved_part(self):
        result = account_coverage(self.plan)
        bill, checking = result['rows']
        self.assertEqual((bill['committed'], bill['outstanding'], bill['needed']), (9000, 1000, 1000))
        self.assertEqual((bill['required'], bill['status'], bill['surplus']), (20000, 'Covered', 0))
        self.assertEqual((checking['status'], checking['cushion'], checking['replenish']), ('Unknown', 0, None))
        self.assertEqual(result['unassigned'], 450)

    def test_thresholds_include_the_cushion_in_replenishment(self):
        for balance, status, amount in [(9999, 'Underfunded', 10001), (10000, 'Cushion depleted', 10000),
                                        (19999, 'Cushion depleted', 1), (20001, 'Covered', 0)]:
            self.balance.amount_cents = balance
            row = account_coverage(self.plan)['rows'][0]
            self.assertEqual((row['status'], row['replenish']), (status, amount))

    def test_fully_reserved_sent_and_off_account_are_not_counted_again(self):
        self.plan['pending'][0].amount_cents = 5000
        self.plan['groups']['b'].append(dict(sent=None, remaining=0, earlier=False, name='Renewal',
            off_account_reserves=[Record(account_id='c', amount_cents=900)], conflict=False))
        row = account_coverage(self.plan)['rows'][0]
        self.assertEqual(row['required'], 19000)
        self.assertEqual(row['elsewhere'], [('Renewal', 900, 'Checking')])
        self.plan['cutoff'] = None
        self.assertEqual(account_coverage(self.plan)['rows'][0]['status'], 'Unknown')

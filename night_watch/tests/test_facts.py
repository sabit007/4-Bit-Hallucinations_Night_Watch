import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from facts import compute_facts


class FactTests(unittest.TestCase):
    def test_current_event_inclusion_and_unsupported_window(self):
        previous = {
            "seq": 1,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:00:00+06:00",
            "account_id": "A-1",
            "amount": 100,
        }
        current = {
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:10:00+06:00",
            "account_id": "A-1",
            "amount": 200,
            "customer": {"id": "C-1", "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "geo": "Dhaka",
        }
        facts = compute_facts(
            current,
            [previous],
            {"A-1": 1000},
            set(),
            {
                "f.out_count_10m",
                "f.out_sum_30m_inc",
                "f.out_sum_99m",
                "txn.geo_is_home",
                "txn.amount_pct_of_monthly_avg",
                "account.balance",
            },
        )
        self.assertEqual(facts["f.out_count_10m"], 1)
        self.assertEqual(facts["f.out_sum_30m_inc"], 300)
        self.assertIsNone(facts["f.out_sum_99m"])
        self.assertTrue(facts["txn.geo_is_home"])
        self.assertEqual(facts["txn.amount_pct_of_monthly_avg"], 20)
        self.assertEqual(facts["account.balance"], 1000)

    def test_missing_current_key_is_not_zero(self):
        event = {
            "type": "LOGIN",
            "ts": "2026-12-10T23:10:00+06:00",
            "customer": {"id": "C-1"},
        }
        facts = compute_facts(
            event,
            [],
            {},
            set(),
            {"f.out_count_10m", "f.card_30m", "f.failed_logins_15m"},
        )
        self.assertIsNone(facts["f.out_count_10m"])
        self.assertIsNone(facts["f.card_30m"])
        self.assertIsNone(facts["f.failed_logins_15m"])


if __name__ == "__main__":
    unittest.main()

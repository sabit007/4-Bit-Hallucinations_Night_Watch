import unittest
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service import ApiError, NightWatch


CUSTOMER = {
    "id": "C-1",
    "segment": "GENERAL",
    "age_band": "26-35",
    "account_age_days": 1000,
    "last_active_days": 1,
    "avg_monthly_out": 20000,
    "home_geo": "Dhaka",
}


def start(session_id, rules, capacity=2):
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T23:00:00+06:00",
        "received_at": "2026-12-10T23:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T23:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": capacity,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}],
            "rules": rules,
        },
    }


def rules(text):
    return {
        "version": "test",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-1", "priority": 1, "enabled": True, "text": text}],
    }


def cashout(session_id, seq, amount):
    timestamp = f"2026-12-10T23:00:{seq:02d}+06:00"
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": timestamp,
        "received_at": timestamp,
        "customer": CUSTOMER,
        "account_id": "A-1",
        "amount": amount,
        "agent_id": "AG-1",
        "geo": "Dhaka",
    }


class ServiceTests(unittest.TestCase):
    def test_bad_rules_are_skipped_and_management_events_ack(self):
        app = NightWatch()
        mixed = {
            "version": "mixed",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-GOOD",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the amount is at least 500, hold it as mule activity and keep checking the rest.",
                },
                {
                    "id": "R-BAD",
                    "priority": 2,
                    "enabled": True,
                    "text": (
                        "If the customer is elderly and the amount is at least 1, "
                        "decline it as account takeover and keep checking the rest."
                    ),
                },
            ],
        }
        status, response = app.decide(start("S-BEST-EFFORT", mixed))
        self.assertEqual(status, 200)
        self.assertEqual(response, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
        self.assertEqual([rule.rule_id for rule in app.sessions["S-BEST-EFFORT"].rules], ["R-GOOD"])

        update = {
            "session_id": "S-BEST-EFFORT",
            "seq": 2,
            "type": "RULES_UPDATE",
            "ts": "2026-12-10T23:01:00+06:00",
            "received_at": "2026-12-10T23:01:00+06:00",
            "rules": {"version": "bad-only", "default": {}, "rules": [{"enabled": True, "text": "broken"}]},
        }
        status, response = app.decide(update)
        self.assertEqual(status, 200)
        self.assertEqual(response, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
        self.assertEqual(app.sessions["S-BEST-EFFORT"].rules, [])

    def test_rule_compilation_runs_outside_global_lock_and_is_not_fingerprinted(self):
        app = NightWatch()

        def compile_without_lock(raw):
            self.assertFalse(app.sessions_lock.locked())
            return {"decision": "APPROVE", "reason": "NONE"}, []

        request = start("S-OUTSIDE-LOCK", rules("broken"))
        with patch("service.parse_ruleset_best_effort", side_effect=compile_without_lock):
            status, response = app.decide(request)
            self.assertEqual(status, 200)
            self.assertEqual(response["decision"], "ACK")
            status, duplicate = app.decide(request)
            self.assertEqual(status, 200)
            self.assertEqual(duplicate, response)
        self.assertNotIn("_compiled", app.sessions["S-OUTSIDE-LOCK"].history[0])

    def test_hold_reservation_and_fraud_release_are_idempotent(self):
        app = NightWatch()
        text = "If the amount is at least 500, hold it as mule activity and keep checking the rest."
        self.assertEqual(app.decide(start("S-HOLD", rules(text)))[0], 200)
        status, held = app.decide(cashout("S-HOLD", 2, 500))
        self.assertEqual(status, 200)
        self.assertEqual(held["decision"], "HOLD")
        self.assertEqual(held["balance_after"], 500)
        self.assertNotIn("event.amount", held.get("facts", {}))
        delayed_duplicate = cashout("S-HOLD", 2, 500)
        delayed_duplicate["received_at"] = "2026-12-10T23:00:10+06:00"
        self.assertEqual(app.decide(delayed_duplicate), (200, held))

        verdict = {
            "session_id": "S-HOLD",
            "seq": 3,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T23:01:00+06:00",
            "received_at": "2026-12-10T23:01:00+06:00",
            "ref_seq": 2,
            "verdict": "FRAUD",
        }
        self.assertEqual(app.decide(verdict)[1]["decision"], "ACK")
        self.assertEqual(app.sessions["S-HOLD"].balances["A-1"], 1000)
        self.assertEqual(app.decide(cashout("S-HOLD", 2, 500))[1], held)

    def test_most_severe_matching_rule_wins_and_freezes(self):
        app = NightWatch()
        two_rules = {
            "version": "multi",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-HOLD",
                    "priority": 1,
                    "enabled": True,
                    "text": "If the amount is at least 1, hold it as mule activity and keep checking the rest.",
                },
                {
                    "id": "R-DECLINE",
                    "priority": 2,
                    "enabled": True,
                    "text": "If the amount is at least 1, decline it as account takeover, freeze the account, and don't check any further rules.",
                },
            ],
        }
        app.decide(start("S-FREEZE", two_rules))
        status, response = app.decide(cashout("S-FREEZE", 2, 100))
        self.assertEqual(status, 200)
        self.assertEqual(response["decision"], "DECLINE")
        self.assertEqual(response["reason_codes"], ["ACCOUNT_TAKEOVER"])
        self.assertEqual(response["matched_rules"], ["R-HOLD", "R-DECLINE"])
        self.assertEqual(response["actions"], [{"type": "FREEZE", "account_id": "A-1"}])

    def test_unexpected_processing_exception_is_stored_as_error_response(self):
        app = NightWatch()
        app.decide(start("S-ERROR", rules("not a compilable spoken rule")))
        session = app.sessions["S-ERROR"]
        event = cashout("S-ERROR", 2, 100)
        with patch.object(session, "_apply", side_effect=RuntimeError("internal detail")):
            response = app.decide(event)
            self.assertEqual(response, (500, {"error": "INTERNAL_ERROR"}))
        self.assertEqual(app.decide(event), response)


if __name__ == "__main__":
    unittest.main()

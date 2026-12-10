import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rules import CompileError, compile_rule, condition_facts, evaluate, parse_ruleset_best_effort


class RuleTests(unittest.TestCase):
    def test_event_facts_are_separated_from_requested_builtin_facts(self):
        rule = compile_rule(
            {
                "id": "R-EVENT-FACT",
                "priority": 1,
                "text": "If the amount is at least 500, hold it as mule activity and keep checking the rest.",
            }
        )
        self.assertNotIn("event.amount", rule.facts)
        self.assertIn("event.amount", condition_facts(rule.condition))

    def test_failed_rules_update_reuses_previous_rule_with_new_priority(self):
        previous = compile_rule(
            {
                "id": "R-SAME-ID",
                "priority": 1,
                "text": "If the amount is at least 500, hold it as mule activity and keep checking the rest.",
            }
        )
        raw = {
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-SAME-ID",
                    "priority": 9,
                    "enabled": True,
                    "text": "This wording has no compilable condition or outcome.",
                }
            ],
        }
        _, updated = parse_ruleset_best_effort(raw, [previous])
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0].priority, 9)
        self.assertEqual(updated[0].condition, previous.condition)

    def test_composed_conditions_compile_and_evaluate(self):
        rule = compile_rule(
            {
                "id": "R-COMPOSED",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the SIM was swapped 20 minutes ago or less and the amount is "
                    "5000 or more, decline it as account takeover, freeze the account, "
                    "and don't check any further rules."
                ),
            }
        )
        self.assertEqual(rule.facts, frozenset({"f.mins_since_sim_swap"}))
        self.assertIn("event.amount", condition_facts(rule.condition))
        self.assertTrue(rule.freeze)
        self.assertTrue(rule.stop)
        self.assertTrue(
            evaluate(
                rule.condition,
                {"f.mins_since_sim_swap": 20, "event.amount": 5000},
            )
        )
        self.assertFalse(
            evaluate(
                rule.condition,
                {"f.mins_since_sim_swap": 21, "event.amount": 5000},
            )
        )

    def test_undefined_window_is_a_missing_fact_not_compile_failure(self):
        rule = compile_rule(
            {
                "id": "R-UNDEFINED",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the customer has failed to log in 2 or more times in the "
                    "15 minutes before this event, hold it as account takeover "
                    "and keep checking the rest."
                ),
            }
        )
        self.assertEqual(rule.facts, frozenset())
        self.assertFalse(evaluate(rule.condition, {"UNDEFINED": None}))

    def test_fixed_lookalike_windows_and_quoted_substrings(self):
        fixed = compile_rule(
            {
                "id": "R-FAILED-25",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the customer has failed to log in 2 or more times in the "
                    "25 minutes before this event, hold it as account takeover "
                    "and keep checking the rest."
                ),
            }
        )
        self.assertIn("f.failed_25m", fixed.facts)

        memo = compile_rule(
            {
                "id": "R-MEMO",
                "priority": 1,
                "enabled": True,
                "text": (
                    'If the memo contains any of these, ignoring case: "Cash", '
                    'approve it with no fraud reason and keep checking the rest.'
                ),
            }
        )
        self.assertTrue(evaluate(memo.condition, {"event.memo": "cash transfer"}))

    def test_undefined_named_fact_compiles_as_missing(self):
        rule = compile_rule(
            {
                "id": "R-RISK",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the customer's risk score is at least 70, hold it as mule activity "
                    "and keep checking the rest."
                ),
            }
        )
        self.assertEqual(rule.facts, frozenset())
        self.assertIn("UNDEFINED", condition_facts(rule.condition))
        self.assertFalse(evaluate(rule.condition, {"UNDEFINED": None}))

    def test_undefined_condition_is_not_dropped_from_composed_rule(self):
        rule = compile_rule(
            {
                "id": "R-MIXED",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the customer's risk score is at least 70 and the amount is "
                    "5000 or more, decline it as account takeover and keep checking the rest."
                ),
            }
        )
        self.assertEqual(rule.facts, frozenset())
        self.assertIn("event.amount", condition_facts(rule.condition))
        self.assertIn("UNDEFINED", condition_facts(rule.condition))
        self.assertFalse(
            evaluate(
                rule.condition,
                {"event.amount": 5000},
            )
        )

    def test_unrecognized_clause_with_supported_atom_fails_closed(self):
        with self.assertRaises(CompileError):
            compile_rule(
                {
                    "id": "R-UNSUPPORTED",
                    "priority": 1,
                    "enabled": True,
                    "text": (
                        "If the customer is elderly and the amount is 5000 or more, "
                        "decline it as account takeover and keep checking the rest."
                    ),
                }
            )

    def test_outcome_wording_variants_compile(self):
        rule = compile_rule(
            {
                "id": "R-OUTCOME",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If the amount is 5000 or more, decline the payment as account takeover, "
                    "freeze their account, and do not check any further rules."
                ),
            }
        )
        self.assertEqual(rule.decision, "DECLINE")
        self.assertEqual(rule.reason, "ACCOUNT_TAKEOVER")
        self.assertTrue(rule.freeze)
        self.assertTrue(rule.stop)

    def test_comparisons_use_strict_json_types(self):
        self.assertFalse(
            evaluate(
                {"fact": "x", "op": "eq", "value": 1},
                {"x": True},
            )
        )
        self.assertFalse(
            evaluate(
                {"fact": "x", "op": "neq", "value": 1},
                {"x": None},
            )
        )
        self.assertTrue(
            evaluate(
                {"fact": "x", "op": "not_in", "value": []},
                {"x": "present"},
            )
        )
        self.assertFalse(
            evaluate(
                {"fact": "x", "op": "contains_any", "value": [""]},
                {"x": None},
            )
        )

    def test_empty_groups_and_not_group(self):
        empty_all = compile_rule(
            {
                "id": "R-EMPTY-ALL",
                "priority": 1,
                "enabled": True,
                "text": (
                    "If all of an empty list of conditions are met, which is always true, "
                    "approve it with no fraud reason and keep checking the rest."
                ),
            }
        )
        self.assertTrue(evaluate(empty_all.condition, {}))


if __name__ == "__main__":
    unittest.main()

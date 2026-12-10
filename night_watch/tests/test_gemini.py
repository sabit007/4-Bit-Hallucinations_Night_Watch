import json
import hashlib
import os
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gemini
from rules import compile_rule


class _Response:
    def __init__(self, value):
        self.value = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self.value


class GeminiTests(unittest.TestCase):
    def test_strict_validator_maps_unknown_facts_and_checks_types(self):
        valid = {
            "when": {"fact": "event.not_a_keyword", "op": "gte", "value": 4},
            "decision": "HOLD",
            "reason": "MULE_ACTIVITY",
            "freeze": True,
            "stop": False,
        }
        translated = gemini.validate_translation(valid)
        self.assertEqual(translated["condition"]["fact"], "UNDEFINED")
        self.assertFalse(translated["freeze"])

        valid["when"]["value"] = True
        with self.assertRaises(gemini.TranslationError):
            gemini.validate_translation(valid)

    def test_condition_depth_is_limited(self):
        condition = {"fact": "event.amount", "op": "gte", "value": 1}
        for _ in range(6):
            condition = {"not": condition}
        payload = {
            "when": condition,
            "decision": "HOLD",
            "reason": "MULE_ACTIVITY",
            "freeze": False,
            "stop": False,
        }
        with self.assertRaises(gemini.TranslationError):
            gemini.validate_translation(payload)

    def test_gemini_translates_only_rule_text_and_caches_result(self):
        text = "If the transfer amount is at least 731, hold it as mule activity and keep checking the rest."
        output = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "when": {
                                            "fact": "event.amount",
                                            "op": "gte",
                                            "value": 731,
                                        },
                                        "decision": "HOLD",
                                        "reason": "MULE_ACTIVITY",
                                        "freeze": False,
                                        "stop": False,
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        item = {"id": "GEMINI-ONLY-TEXT", "priority": 1, "text": text}
        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "test-key-not-real", "GEMINI_MODEL": "gemini-2.0-flash"},
            clear=True,
        ):
            with patch("gemini.urlopen", return_value=_Response(output)) as request:
                first = compile_rule(item)
                second = compile_rule(item)

        self.assertEqual(request.call_count, 1)
        body = json.loads(request.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(body["contents"], [{"role": "user", "parts": [{"text": text}]}])
        self.assertEqual(first.condition["fact"], "event.amount")
        self.assertEqual(second.condition, first.condition)
        self.assertNotIn("event.amount", first.facts)

    def test_transient_server_errors_do_not_cache_regex_fallback(self):
        text = "If the transfer amount is at least 733, hold it as mule activity and keep checking the rest."
        output = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "when": {"fact": "event.amount", "op": "gte", "value": 733},
                                        "decision": "HOLD",
                                        "reason": "MULE_ACTIVITY",
                                        "freeze": False,
                                        "stop": False,
                                    }
                                )
                            }
                        ]
                    }
                }
            ]
        }
        error = HTTPError("https://example.invalid", 503, "temporary", {}, None)
        item = {"id": "GEMINI-TRANSIENT", "priority": 1, "text": text}
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        with patch.dict(
            os.environ,
            {"GEMINI_API_KEY": "test-key-not-real", "GEMINI_MODEL": "gemini-2.0-flash"},
            clear=True,
        ):
            with patch("gemini.urlopen", side_effect=[error, error, _Response(output)]) as request:
                first = compile_rule(item)
                self.assertNotIn(digest, gemini._CACHE)
                second = compile_rule(item)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(first.condition, second.condition)


if __name__ == "__main__":
    unittest.main()

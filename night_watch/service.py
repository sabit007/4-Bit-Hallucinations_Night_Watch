import copy
import json
import logging
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from facts import MONEY_IN, MONEY_OUT, compute_facts
from rules import Rule, condition_facts, evaluate, parse_ruleset_best_effort


logger = logging.getLogger(__name__)
SUBMIT_TIMEOUT = 7.5


class ApiError(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


REQUIRED_FIELDS = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": ("customer", "account_id", "amount", "card_id", "merchant", "entry_mode"),
    "DEVICE_CHANGE": ("customer", "old_device_id", "new_device_id"),
    "LOGIN": ("customer", "device_id", "geo", "success"),
    "MFS_CASHOUT": ("customer", "account_id", "amount", "agent_id", "geo"),
    "PASSWORD_RESET": ("customer", "device_id", "method"),
    "REMITTANCE_IN": ("customer", "account_id", "amount", "source_country"),
    "RULES_UPDATE": ("rules",),
    "SALARY_CREDIT": ("customer", "account_id", "amount", "source"),
    "SESSION_END": (),
    "SESSION_START": ("config",),
    "SIM_SWAP": ("customer",),
    "TRANSFER": ("customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"),
}
CUSTOMER_FIELDS = {
    "id": str,
    "segment": str,
    "age_band": str,
    "account_age_days": int,
    "last_active_days": int,
    "avg_monthly_out": int,
    "home_geo": str,
}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
MONEY_TYPES = MONEY_IN | MONEY_OUT
OPTIONAL_FIELDS = {"memo"}


def validate_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise ApiError(400, "MALFORMED_JSON")
    for field in ("session_id", "seq", "type", "ts", "received_at"):
        if field not in event or event[field] is None:
            raise ApiError(400, "MISSING_FIELD")
    if not isinstance(event["session_id"], str) or not event["session_id"]:
        raise ApiError(400, "INVALID_FIELD")
    if type(event["seq"]) is not int or event["seq"] < 1:
        raise ApiError(400, "INVALID_FIELD")
    if not isinstance(event["type"], str):
        raise ApiError(400, "INVALID_FIELD")
    event_type = event["type"]
    if event_type not in REQUIRED_FIELDS:
        raise ApiError(400, "UNKNOWN_TYPE")
    for field in ("ts", "received_at"):
        if not isinstance(event[field], str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00", event[field]
        ):
            raise ApiError(400, "INVALID_FIELD")
        try:
            datetime.fromisoformat(event[field])
        except ValueError as exc:
            raise ApiError(400, "INVALID_FIELD") from exc
    if datetime.fromisoformat(event["received_at"]) < datetime.fromisoformat(event["ts"]):
        raise ApiError(400, "INVALID_FIELD")
    for field in REQUIRED_FIELDS[event_type]:
        if field not in event or event[field] is None:
            raise ApiError(400, "MISSING_FIELD")
    if event_type == "SESSION_START" and event["seq"] != 1:
        raise ApiError(400, "INVALID_FIELD")
    if event_type == "SESSION_END" and event["seq"] < 2:
        raise ApiError(400, "INVALID_FIELD")
    if "memo" in event and event["memo"] is not None and not isinstance(event["memo"], str):
        raise ApiError(400, "INVALID_FIELD")
    if "customer" in REQUIRED_FIELDS[event_type]:
        _validate_customer(event["customer"])
    _validate_type_specific(event_type, event)
    if event_type == "SESSION_START":
        _validate_config(event["config"])
    if event_type == "RULES_UPDATE":
        if not isinstance(event["rules"], dict):
            raise ApiError(400, "INVALID_FIELD")
    return event


def _validate_customer(customer: Any) -> None:
    if not isinstance(customer, dict):
        raise ApiError(400, "INVALID_FIELD")
    for field in CUSTOMER_FIELDS:
        if field not in customer or customer[field] is None:
            raise ApiError(400, "MISSING_FIELD")
        if type(customer[field]) is not CUSTOMER_FIELDS[field]:
            raise ApiError(400, "INVALID_FIELD")
    if customer["segment"] not in SEGMENTS or customer["age_band"] not in AGE_BANDS:
        raise ApiError(400, "INVALID_FIELD")
    if any(customer[field] < 0 for field in ("account_age_days", "last_active_days", "avg_monthly_out")):
        raise ApiError(400, "INVALID_FIELD")


def _validate_type_specific(event_type: str, event: dict[str, Any]) -> None:
    for field in ("account_id", "device_id", "geo", "agent_id", "card_id", "biller_category", "source", "source_country", "method", "old_device_id", "new_device_id"):
        if field in event and not isinstance(event[field], str):
            raise ApiError(400, "INVALID_FIELD")
    if event_type == "LOGIN" and type(event["success"]) is not bool:
        raise ApiError(400, "INVALID_FIELD")
    if event_type == "ANALYST_VERDICT":
        if type(event["ref_seq"]) is not int or event["ref_seq"] < 1:
            raise ApiError(400, "INVALID_FIELD")
        if event["verdict"] not in {"FRAUD", "LEGIT"}:
            raise ApiError(400, "INVALID_FIELD")
    if event_type == "TRANSFER":
        if event["rail"] not in {"NPSB", "BEFTN", "RTGS", "INTERNAL"}:
            raise ApiError(400, "INVALID_FIELD")
        _validate_counterparty(event["counterparty"])
    if event_type == "CARD_TXN":
        if event["entry_mode"] not in {"ONLINE", "POS"}:
            raise ApiError(400, "INVALID_FIELD")
        merchant = event["merchant"]
        if not isinstance(merchant, dict):
            raise ApiError(400, "INVALID_FIELD")
        for field in ("id", "category", "country"):
            if field not in merchant or merchant[field] is None:
                raise ApiError(400, "MISSING_FIELD")
            if not isinstance(merchant[field], str):
                raise ApiError(400, "INVALID_FIELD")
    if event_type == "BENEFICIARY_ADD":
        beneficiary = event["beneficiary"]
        if not isinstance(beneficiary, dict):
            raise ApiError(400, "INVALID_FIELD")
        for field in ("account_id", "bank", "name"):
            if field not in beneficiary or beneficiary[field] is None:
                raise ApiError(400, "MISSING_FIELD")
            if not isinstance(beneficiary[field], str):
                raise ApiError(400, "INVALID_FIELD")
    if event_type in MONEY_TYPES:
        if type(event["amount"]) is not int or event["amount"] <= 0:
            raise ApiError(400, "INVALID_FIELD")


def _validate_counterparty(counterparty: Any) -> None:
    if not isinstance(counterparty, dict):
        raise ApiError(400, "INVALID_FIELD")
    for field in ("account_id", "bank", "name", "first_seen"):
        if field not in counterparty:
            raise ApiError(400, "MISSING_FIELD")
    for field in ("account_id", "bank", "name"):
        if counterparty[field] is None:
            raise ApiError(400, "MISSING_FIELD")
        if not isinstance(counterparty[field], str):
            raise ApiError(400, "INVALID_FIELD")
    seen = counterparty["first_seen"]
    if seen is not None:
        if not isinstance(seen, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", seen):
            raise ApiError(400, "INVALID_FIELD")
        try:
            datetime.strptime(seen, "%Y-%m-%d")
        except ValueError as exc:
            raise ApiError(400, "INVALID_FIELD") from exc


def _validate_config(config: Any) -> None:
    if not isinstance(config, dict):
        raise ApiError(400, "INVALID_FIELD")
    for field in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms", "accounts", "rules"):
        if field not in config or config[field] is None:
            raise ApiError(400, "MISSING_FIELD")
    for field in ("night_start", "night_end"):
        if not isinstance(config[field], str):
            raise ApiError(400, "INVALID_FIELD")
        try:
            datetime.fromisoformat(config[field])
        except ValueError as exc:
            raise ApiError(400, "INVALID_FIELD") from exc
    for field in ("hold_capacity_per_hour", "gap_timeout_ms"):
        if type(config[field]) is not int or config[field] < (1 if field == "gap_timeout_ms" else 0):
            raise ApiError(400, "INVALID_FIELD")
    if not isinstance(config["accounts"], list):
        raise ApiError(400, "INVALID_FIELD")
    for account in config["accounts"]:
        if not isinstance(account, dict):
            raise ApiError(400, "INVALID_FIELD")
        for field in ("account_id", "customer_id", "balance"):
            if field not in account or account[field] is None:
                raise ApiError(400, "MISSING_FIELD")
        if not isinstance(account["account_id"], str) or not isinstance(account["customer_id"], str):
            raise ApiError(400, "INVALID_FIELD")
        if type(account["balance"]) is not int or account["balance"] < 0:
            raise ApiError(400, "INVALID_FIELD")
    if not isinstance(config["rules"], dict):
        raise ApiError(400, "INVALID_FIELD")


def _canonical_payload(event: dict[str, Any]) -> str:
    payload = {
        key: value
        for key, value in event.items()
        if key not in {"_compiled", "received_at"}
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class NightSession:
    def __init__(self, start_event: dict[str, Any]) -> None:
        config = start_event["config"]
        self.session_id = start_event["session_id"]
        self.condition = threading.Condition(threading.RLock())
        self.gap_timeout = config["gap_timeout_ms"] / 1000
        self.hold_capacity = config["hold_capacity_per_hour"]
        self.account_customer: dict[str, str] = {}
        self.balances: dict[str, int] = {}
        for account in config["accounts"]:
            self.account_customer[account["account_id"]] = account["customer_id"]
            self.balances[account["account_id"]] = account["balance"]
        self.history: list[dict[str, Any]] = []
        self.frozen: set[str] = set()
        self.confirmed_fraud: set[str] = set()
        self.holds: dict[int, dict[str, Any]] = {}
        self.hold_usage: dict[str, int] = {}
        self.pending: dict[int, dict[str, Any]] = {}
        self.payloads: dict[int, str] = {}
        self.responses: dict[int, tuple[int, dict[str, Any]]] = {}
        self.last_seq = 0
        self.gap_started: float | None = None
        self.default = {"decision": "APPROVE", "reason": "NONE"}
        self.rules: list[Rule] = []

    def submit(self, event: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        seq = event["seq"]
        payload = _canonical_payload(event)
        deadline = time.monotonic() + SUBMIT_TIMEOUT
        with self.condition:
            if seq in self.payloads:
                if self.payloads[seq] != payload:
                    raise ApiError(409, "PAYLOAD_MISMATCH")
                return copy.deepcopy(self.responses[seq])
            if seq <= self.last_seq:
                raise ApiError(409, "STALE_SEQ")
            if seq in self.pending:
                if self.pending[seq]["_payload"] != payload:
                    raise ApiError(409, "PAYLOAD_MISMATCH")
            else:
                self.pending[seq] = {**copy.deepcopy(event), "_payload": payload}
                if seq > self.last_seq + 1 and self.gap_started is None:
                    self.gap_started = time.monotonic()
                self.condition.notify_all()

            while True:
                if seq in self.responses:
                    return copy.deepcopy(self.responses[seq])
                remaining_total = deadline - time.monotonic()
                if remaining_total <= 0:
                    self.pending.pop(seq, None)
                    if not self.pending:
                        self.gap_started = None
                    self.condition.notify_all()
                    return 504, {"error": "PROCESSING_TIMEOUT"}
                expected = self.last_seq + 1
                if expected in self.pending:
                    next_event = self.pending.pop(expected)
                    self._process(next_event)
                    self.last_seq = expected
                    if not self.pending:
                        self.gap_started = None
                    elif self.last_seq + 1 in self.pending:
                        self.gap_started = None
                    elif self.gap_started is None:
                        self.gap_started = time.monotonic()
                    self.condition.notify_all()
                    continue
                if self.pending:
                    if self.gap_started is None:
                        self.gap_started = time.monotonic()
                    remaining = min(
                        self.gap_timeout - (time.monotonic() - self.gap_started),
                        remaining_total,
                    )
                    if remaining <= 0:
                        first_pending = min(self.pending)
                        self.last_seq = first_pending - 1
                        self.gap_started = None
                        continue
                    self.condition.wait(remaining)
                else:
                    self.condition.wait(remaining_total)

    def _process(self, event: dict[str, Any]) -> None:
        event.pop("_payload", None)
        seq = event["seq"]
        event_type = event["type"]
        self.payloads[seq] = _canonical_payload(event)
        try:
            body = self._apply(event)
            status = 200
        except ApiError as exc:
            status, body = exc.status, {"error": exc.code}
        except Exception as exc:
            logger.error(
                "Internal event-processing failure (session_id=%r, seq=%s, error_type=%s)",
                self.session_id,
                seq,
                type(exc).__name__,
            )
            status, body = 500, {"error": "INTERNAL_ERROR"}
        event.pop("_compiled", None)
        self.responses[seq] = (status, body)
        self.history.append(copy.deepcopy(event))

    def _apply(self, event: dict[str, Any]) -> dict[str, Any]:
        event_type = event["type"]
        if event_type == "SESSION_START":
            self.default, self.rules = event["_compiled"]
            return _ack()
        if event_type == "RULES_UPDATE":
            self.default, self.rules = event["_compiled"]
            return _ack()
        if event_type == "ANALYST_VERDICT":
            self._apply_verdict(event)
            return _ack()
        if event_type not in MONEY_TYPES:
            return _ack()
        if event["account_id"] not in self.balances:
            raise ApiError(400, "UNKNOWN_ACCOUNT")
        if event_type in MONEY_IN:
            self.balances[event["account_id"]] += event["amount"]
            return _money_response("APPROVE", ["NONE"], [], [], self.balances[event["account_id"]], None, "Money received.")
        if event["account_id"] in self.frozen:
            return _money_response("DECLINE", ["ACCOUNT_FROZEN"], [], [], self.balances[event["account_id"]], None, "The account is frozen.")
        if self.balances[event["account_id"]] < event["amount"]:
            return _money_response(
                "DECLINE",
                ["INSUFFICIENT_FUNDS"],
                [],
                [],
                self.balances[event["account_id"]],
                None,
                "Available balance is insufficient.",
            )
        requested_facts: set[str] = set()
        for rule in self.rules:
            requested_facts.update(rule.facts)
            requested_facts.update(condition_facts(rule.condition))
        evaluated_facts = compute_facts(
            event,
            self.history,
            self.balances,
            self.confirmed_fraud,
            requested_facts,
        )
        response_facts = {
            name: value for name, value in evaluated_facts.items() if not name.startswith("event.")
        }
        matched: list[str] = []
        matching_rules: list[Rule] = []
        for rule in self.rules:
            if evaluate(rule.condition, evaluated_facts):
                matched.append(rule.rule_id)
                matching_rules.append(rule)
                if rule.stop:
                    break
        if matching_rules:
            severity = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
            decision = max(matching_rules, key=lambda rule: severity[rule.decision]).decision
            winners = [rule for rule in matching_rules if rule.decision == decision]
            selected_reasons = []
            for rule in winners:
                if (
                    rule.reason != "NONE"
                    and rule.reason not in selected_reasons
                ):
                    selected_reasons.append(rule.reason)
            reason_codes = selected_reasons or ["NONE"]
            freeze = decision == "DECLINE" and any(rule.freeze for rule in winners)
        else:
            decision = self.default["decision"]
            reason_codes = [self.default["reason"]]
            freeze = False
        hour = datetime.fromisoformat(event["ts"]).strftime("%Y-%m-%dT%H")
        if decision == "HOLD":
            used = self.hold_usage.get(hour, 0)
            capacity = self._capacity()
            if used >= capacity:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_usage[hour] = used + 1
        actions = []
        if decision == "DECLINE" and freeze:
            self.frozen.add(event["account_id"])
            actions = [{"type": "FREEZE", "account_id": event["account_id"]}]
        if decision in ("APPROVE", "HOLD"):
            self.balances[event["account_id"]] -= event["amount"]
            if decision == "HOLD":
                self.holds[event["seq"]] = {
                    "account_id": event["account_id"],
                    "amount": event["amount"],
                    "transfer": copy.deepcopy(event) if event_type == "TRANSFER" else None,
                    "open": True,
                }
            elif event_type == "TRANSFER" and event.get("rail") == "INTERNAL":
                recipient = event["counterparty"]["account_id"]
                if recipient not in self.balances:
                    raise ApiError(400, "UNKNOWN_ACCOUNT")
                self.balances[recipient] += event["amount"]
        explanation = _explanation(decision, matched, response_facts)
        return _money_response(
            decision,
            reason_codes or ["NONE"],
            matched,
            actions,
            self.balances[event["account_id"]],
            response_facts,
            explanation,
        )

    def _capacity(self) -> int:
        return self.hold_capacity

    def _apply_verdict(self, event: dict[str, Any]) -> None:
        target = next((row for row in self.history if row["seq"] == event["ref_seq"]), None)
        hold = self.holds.get(event["ref_seq"])
        if hold and hold["open"]:
            if event["verdict"] == "FRAUD":
                self.balances[hold["account_id"]] += hold["amount"]
            elif hold["transfer"] and hold["transfer"].get("rail") == "INTERNAL":
                recipient = hold["transfer"]["counterparty"]["account_id"]
                if recipient in self.balances:
                    self.balances[recipient] += hold["amount"]
            hold["open"] = False
        if event["verdict"] == "FRAUD" and target and target["type"] == "TRANSFER":
            payee = target["counterparty"]["account_id"]
            self.confirmed_fraud.add(payee)


def _ack() -> dict[str, Any]:
    return {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


def _money_response(
    decision: str,
    reasons: list[str],
    matched: list[str],
    actions: list[dict[str, str]],
    balance: int,
    facts: dict[str, Any] | None,
    explanation: str,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "decision": decision,
        "reason_codes": reasons,
        "matched_rules": matched,
        "actions": actions,
        "balance_after": balance,
        "explanation": explanation,
    }
    if facts is not None:
        body["facts"] = facts
    return body


def _explanation(decision: str, matched: list[str], facts: dict[str, Any]) -> str:
    if not matched:
        return f"{decision} by the live ruleset default."
    used = ", ".join(f"{key}={value!r}" for key, value in sorted(facts.items()))
    return f"{decision} by {', '.join(matched)}; evaluated facts: {used}."


class NightWatch:
    def __init__(self) -> None:
        self.sessions: dict[str, NightSession] = {}
        self.sessions_lock = threading.Lock()

    def decide(self, raw_event: Any) -> tuple[int, dict[str, Any]]:
        event = dict(validate_event(raw_event))
        event.pop("_compiled", None)
        session_id = event["session_id"]
        event_type = event["type"]
        if event_type == "SESSION_START":
            event["_compiled"] = parse_ruleset_best_effort(event["config"]["rules"])
            with self.sessions_lock:
                session = self.sessions.get(session_id)
                if session is None:
                    session = NightSession(event)
                    self.sessions[session_id] = session
        else:
            with self.sessions_lock:
                session = self.sessions.get(session_id)
            if session is None:
                raise ApiError(400, "UNKNOWN_SESSION")
        self._validate_account_refs(session, event)
        if event_type == "RULES_UPDATE":
            with session.condition:
                previous_rules = tuple(session.rules)
            event["_compiled"] = parse_ruleset_best_effort(
                event["rules"],
                previous_rules,
            )
        return session.submit(event)

    @staticmethod
    def _validate_account_refs(session: NightSession, event: dict[str, Any]) -> None:
        if event["type"] in MONEY_TYPES:
            account_id = event.get("account_id")
            if account_id not in session.balances:
                raise ApiError(400, "UNKNOWN_ACCOUNT")
            customer_id = event.get("customer", {}).get("id")
            if customer_id != session.account_customer.get(account_id):
                raise ApiError(400, "INVALID_FIELD")
        if event["type"] == "TRANSFER" and event["rail"] == "INTERNAL":
            if event["counterparty"]["account_id"] not in session.balances:
                raise ApiError(400, "UNKNOWN_ACCOUNT")


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "NightWatch/1.0"

    def do_GET(self) -> None:
        if self.path != "/health":
            self._send(404, {"error": "NOT_FOUND"})
            return
        self._send(200, {"status": "ok"})

    def do_POST(self) -> None:
        if self.path != "/decide":
            self._send(404, {"error": "NOT_FOUND"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                raise ApiError(400, "MALFORMED_JSON")
            raw = self.rfile.read(length)
            try:
                event = json.loads(raw, parse_constant=_reject_constant)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                raise ApiError(400, "MALFORMED_JSON") from exc
            status, body = self.server.app.decide(event)
        except ApiError as exc:
            status, body = exc.status, {"error": exc.code}
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            logger.error("Unhandled HTTP request failure (%s)", type(exc).__name__)
            status, body = 500, {"error": "INTERNAL_ERROR"}
        try:
            self._send(status, body)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            logger.error("Unhandled HTTP response failure (%s)", type(exc).__name__)

    def _send(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args: Any) -> None:
        return


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def serve(host: str = "0.0.0.0", port: int = 8000) -> None:
    class ApplicationServer(ThreadingHTTPServer):
        daemon_threads = True

        def __init__(self) -> None:
            super().__init__((host, port), RequestHandler)
            self.app = NightWatch()

    ApplicationServer().serve_forever()


if __name__ == "__main__":
    import os

    serve(port=int(os.environ.get("PORT", "8000")))

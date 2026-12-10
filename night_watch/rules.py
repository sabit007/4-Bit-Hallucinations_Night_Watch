import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
import logging
import time
from typing import Any

from gemini import compile_translation
from keywords import KEYWORDS


class CompileError(ValueError):
    pass


logger = logging.getLogger(__name__)
_RULE_COMPILER = ThreadPoolExecutor(max_workers=48, thread_name_prefix="rule-compiler")
RULESET_COMPILE_TIMEOUT = 5.0


@dataclass(frozen=True)
class Rule:
    rule_id: str
    priority: int
    decision: str
    reason: str
    freeze: bool
    stop: bool
    condition: dict[str, Any]
    facts: frozenset[str]


def parse_ruleset(raw: dict[str, Any]) -> tuple[dict[str, str], list[Rule]]:
    default = raw["default"]
    parsed = []
    for item in raw["rules"]:
        if not item["enabled"]:
            continue
        parsed.append(compile_rule(item))
    parsed.sort(key=lambda rule: (rule.priority, rule.rule_id))
    return {"decision": default["decision"], "reason": default["reason"]}, parsed


def parse_ruleset_best_effort(
    raw: Any,
    previous_rules: list[Rule] | tuple[Rule, ...] = (),
) -> tuple[dict[str, str], list[Rule]]:
    default = {"decision": "APPROVE", "reason": "NONE"}
    if not isinstance(raw, dict):
        return default, []
    candidate = raw.get("default")
    if (
        isinstance(candidate, dict)
        and candidate.get("decision") in {"APPROVE", "HOLD", "DECLINE"}
        and candidate.get("reason")
        in {
            "ACCOUNT_TAKEOVER",
            "MULE_ACTIVITY",
            "SOCIAL_ENGINEERING_SCAM",
            "CARD_TESTING",
            "DORMANT_REACTIVATION",
            "NONE",
        }
    ):
        default = {"decision": candidate["decision"], "reason": candidate["reason"]}

    enabled_items = []
    items = raw.get("rules")
    if not isinstance(items, list):
        return default, []
    for item in items:
        if not isinstance(item, dict) or not item.get("enabled"):
            continue
        enabled_items.append(item)

    deadline = time.monotonic() + RULESET_COMPILE_TIMEOUT
    futures = {
        _RULE_COMPILER.submit(_compile_rule, item, deadline): item
        for item in enabled_items
    }
    done, pending = wait(futures, timeout=RULESET_COMPILE_TIMEOUT)
    parsed = []
    previous_by_id = {rule.rule_id: rule for rule in previous_rules}
    for future in done:
        item = futures[future]
        try:
            parsed.append(future.result())
        except Exception as exc:
            _reuse_or_skip(item, previous_by_id, parsed, exc)
    for future in pending:
        item = futures[future]
        future.cancel()
        try:
            parsed.append(_build_rule(item, _regex_translation(item)))
        except Exception as exc:
            _reuse_or_skip(item, previous_by_id, parsed, exc)
    parsed.sort(key=lambda rule: (rule.priority, rule.rule_id))
    return default, parsed


def compile_rule(item: dict[str, Any]) -> Rule:
    return _compile_rule(item, time.monotonic() + RULESET_COMPILE_TIMEOUT)


def _compile_rule(item: dict[str, Any], deadline: float) -> Rule:
    text = item["text"]
    compiled = compile_translation(text, lambda: _regex_translation(item), deadline)
    return _build_rule(item, compiled)


def _regex_translation(item: dict[str, Any]) -> dict[str, Any]:
    parsed = _compile_rule_regex(item)
    return {
        "condition": parsed.condition,
        "decision": parsed.decision,
        "reason": parsed.reason,
        "freeze": parsed.freeze,
        "stop": parsed.stop,
    }


def _build_rule(item: dict[str, Any], compiled: dict[str, Any]) -> Rule:
    text = item["text"]
    deterministic_decision = _outcome(text, ("APPROVE", "HOLD", "DECLINE"))
    deterministic_reason = _outcome(
        text,
        (
            "ACCOUNT_TAKEOVER",
            "MULE_ACTIVITY",
            "SOCIAL_ENGINEERING_SCAM",
            "CARD_TESTING",
            "DORMANT_REACTIVATION",
            "NONE",
        ),
    )
    compiled["decision"] = deterministic_decision or compiled["decision"]
    compiled["reason"] = deterministic_reason or compiled["reason"]
    deterministic_freeze = _deterministic_flag(
        text,
        r"\bfreeze (?:the|this|their|the customer's) account\b",
        r"\b(?:don['’]t|do not) freeze (?:the|this|their|the customer's) account\b",
    )
    deterministic_stop = _deterministic_flag(
        text,
        r"\b(?:don['’]t|do not) check any (?:further|more) rules\b",
        r"\bkeep checking the rest\b",
    )
    if deterministic_freeze is not None:
        compiled["freeze"] = deterministic_freeze
    if deterministic_stop is not None:
        compiled["stop"] = deterministic_stop
    condition = _normalize_condition_facts(compiled["condition"])
    return Rule(
        rule_id=item["id"],
        priority=item["priority"],
        decision=compiled["decision"],
        reason=compiled["reason"],
        freeze=bool(compiled["freeze"] and compiled["decision"] == "DECLINE"),
        stop=compiled["stop"],
        condition=condition,
        facts=frozenset(
            fact
            for fact in condition_facts(condition)
            if fact != "UNDEFINED" and not fact.startswith("event.")
        ),
    )


def _compile_rule_regex(item: dict[str, Any]) -> Rule:
    text = item["text"]
    decision = _outcome(text, ("APPROVE", "HOLD", "DECLINE"))
    reason = _outcome(
        text,
        (
            "ACCOUNT_TAKEOVER",
            "MULE_ACTIVITY",
            "SOCIAL_ENGINEERING_SCAM",
            "CARD_TESTING",
            "DORMANT_REACTIVATION",
            "NONE",
        ),
    )
    if decision is None or reason is None:
        raise CompileError("Rule outcome is incomplete")

    condition_text = text
    condition_text = re.sub(
        r"\b(?:approve|hold|decline)(?:s|d|ing)?\s+"
        r"(?:it|the (?:payment|transfer|transaction))(?:\s+for the analysts?)?\b",
        "",
        condition_text,
        flags=re.IGNORECASE,
    )
    condition_text = re.sub(
        r"\b(?:as an account takeover|as account takeover|as mule activity|as a social engineering scam|as social engineering scam|as card testing|as a dormant reactivation|as dormant reactivation|with no fraud reason)\b",
        "",
        condition_text,
        flags=re.IGNORECASE,
    )
    condition_text = re.sub(
        r"\b(?:and\s+)?freeze (?:the|this|their|the customer's) account\b|"
        r"\b(?:and\s+)?(?:don['’]t|do not) check any (?:further|more) rules\b|"
        r"\b(?:and\s+)?keep checking the rest\b",
        "",
        condition_text,
        flags=re.IGNORECASE,
    )
    condition_text = re.sub(r"\b(?:if|when|then|and then)\b", " ", condition_text, flags=re.IGNORECASE)
    condition_text = re.sub(
        r"\bthree things come together\b|\bonce that matches\b",
        " ",
        condition_text,
        flags=re.IGNORECASE,
    )
    condition_text = re.sub(r"\s+", " ", condition_text).strip(" ,.;:")
    if re.search(r"\bone of an empty list of values, which is never true\b", condition_text, re.IGNORECASE):
        condition = {"any": []}
        mentioned = frozenset()
    elif re.search(
        r"\ball of an empty list of conditions (?:are|is) met, which is always true\b",
        condition_text,
        re.IGNORECASE,
    ):
        condition = {"all": []}
        mentioned = frozenset()
    else:
        atoms = _find_atoms(condition_text)
        if not atoms:
            raise CompileError("No supported condition found")
        condition = _join_atoms(condition_text, atoms)
        if re.search(r"\bit is not the case that\b", condition_text, re.IGNORECASE):
            condition = {"not": condition}
        mentioned = frozenset(fact for fact, _, _, _ in atoms)
    stop = bool(
        re.search(
            r"\b(?:don['’]t|do not) check any (?:further|more) rules\b",
            text,
            re.IGNORECASE,
        )
    )
    freeze = bool(
        re.search(
            r"\bfreeze (?:the|this|their|the customer's) account\b",
            text,
            re.IGNORECASE,
        )
    )
    return Rule(
        rule_id=item["id"],
        priority=item["priority"],
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        condition=condition,
        facts=mentioned,
    )


def _deterministic_flag(text: str, positive: str, negative: str) -> bool | None:
    has_positive = re.search(positive, text, re.IGNORECASE) is not None
    has_negative = re.search(negative, text, re.IGNORECASE) is not None
    if has_positive == has_negative:
        return None if has_positive else False
    return has_positive


def _reuse_or_skip(
    item: dict[str, Any],
    previous_by_id: dict[str, Rule],
    parsed: list[Rule],
    exc: Exception,
) -> None:
    old_rule = previous_by_id.get(item.get("id"))
    if old_rule is not None:
        try:
            parsed.append(replace(old_rule, priority=item["priority"]))
            return
        except (KeyError, TypeError, ValueError):
            pass
    logger.warning(
        "Skipping rule id=%r after compilation failed (%s)",
        item.get("id"),
        type(exc).__name__,
    )


def condition_facts(condition: dict[str, Any]) -> frozenset[str]:
    if "fact" in condition:
        return frozenset({condition["fact"]})
    children = condition.get("all", condition.get("any"))
    if children is not None:
        return frozenset().union(*(condition_facts(child) for child in children))
    if "not" in condition:
        return condition_facts(condition["not"])
    return frozenset()


def _normalize_condition_facts(condition: dict[str, Any]) -> dict[str, Any]:
    if "fact" in condition:
        fact = condition["fact"]
        return {
            **condition,
            "fact": fact if fact in KEYWORDS else "UNDEFINED",
        }
    if "all" in condition:
        return {"all": [_normalize_condition_facts(child) for child in condition["all"]]}
    if "any" in condition:
        return {"any": [_normalize_condition_facts(child) for child in condition["any"]]}
    if "not" in condition:
        return {"not": _normalize_condition_facts(condition["not"])}
    return condition


def _outcome(text: str, values: tuple[str, ...]) -> str | None:
    aliases = {
        "ACCOUNT_TAKEOVER": r"as an account takeover|as account takeover",
        "MULE_ACTIVITY": r"as mule activity",
        "SOCIAL_ENGINEERING_SCAM": r"as a social engineering scam|as social engineering scam",
        "CARD_TESTING": r"as card testing",
        "DORMANT_REACTIVATION": r"as a dormant reactivation|as dormant reactivation",
        "NONE": r"with no fraud reason",
        "APPROVE": r"\bapprove(?:s|d|ing)?\s+(?:it|the (?:payment|transfer|transaction))\b",
        "HOLD": r"\bhold(?:s|ing)?\s+(?:it|the (?:payment|transfer|transaction))\b",
        "DECLINE": r"\bdecline(?:s|d|ing)?\s+(?:it|the (?:payment|transfer|transaction))\b",
    }
    found = [value for value in values if re.search(aliases[value], text, re.IGNORECASE)]
    return found[0] if len(found) == 1 else None


def _find_atoms(text: str) -> list[tuple[str, str, Any, tuple[int, int]]]:
    lower = text.lower().replace("’", "'")
    patterns: list[tuple[re.Pattern[str], str, str]] = []

    def add(pattern: str, fact: str, kind: str) -> None:
        patterns.append((re.compile(pattern, re.IGNORECASE), fact, kind))

    # Explicit feature phrases used by the desk.
    add(
        r"(?:the )?(?:(?:customer's|their) )?(?:latest )?sim "
        r"(?:card )?(?:was )?swapped\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_sim_swap",
        "lte",
    )
    add(
        r"(?:the )?sim (?:was )?swapped\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_sim_swap",
        "lte",
    )
    add(
        r"(?:the )?(?:customer's )?(?:latest|last) sim swap was\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_sim_swap",
        "lte",
    )
    add(
        r"(?:the )?(?:customer's )?(?:device was changed|device change happened)\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_device_change",
        "lte",
    )
    add(
        r"(?:the )?(?:customer's )?(?:last failed login|failed login)\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_fail",
        "lte",
    )
    add(
        r"(?:the )?(?:customer's )?(?:last successful login|successful login)\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_login",
        "lte",
    )
    add(
        r"(?:the )?(?:customer's )?(?:last password reset|password reset)\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_reset",
        "lte",
    )
    add(
        r"(?:the )?(?:account's )?(?:last outgoing payment|outgoing payment)\s+(\d+)\s+minutes? ago or less",
        "f.mins_since_out",
        "lte",
    )
    add(
        r"(?:the )?customer has failed to log in\s+(\d+)\s+or more times? in the\s+(\d+)\s+minutes? before",
        "f.failed_logins_{window}m",
        "count_gte",
    )
    add(
        r"(?:the |this )?account (?:has )?(?:already )?(?:sent|made)\s+"
        r"(?:(?P<number1>\d+)\s+or more|at least\s+(?P<number2>\d+))\s+outgoing payments?\s+"
        r"\((?:a )?transfers?,?\s*mfs cash-outs?,?\s*card payments? or bill payments?\)\s+"
        r"in the\s+(?P<window>\d+)\s+minutes? before",
        "f.out_count_{window}m",
        "count_gte_words",
    )

    # Build candidates separately to preserve spans and avoid overlapping aliases.
    found: list[tuple[str, str, Any, tuple[int, int]]] = []
    for pattern, fact_template, kind in patterns:
        for match in re.finditer(pattern, lower):
            if kind == "count_gte_words":
                first = int(match.group("number1") or match.group("number2"))
                window = int(match.group("window"))
                fact = _windowed_feature(fact_template, window)
                op, value = "gte", first
            elif kind == "count_gte":
                first = int(match.group(1))
                window = int(match.group(2))
                fact = _windowed_feature(fact_template, window)
                op, value = "gte", first
            else:
                first = int(match.group(1))
                fact, op, value = fact_template, kind, first
            found.append((fact, op, value, match.span()))

    for match in re.finditer(
        r"\b(?:it's|it is)\s+a transfer to a payee (?:they have|this customer has) never paid before\b",
        lower,
    ):
        found.append(("counterparty.is_new", "eq", True, match.span()))

    for match in re.finditer(
        r"\b(?:the )?amount\s+(?:is\s+)?(?P<number>\d+)(?:\s+taka)?\s+or\s+(?P<bound>more|less)\b",
        lower,
    ):
        found.append(
            (
                "event.amount",
                "gte" if match.group("bound") == "more" else "lte",
                int(match.group("number")),
                match.span(),
            )
        )

    generic = _generic_atoms(text)
    found.extend(generic)
    found_spans = [atom[3] for atom in found]
    for unknown in _unknown_atoms(text):
        if not any(
            unknown[3][0] < end and start < unknown[3][1]
            for start, end in found_spans
        ):
            found.append(unknown)
    found.sort(key=lambda atom: (atom[3][0], -(atom[3][1] - atom[3][0])))
    result: list[tuple[str, str, Any, tuple[int, int]]] = []
    for atom in found:
        if any(atom[3][0] < prior[3][1] and prior[3][0] < atom[3][1] for prior in result):
            continue
        result.append(atom)
    if not result:
        return []
    _ensure_condition_coverage(text, result)
    return result


def _unknown_atoms(text: str) -> list[tuple[str, str, Any, tuple[int, int]]]:
    pattern = re.compile(
        r"(?P<label>(?:the |this )?[\w'-]+(?: [\w'-]+){0,5})\s+"
        r"(?P<op>is missing or null|is not equal to|is something other than|is equal to|"
        r"is at least|is no more than|is more than|is less than|at least|no more than|"
        r"more than|less than|is one of|is none of|contains any of these(?:, ignoring case)?)\s*:?\s*"
        r"(?P<value>\"(?:[^\"\\]|\\.)*\"(?:\s*,\s*\"(?:[^\"\\]|\\.)*\")*|"
        r"-?\d+|true|false|null)?",
        re.IGNORECASE,
    )
    op_map = {
        "is missing or null": "is_missing",
        "is not equal to": "neq",
        "is something other than": "neq",
        "is equal to": "eq",
        "is at least": "gte",
        "at least": "gte",
        "is no more than": "lte",
        "no more than": "lte",
        "is more than": "gt",
        "more than": "gt",
        "is less than": "lt",
        "less than": "lt",
        "is one of": "in",
        "is none of": "not_in",
        "contains any of these": "contains_any",
        "contains any of these, ignoring case": "contains_any",
    }
    atoms = []
    for match in pattern.finditer(text):
        label = re.sub(r"\s+", "_", match.group("label").strip().lower())
        fact = f"__undefined__.{label}"
        op_text = match.group("op").lower()
        op = op_map[op_text]
        value = None if op == "is_missing" else _parse_value(match.group("value"), op)
        atoms.append((fact, op, value, match.span()))
    return atoms


def _ensure_condition_coverage(
    text: str,
    atoms: list[tuple[str, str, Any, tuple[int, int]]],
) -> None:
    remaining = list(text)
    for _, _, _, (start, end) in atoms:
        remaining[start:end] = " " * (end - start)
    residual = "".join(remaining)
    residual = re.sub(
        r"\b(?:if|when|then|and|or|either|both|all|not|it|is|the|that|case|of|an|a|"
        r"this|event|before|provided|on|top|those|one|"
        r"approve|approves|approved|approving|hold|holds|holding|"
        r"decline|declines|declined|declining|payment|transfer|transaction)\b",
        " ",
        residual,
        flags=re.IGNORECASE,
    )
    residual = re.sub(r"[\s,.;:]+", "", residual)
    if residual:
        raise CompileError("Unsupported condition wording")


def _windowed_feature(template: str, window: int) -> str:
    if template == "f.failed_logins_{window}m" and window == 25:
        return "f.failed_25m"
    if template == "f.out_count_{window}m" and window == 60:
        return "f.out_cnt_60m"
    return template.format(window=window)


def _generic_atoms(text: str) -> list[tuple[str, str, Any, tuple[int, int]]]:
    aliases = {
        r"(?:the )?(?:transaction )?amount": "event.amount",
        r"(?:the )?account id": "event.account_id",
        r"(?:the )?customer id": "event.customer.id",
        r"(?:the )?(?:customer's )?segment": "event.customer.segment",
        r"(?:the )?(?:customer's )?age band": "event.customer.age_band",
        r"(?:the )?account age(?: in days)?": "event.customer.account_age_days",
        r"(?:the )?customer's last active days": "event.customer.last_active_days",
        r"(?:the )?customer's average monthly outgoing amount": "event.customer.avg_monthly_out",
        r"(?:the )?customer's home (?:city|district)": "event.customer.home_geo",
        r"(?:the )?event type": "event.type",
        r"(?:the )?geo(?:graphical location)?": "event.geo",
        r"(?:the )?device id": "event.device_id",
        r"(?:the )?transfer rail": "event.rail",
        r"(?:the )?memo": "event.memo",
        r"(?:the )?payee's account id": "event.counterparty.account_id",
        r"(?:the )?payee's bank": "event.counterparty.bank",
        r"(?:the )?payee's name": "event.counterparty.name",
        r"(?:the )?agent id": "event.agent_id",
        r"(?:the )?card id": "event.card_id",
        r"(?:the )?merchant id": "event.merchant.id",
        r"(?:the )?merchant category": "event.merchant.category",
        r"(?:the )?merchant country": "event.merchant.country",
        r"(?:the )?entry mode": "event.entry_mode",
        r"(?:the )?biller category": "event.biller_category",
        r"(?:the )?salary source": "event.source",
        r"(?:the )?remittance source country": "event.source_country",
        r"(?:the )?login (?:was )?successful": "event.success",
        r"(?:the )?old device id": "event.old_device_id",
        r"(?:the )?new device id": "event.new_device_id",
        r"(?:the )?password reset method": "event.method",
        r"(?:the )?beneficiary's account id": "event.beneficiary.account_id",
        r"(?:the )?beneficiary's bank": "event.beneficiary.bank",
        r"(?:the )?beneficiary's name": "event.beneficiary.name",
        r"(?:the )?referenced sequence number": "event.ref_seq",
        r"(?:the )?analyst verdict": "event.verdict",
        r"(?:whether )?the payee is new": "counterparty.is_new",
        r"(?:the )?payee is confirmed fraud": "counterparty.confirmed_fraud",
        r"(?:the )?available balance": "account.balance",
        r"(?:the )?hour of the transaction": "txn.hour",
        r"(?:the )?transaction (?:was )?made from the customer's home (?:city|district)": "txn.geo_is_home",
        r"(?:the )?amount as a percentage of the customer's average monthly outgoing amount": "txn.amount_pct_of_monthly_avg",
    }
    fact_pattern = "|".join(f"(?P<f{i}>{phrase})" for i, phrase in enumerate(aliases))
    fact_groups = {f"f{i}": fact for i, fact in enumerate(aliases.values())}
    comparison = re.compile(
        rf"(?P<phrase>{fact_pattern})\s+"
        r"(?P<op>is not equal to|is something other than|is equal to|is one of|is none of|"
        r"is at least|is no more than|is more than|is less than|equals|"
        r"at least|no more than|more than|less than|is true|is false|is missing or null|"
        r"contains any of these(?:, ignoring case)?|is one of these|is none of these)\s*:?\s*"
        r"(?P<value>(?:(?:the number\s+-?\d+|the string\s+)?\"(?:[^\"\\]|\\.)*\""
        r"(?:\s*,\s*\"(?:[^\"\\]|\\.)*\")*|[A-Z][A-Z0-9_+-]*"
        r"(?:\s*,\s*[A-Z][A-Z0-9_+-]*)*|-?\d+|true|false|null)(?:\s+taka)?)?",
        re.IGNORECASE,
    )
    atoms = []
    for match in comparison.finditer(text):
        phrase_match = next((name for name in fact_groups if match.group(name) is not None), None)
        if phrase_match is None:
            continue
        fact = fact_groups[phrase_match]
        op_text = match.group("op").lower()
        value_text = match.group("value")
        op_map = {
            "is not equal to": "neq",
            "is something other than": "neq",
            "is equal to": "eq",
            "equals": "eq",
            "is one of": "in",
            "is one of these": "in",
            "is none of": "not_in",
            "is none of these": "not_in",
            "is at least": "gte",
            "at least": "gte",
            "is no more than": "lte",
            "no more than": "lte",
            "is more than": "gt",
            "more than": "gt",
            "is less than": "lt",
            "less than": "lt",
            "is true": "eq",
            "is false": "eq",
            "is missing or null": "is_missing",
            "contains any of these": "contains_any",
            "contains any of these, ignoring case": "contains_any",
        }
        op = op_map[op_text]
        if op == "is_missing":
            value = None
        elif op_text in ("is true", "is false"):
            value = op_text == "is true"
        else:
            value = _parse_value(value_text, op)
        atoms.append((fact, op, value, match.span()))
    return atoms


def _parse_value(raw: str | None, op: str) -> Any:
    if raw is None:
        raise CompileError("Condition value is missing")
    raw = raw.strip()
    if op in ("in", "not_in", "contains_any"):
        raw = re.sub(r"^these\s*:\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"^an? empty list of values$", "", raw, flags=re.IGNORECASE)
        if raw.startswith('"'):
            return [unicodedata.normalize("NFC", item[1:-1]) for item in re.findall(r'"(?:[^"\\]|\\.)*"', raw)]
        return [_scalar(item.strip()) for item in raw.split(",")]
    return _scalar(raw)


def _scalar(raw: str) -> Any:
    raw = re.sub(r"\s+taka$", "", raw.strip(), flags=re.IGNORECASE)
    if raw.lower().startswith("the number "):
        raw = raw[11:].strip()
    if raw.lower().startswith("the string "):
        raw = raw[11:].strip()
    if raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1]
    if raw.lower() == "true":
        return True
    if raw.lower() == "false":
        return False
    if raw.lower() == "null":
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    return raw


def _join_atoms(text: str, atoms: list[tuple[str, str, Any, tuple[int, int]]]) -> dict[str, Any]:
    nodes = [_leaf(fact, op, value) for fact, op, value, _ in atoms]
    if len(nodes) == 1:
        return nodes[0]
    between = []
    for left, right in zip(atoms, atoms[1:]):
        between.append(text[left[3][1]:right[3][0]].lower())
    either_gaps = [
        index for index, gap in enumerate(between) if re.search(r"\beither\b", gap)
    ]
    if either_gaps:
        if len(either_gaps) > 1:
            raise CompileError("Multiple either/or groups are unsupported")
        start = either_gaps[0] + 1
        end = start + 1
        while end < len(nodes) and re.search(r"\bor\b", between[end - 1]):
            end += 1
        if end - start < 2:
            raise CompileError("Incomplete either/or group")
        group = {"any": nodes[start:end]}
        combined = nodes[:start] + [group] + nodes[end:]
        return combined[0] if len(combined) == 1 else {"all": combined}
    # Explicit "either ... or ..." groups the adjacent alternatives; all other
    # conjunctions are grouped with AND, matching the desk's spoken conventions.
    operators = []
    for gap in between:
        if re.search(r"\beither\b", gap) or re.search(r"\bor\b", gap):
            operators.append("any")
        else:
            operators.append("all")
    groups: list[dict[str, Any]] = []
    index = 0
    while index < len(nodes):
        group_op = operators[index] if index < len(operators) else "all"
        end = index + 1
        while end < len(nodes) and operators[end - 1] == group_op:
            end += 1
        group = nodes[index:end]
        groups.append(group[0] if len(group) == 1 else {group_op: group})
        index = end
    return groups[0] if len(groups) == 1 else {"all": groups}


def _leaf(fact: str, op: str, value: Any) -> dict[str, Any]:
    return {"fact": fact, "op": op, "value": value}


def evaluate(condition: dict[str, Any], facts: dict[str, Any]) -> bool:
    if "all" in condition:
        return all(evaluate(child, facts) for child in condition["all"])
    if "any" in condition:
        return any(evaluate(child, facts) for child in condition["any"])
    if "not" in condition:
        return not evaluate(condition["not"], facts)
    fact = facts.get(condition["fact"])
    op = condition["op"]
    value = condition.get("value")
    if op == "is_missing":
        return fact is None
    if fact is None:
        return False
    if op in ("eq", "neq"):
        same_type = type(fact) is type(value)
        equal = same_type and fact == value
        return equal if op == "eq" else same_type and not equal
    if op in ("gt", "gte", "lt", "lte"):
        if type(fact) is not int or type(value) is not int:
            return False
        return {
            "gt": fact > value,
            "gte": fact >= value,
            "lt": fact < value,
            "lte": fact <= value,
        }[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        matched = any(type(fact) is type(item) and fact == item for item in value)
        return matched if op == "in" else not matched
    if op == "contains_any":
        if not isinstance(fact, str) or not isinstance(value, list):
            return False
        normalized = unicodedata.normalize("NFC", fact).lower()
        return any(
            isinstance(item, str)
            and unicodedata.normalize("NFC", item).lower() in normalized
            for item in value
        )
    return False

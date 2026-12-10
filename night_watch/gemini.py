from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from keywords import ENUMS, KEYWORDS
from prompt import SYSTEM_PROMPT


logger = logging.getLogger(__name__)
DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
REASONS = frozenset(
    {
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
        "NONE",
    }
)
OPS = frozenset(
    {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
)
API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
CALL_TIMEOUT = 4.0
RULESET_TIMEOUT = 5.0
RETRY_REMAINING = 1.5
CACHE_FAILURE = object()
_CACHE: dict[str, dict[str, Any] | object] = {}
_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: dict[str, tuple[float, str | None]] = {}
_MODEL_LOCK = threading.Lock()
_AUTH_FAILURE = False


class TranslationError(ValueError):
    pass


class GeminiAuthError(TranslationError):
    pass


class TransientGeminiError(TranslationError):
    pass


def compile_translation(
    text: str,
    fallback: Callable[[], dict[str, Any]],
    deadline: float | None = None,
) -> dict[str, Any]:
    global _AUTH_FAILURE
    if not isinstance(text, str):
        return fallback()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with _CACHE_LOCK:
        if _AUTH_FAILURE:
            raise GeminiAuthError("Gemini authentication failed")
        cached = _CACHE.get(digest)
    if cached is CACHE_FAILURE:
        raise TranslationError("Cached rule compilation failure")
    if isinstance(cached, dict):
        return copy.deepcopy(cached)

    transient_failure = False
    try:
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            try:
                translated = _translate(text, api_key, deadline)
            except GeminiAuthError:
                with _CACHE_LOCK:
                    _AUTH_FAILURE = True
                    _CACHE[digest] = CACHE_FAILURE
                raise
            except TransientGeminiError as exc:
                transient_failure = True
                logger.warning("Gemini transient failure (%s); using regex fallback", exc)
                try:
                    translated = fallback()
                except Exception as exc:
                    raise TransientGeminiError(
                        "Gemini is temporarily unavailable and regex compilation failed"
                    ) from exc
            except Exception:
                translated = fallback()
        else:
            translated = fallback()
    except Exception:
        if not transient_failure:
            with _CACHE_LOCK:
                _CACHE[digest] = CACHE_FAILURE
        raise
    if not transient_failure:
        with _CACHE_LOCK:
            _CACHE[digest] = copy.deepcopy(translated)
    return translated


def validate_translation(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {
        "when",
        "decision",
        "reason",
        "freeze",
        "stop",
    }:
        raise TranslationError("Invalid translation object shape")
    decision = value["decision"]
    reason = value["reason"]
    if not isinstance(decision, str) or decision not in DECISIONS:
        raise TranslationError("Invalid decision")
    if not isinstance(reason, str) or reason not in REASONS:
        raise TranslationError("Invalid reason")
    if type(value["freeze"]) is not bool or type(value["stop"]) is not bool:
        raise TranslationError("Invalid freeze/stop flags")
    condition = _validate_condition(value["when"], 1)
    return {
        "condition": condition,
        "decision": decision,
        "reason": reason,
        "freeze": bool(value["freeze"] and decision == "DECLINE"),
        "stop": value["stop"],
    }


def _validate_condition(node: Any, depth: int) -> dict[str, Any]:
    if depth > 6 or not isinstance(node, dict):
        raise TranslationError("Invalid condition tree depth or node")
    if set(node) in ({"all"}, {"any"}):
        key = next(iter(node))
        children = node[key]
        if not isinstance(children, list):
            raise TranslationError("Condition group must contain a list")
        return {key: [_validate_condition(child, depth + 1) for child in children]}
    if set(node) == {"not"}:
        return {"not": _validate_condition(node["not"], depth + 1)}
    if set(node) != {"fact", "op", "value"}:
        raise TranslationError("Invalid condition leaf shape")

    fact, op, value = node["fact"], node["op"], node["value"]
    if not isinstance(fact, str) or not isinstance(op, str) or op not in OPS:
        raise TranslationError("Invalid fact or operator")
    if fact not in KEYWORDS:
        fact = "UNDEFINED"
    if op == "is_missing":
        value = None
    elif op in {"gt", "gte", "lt", "lte"}:
        if type(value) is not int:
            raise TranslationError("Ordered comparisons require an integer")
    elif op in {"in", "not_in"}:
        if not isinstance(value, list) or not all(_is_scalar(item) for item in value):
            raise TranslationError("Membership comparisons require scalar lists")
    elif op == "contains_any":
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise TranslationError("contains_any requires a string list")
    elif not _is_scalar(value):
        raise TranslationError("Invalid comparison value")

    enum_values = ENUMS.get(fact)
    if enum_values is not None and op != "is_missing":
        candidates = value if op in {"in", "not_in"} else [value]
        if any(not isinstance(item, str) or item not in enum_values for item in candidates):
            raise TranslationError("Invalid enum value")
    return {"fact": fact, "op": op, "value": value}


def _is_scalar(value: Any) -> bool:
    return value is None or type(value) in {str, int, bool}


def _translate(text: str, api_key: str, deadline: float | None) -> dict[str, Any]:
    if deadline is None:
        deadline = time.monotonic() + RULESET_TIMEOUT
    model = _configured_model() or _discover_model(api_key, deadline)
    last_error: Exception | None = None
    transient = False
    transient_message = "Gemini request timed out"
    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            transient = True
            break
        try:
            response_text = _generate(text, api_key, model, min(CALL_TIMEOUT, remaining))
            parsed = json.loads(response_text)
            return validate_translation(parsed)
        except HTTPError as exc:
            if exc.code in {400, 401, 403}:
                raise GeminiAuthError(
                    f"Gemini authentication request returned HTTP {exc.code}"
                ) from exc
            last_error = exc
            retryable = exc.code == 429 or 500 <= exc.code <= 599
            transient = retryable
            if retryable:
                transient_message = f"Gemini returned HTTP {exc.code}"
        except (json.JSONDecodeError, TranslationError) as exc:
            last_error = exc
            retryable = True
        except (TimeoutError, URLError, OSError) as exc:
            last_error = exc
            retryable = False
            transient = True
            transient_message = "Gemini request timed out"
        if attempt == 0 and retryable and deadline - time.monotonic() >= RETRY_REMAINING:
            continue
        break
    error = TransientGeminiError if transient else TranslationError
    raise error(transient_message if transient else "Gemini translation failed") from last_error


def _configured_model() -> str | None:
    model = os.environ.get("GEMINI_MODEL")
    if not model:
        return None
    model = model.removeprefix("models/")
    if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
        raise TranslationError("Invalid GEMINI_MODEL")
    return model


def _discover_model(api_key: str, deadline: float) -> str:
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    now = time.monotonic()
    with _MODEL_LOCK:
        if _AUTH_FAILURE:
            raise GeminiAuthError("Gemini authentication failed")
        cached = _MODEL_CACHE.get(key_hash)
        if cached and cached[0] > now:
            if cached[1]:
                return cached[1]
            raise TransientGeminiError("Gemini model discovery is temporarily unavailable")
        timeout = min(1.5, deadline - now)
        if timeout <= 0:
            raise TranslationError("Model discovery deadline expired")
        request = Request(
            f"{API_ROOT}/models",
            headers={"x-goog-api-key": api_key},
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            if exc.code in {400, 401, 403}:
                raise GeminiAuthError(
                    f"Gemini model discovery returned HTTP {exc.code}"
                ) from exc
            _MODEL_CACHE[key_hash] = (now + 30, None)
            is_transient = exc.code == 429 or exc.code >= 500
            error = TransientGeminiError if is_transient else TranslationError
            message = (
                f"Gemini model discovery returned HTTP {exc.code}"
                if is_transient
                else "Gemini model discovery failed"
            )
            raise error(message) from exc
        except (TimeoutError, URLError, OSError) as exc:
            _MODEL_CACHE[key_hash] = (now + 30, None)
            raise TransientGeminiError("Gemini model discovery timed out") from exc
        except Exception as exc:
            _MODEL_CACHE[key_hash] = (now + 30, None)
            raise TranslationError("Gemini model discovery failed") from exc
        candidates = []
        for item in data.get("models", []):
            name = item.get("name", "")
            methods = item.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name.lower():
                candidates.append(name.removeprefix("models/"))
        if not candidates:
            _MODEL_CACHE[key_hash] = (now + 30, None)
            raise TranslationError("No compatible Flash model available")
        model = sorted(candidates, key=_model_rank)[0]
        _MODEL_CACHE[key_hash] = (now + 3600, model)
        return model


def _model_rank(model: str) -> tuple[Any, ...]:
    lowered = model.lower()
    version = tuple(-int(part) for part in re.findall(r"\d+", model))
    return (
        0 if "flash-lite" in lowered else 1,
        1 if any(tag in lowered for tag in ("preview", "exp")) else 0,
        version,
        model,
    )


def _generate(text: str, api_key: str, model: str, timeout: float) -> str:
    generation_config: dict[str, Any] = {
        "temperature": 0,
        "responseMimeType": "application/json",
    }
    if "2.5" in model:
        generation_config["thinkingConfig"] = {"thinkingBudget": 0}
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": generation_config,
    }
    request = Request(
        f"{API_ROOT}/models/{model}:generateContent",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    with urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    return payload["candidates"][0]["content"]["parts"][0]["text"]

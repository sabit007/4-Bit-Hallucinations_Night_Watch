import re
from datetime import datetime
from typing import Any


OUT_TYPES = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY_OUT = OUT_TYPES
MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}

EVENT_PATHS = {
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
}


def compute_facts(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    balances: dict[str, int],
    confirmed_fraud: set[str],
    requested: set[str] | frozenset[str],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name in requested:
        if name.startswith("event."):
            result[name] = _path(event, name[6:]) if name in EVENT_PATHS else None
        elif name == "account.balance":
            result[name] = balances.get(event.get("account_id")) if event.get("type") in MONEY_OUT else None
        elif name == "txn.hour":
            result[name] = _time(event).hour if event.get("type") in MONEY_OUT else None
        elif name == "txn.geo_is_home":
            if (
                event.get("type") in {"TRANSFER", "MFS_CASHOUT"}
                and "geo" in event
                and _path(event, "customer.home_geo") is not None
            ):
                result[name] = event["geo"] == _path(event, "customer.home_geo")
            else:
                result[name] = None
        elif name == "txn.amount_pct_of_monthly_avg":
            if event.get("type") in MONEY_OUT:
                avg = _path(event, "customer.avg_monthly_out")
                if type(avg) is int:
                    result[name] = event["amount"] * 100 // max(1, avg)
                else:
                    result[name] = None
            else:
                result[name] = None
        elif name == "counterparty.is_new":
            result[name] = (
                event["counterparty"].get("first_seen") is None
                if event.get("type") == "TRANSFER"
                else None
            )
        elif name == "counterparty.first_seen_days":
            result[name] = _first_seen_days(event) if event.get("type") == "TRANSFER" else None
        elif name == "counterparty.confirmed_fraud":
            result[name] = (
                event["counterparty"].get("account_id") in confirmed_fraud
                if event.get("type") == "TRANSFER"
                else None
            )
        elif name == "counterparty.mins_since_beneficiary_add":
            result[name] = _mins_since_beneficiary(event, history) if event.get("type") == "TRANSFER" else None
        elif name.startswith("f."):
            result[name] = _feature(name, event, history)
        else:
            result[name] = None
    return result


def _feature(name: str, event: dict[str, Any], history: list[dict[str, Any]]) -> Any:
    if name.startswith("f.out_count_"):
        window = _window(name, "f.out_count_")
        if window not in {10, 15, 20, 25, 30}:
            return None
        return _count(event, history, OUT_TYPES, "account_id", "account_id", window)
    if name.startswith("f.failed_logins_"):
        window = _window(name, "f.failed_logins_")
        if window not in {20, 30, 45, 60}:
            return None
        return _count(
            event,
            history,
            {"LOGIN"},
            "customer.id",
            "customer.id",
            window,
            lambda row: row.get("success") is False,
        )
    if name == "f.out_cnt_60m":
        return _count(event, history, OUT_TYPES, "account_id", "account_id", 60)
    if name == "f.bills_20m":
        return _count(event, history, {"BILL_PAY"}, "account_id", "account_id", 20)
    if name == "f.card_30m":
        return _count(event, history, {"CARD_TXN"}, "card_id", "card_id", 30)
    if name == "f.card_cnt_5m":
        return _count(event, history, {"CARD_TXN"}, "card_id", "card_id", 5)
    if name == "f.card_count_10m":
        return _count(event, history, {"CARD_TXN"}, "card_id", "card_id", 10)
    if name == "f.card_txn_15m":
        return _count(event, history, {"CARD_TXN"}, "card_id", "card_id", 15)
    if name == "f.cash_count_60m":
        return _count(event, history, {"MFS_CASHOUT"}, "customer.id", "customer.id", 60)
    if name == "f.cashouts_10m":
        return _count(event, history, {"MFS_CASHOUT"}, "account_id", "account_id", 10)
    if name == "f.dev_fail_30m":
        return _count(
            event,
            history,
            {"LOGIN"},
            "device_id",
            "device_id",
            30,
            lambda row: row.get("success") is False,
        )
    if name == "f.failed_25m":
        return _count(
            event,
            history,
            {"LOGIN"},
            "customer.id",
            "customer.id",
            25,
            lambda row: row.get("success") is False,
        )
    if name == "f.out_sum_30m_inc":
        return _sum(event, history, OUT_TYPES, "account_id", "account_id", 30, include_current=True)
    if name.startswith("f.out_sum_"):
        window = _window(name, "f.out_sum_")
        if window not in {15, 30, 60, 90}:
            return None
        return _sum(event, history, OUT_TYPES, "account_id", "account_id", window)
    if name == "f.out_new_sum_90m":
        return _sum(
            event,
            history,
            {"TRANSFER"},
            "account_id",
            "account_id",
            90,
            predicate=lambda row: row.get("counterparty", {}).get("first_seen") is None,
        )
    if name == "f.cust_amt_60m":
        return _sum(
            event,
            history,
            {"TRANSFER", "LOGIN"},
            "customer.id",
            "customer.id",
            60,
        )
    if name == "f.tr_max_60m":
        return _maximum(event, history, {"TRANSFER"}, "account_id", "account_id", 60)
    if name == "f.cash_max_45m":
        return _maximum(event, history, {"MFS_CASHOUT"}, "account_id", "account_id", 45)
    if name == "f.card_max_30m":
        return _maximum(event, history, {"CARD_TXN"}, "card_id", "card_id", 30)
    if name == "f.card_max_120m":
        return _maximum(event, history, {"CARD_TXN"}, "card_id", "card_id", 120, include_current=True)
    if name == "f.small_card_10m":
        return _count(
            event,
            history,
            {"CARD_TXN"},
            "card_id",
            "card_id",
            10,
            lambda row: type(row.get("amount")) is int and row["amount"] <= 100,
        )
    if name == "f.dev_big_60m":
        return _count(
            event,
            history,
            {"TRANSFER", "MFS_CASHOUT"},
            "device_id",
            "device_id",
            60,
            lambda row: type(row.get("amount")) is int and row["amount"] >= 10000,
        )
    if name == "f.dev_people_60m":
        return _distinct(
            event,
            history,
            {"LOGIN", "TRANSFER"},
            "device_id",
            "device_id",
            "customer.id",
            60,
        )
    if name == "f.devices_60m":
        return _distinct(
            event,
            history,
            {"LOGIN"},
            "customer.id",
            "customer.id",
            "device_id",
            60,
        )
    if name in ("f.cp_senders_30m", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m"):
        window = {
            "f.cp_senders_30m": 30,
            "f.payers_60m": 60,
            "f.senders_15m": 15,
            "f.senders_to_cp_60m": 60,
        }[name]
        include = name in ("f.cp_senders_30m", "f.senders_15m", "f.senders_to_cp_60m")
        return _distinct(
            event,
            history,
            {"TRANSFER"},
            "counterparty.account_id",
            "counterparty.account_id",
            "account_id",
            window,
            include_current=include,
        )
    if name in ("f.agents_90m",):
        return _distinct(
            event,
            history,
            {"MFS_CASHOUT"},
            "account_id",
            "account_id",
            "agent_id",
            90,
            include_current=True,
        )
    if name == "f.last_memo":
        return _latest_value(event, history, {"TRANSFER"}, "account_id", "account_id", "memo")
    if name == "f.last_out_memo":
        return _latest_value(event, history, {"TRANSFER", "MFS_CASHOUT"}, "account_id", "account_id", "memo")
    if name == "f.last_reset_method":
        return _latest_value(
            event,
            history,
            {"PASSWORD_RESET"},
            "customer.id",
            "customer.id",
            "method",
        )
    if name == "f.mins_since_device_change":
        return _minutes_since(event, history, {"DEVICE_CHANGE"}, "customer.id", "customer.id")
    if name == "f.mins_since_fail":
        return _minutes_since(
            event,
            history,
            {"LOGIN"},
            "customer.id",
            "customer.id",
            lambda row: row.get("success") is False,
        )
    if name == "f.mins_since_login":
        return _minutes_since(
            event,
            history,
            {"LOGIN"},
            "customer.id",
            "customer.id",
            lambda row: row.get("success") is True,
        )
    if name == "f.mins_since_out":
        return _minutes_since(event, history, OUT_TYPES, "account_id", "account_id")
    if name == "f.mins_since_reset":
        return _minutes_since(event, history, {"PASSWORD_RESET"}, "customer.id", "customer.id")
    if name == "f.mins_since_sim_swap":
        return _minutes_since(event, history, {"SIM_SWAP"}, "customer.id", "customer.id")
    if name == "f.new_device":
        return _latest_value(event, history, {"DEVICE_CHANGE"}, "customer.id", "customer.id", "new_device_id")
    return None


def _records(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    window: int,
    predicate: Any = None,
    include_current: bool = False,
) -> list[dict[str, Any]] | None:
    key = _path(event, current_key)
    if key is None:
        return None
    now = _time(event)
    start = now.timestamp() - window * 60
    records = [
        row
        for row in history
        if row.get("type") in types
        and _same(_path(row, row_key), key)
        and start <= _time(row).timestamp() <= now.timestamp()
        and (predicate is None or predicate(row))
    ]
    if (
        include_current
        and event.get("type") in types
        and _same(_path(event, row_key), key)
        and (predicate is None or predicate(event))
    ):
        records.append(event)
    return records


def _count(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    window: int,
    predicate: Any = None,
) -> int | None:
    rows = _records(event, history, types, current_key, row_key, window, predicate)
    return len(rows) if rows is not None else None


def _sum(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    window: int,
    predicate: Any = None,
    include_current: bool = False,
) -> int | None:
    rows = _records(event, history, types, current_key, row_key, window, predicate, include_current)
    if rows is None:
        return None
    return sum(row["amount"] for row in rows if type(row.get("amount")) is int)


def _maximum(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    window: int,
    include_current: bool = False,
) -> int | None:
    rows = _records(event, history, types, current_key, row_key, window, include_current=include_current)
    if rows is None:
        return None
    amounts = [row["amount"] for row in rows if type(row.get("amount")) is int]
    return max(amounts) if amounts else None


def _distinct(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    value_key: str,
    window: int,
    include_current: bool = False,
) -> int | None:
    rows = _records(event, history, types, current_key, row_key, window, include_current=include_current)
    if rows is None:
        return None
    values = [_path(row, value_key) for row in rows]
    values = [value for value in values if value is not None]
    return len({(type(value), value) for value in values})


def _minutes_since(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    predicate: Any = None,
) -> int | None:
    key = _path(event, current_key)
    if key is None:
        return None
    relevant = [
        row
        for row in history
        if row.get("type") in types
        and _same(_path(row, row_key), key)
        and (predicate is None or predicate(row))
    ]
    if not relevant:
        return None
    latest = max(_time(row) for row in relevant)
    return int((_time(event) - latest).total_seconds() // 60)


def _latest_value(
    event: dict[str, Any],
    history: list[dict[str, Any]],
    types: set[str],
    current_key: str,
    row_key: str,
    value_key: str,
) -> Any:
    key = _path(event, current_key)
    if key is None:
        return None
    relevant = [
        row
        for row in history
        if row.get("type") in types and _same(_path(row, row_key), key)
    ]
    if not relevant:
        return None
    latest = max(relevant, key=lambda row: row["seq"])
    return _path(latest, value_key)


def _first_seen_days(event: dict[str, Any]) -> int | None:
    first_seen = event["counterparty"].get("first_seen")
    if first_seen is None:
        return None
    event_day = _time(event).date()
    return (event_day - datetime.strptime(first_seen, "%Y-%m-%d").date()).days


def _mins_since_beneficiary(event: dict[str, Any], history: list[dict[str, Any]]) -> int | None:
    customer_id = _path(event, "customer.id")
    payee_id = _path(event, "counterparty.account_id")
    if customer_id is None or payee_id is None:
        return None
    adds = [
        row
        for row in history
        if row.get("type") == "BENEFICIARY_ADD"
        and _same(_path(row, "customer.id"), customer_id)
        and _same(_path(row, "beneficiary.account_id"), payee_id)
    ]
    if not adds:
        return None
    latest = max(_time(row) for row in adds)
    return int((_time(event) - latest).total_seconds() // 60)


def _window(name: str, prefix: str) -> int:
    match = re.fullmatch(re.escape(prefix) + r"(\d+)m", name)
    return int(match.group(1)) if match else -1


def _path(value: dict[str, Any], dotted: str) -> Any:
    current: Any = value
    for segment in dotted.split("."):
        if not isinstance(current, dict) or segment not in current:
            return None
        current = current[segment]
    return current


def _same(first: Any, second: Any) -> bool:
    return first is not None and second is not None and type(first) is type(second) and first == second


def _time(event: dict[str, Any]) -> datetime:
    value = event.get("ts")
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value)

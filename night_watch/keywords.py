from __future__ import annotations

import re


KEYWORDS = frozenset(
    """
event.type event.amount event.account_id event.customer.id event.customer.segment event.customer.age_band
event.customer.account_age_days event.customer.last_active_days event.customer.avg_monthly_out event.customer.home_geo
event.geo event.device_id event.rail event.memo event.counterparty.account_id event.counterparty.bank
event.counterparty.name event.counterparty.first_seen event.agent_id event.card_id event.merchant.id
event.merchant.category event.merchant.country event.entry_mode event.biller_category event.source event.source_country
event.success event.old_device_id event.new_device_id event.method event.beneficiary.account_id event.beneficiary.bank
event.beneficiary.name event.ref_seq event.verdict
account.balance txn.hour txn.geo_is_home txn.amount_pct_of_monthly_avg counterparty.is_new counterparty.first_seen_days
counterparty.confirmed_fraud counterparty.mins_since_beneficiary_add
f.agents_90m f.bills_20m f.card_30m f.card_cnt_5m f.card_count_10m f.card_max_120m f.card_max_30m f.card_txn_15m
f.cash_count_60m f.cash_max_45m f.cashouts_10m f.cp_senders_30m f.cust_amt_60m f.dev_big_60m f.dev_fail_30m
f.dev_people_60m f.devices_60m f.failed_25m f.failed_logins_20m f.failed_logins_30m f.failed_logins_45m
f.failed_logins_60m f.last_memo f.last_out_memo f.last_reset_method f.mins_since_device_change f.mins_since_fail
f.mins_since_login f.mins_since_out f.mins_since_reset f.mins_since_sim_swap f.new_device f.out_cnt_60m
f.out_count_10m f.out_count_15m f.out_count_20m f.out_count_25m f.out_count_30m f.out_new_sum_90m f.out_sum_30m_inc
f.out_sum_15m f.out_sum_30m f.out_sum_60m f.out_sum_90m f.payers_60m f.senders_15m f.senders_to_cp_60m
f.small_card_10m f.tr_max_60m
""".split()
)

EVENT_KINDS = {
    "event.type": "all event kinds",
    "event.amount": "SALARY_CREDIT, REMITTANCE_IN, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY",
    "event.account_id": "SALARY_CREDIT, REMITTANCE_IN, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY",
    "event.customer.id": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.segment": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.age_band": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.account_age_days": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.last_active_days": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.avg_monthly_out": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.customer.home_geo": "BENEFICIARY_ADD, BILL_PAY, CARD_TXN, DEVICE_CHANGE, LOGIN, MFS_CASHOUT, PASSWORD_RESET, REMITTANCE_IN, SALARY_CREDIT, SIM_SWAP, TRANSFER",
    "event.geo": "LOGIN, MFS_CASHOUT, TRANSFER",
    "event.device_id": "LOGIN, PASSWORD_RESET, TRANSFER",
    "event.rail": "TRANSFER",
    "event.memo": "all event kinds when the optional memo field is present",
    "event.counterparty.account_id": "TRANSFER",
    "event.counterparty.bank": "TRANSFER",
    "event.counterparty.name": "TRANSFER",
    "event.counterparty.first_seen": "TRANSFER",
    "event.agent_id": "MFS_CASHOUT",
    "event.card_id": "CARD_TXN",
    "event.merchant.id": "CARD_TXN",
    "event.merchant.category": "CARD_TXN",
    "event.merchant.country": "CARD_TXN",
    "event.entry_mode": "CARD_TXN",
    "event.biller_category": "BILL_PAY",
    "event.source": "SALARY_CREDIT",
    "event.source_country": "REMITTANCE_IN",
    "event.success": "LOGIN",
    "event.old_device_id": "DEVICE_CHANGE",
    "event.new_device_id": "DEVICE_CHANGE",
    "event.method": "PASSWORD_RESET",
    "event.beneficiary.account_id": "BENEFICIARY_ADD",
    "event.beneficiary.bank": "BENEFICIARY_ADD",
    "event.beneficiary.name": "BENEFICIARY_ADD",
    "event.ref_seq": "ANALYST_VERDICT",
    "event.verdict": "ANALYST_VERDICT",
}

BUILTIN_CONTEXT = {
    "account.balance": "available balance before the current money-out event; keyed by account",
    "txn.hour": "hour in Dhaka for the current money-out event",
    "txn.geo_is_home": "whether current TRANSFER or MFS_CASHOUT geo equals customer home_geo",
    "txn.amount_pct_of_monthly_avg": "current money-out amount as integer percent of the customer's average monthly outgoing amount",
    "counterparty.is_new": "whether current TRANSFER payee has no first_seen value",
    "counterparty.first_seen_days": "days since current TRANSFER payee was first seen",
    "counterparty.confirmed_fraud": "whether current TRANSFER payee account is confirmed fraud",
    "counterparty.mins_since_beneficiary_add": "minutes since the most recent prior BENEFICIARY_ADD for this customer/payee",
}
BUILTIN_METADATA = {
    "account.balance": ("TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY", "account_id", "before current payment", "no"),
    "txn.hour": ("TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY", "current event timestamp in Dhaka", "current event", "yes"),
    "txn.geo_is_home": ("TRANSFER, MFS_CASHOUT", "event.geo and customer.home_geo", "current event", "yes"),
    "txn.amount_pct_of_monthly_avg": ("TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY", "current amount and customer.avg_monthly_out", "current event", "yes"),
    "counterparty.is_new": ("TRANSFER", "counterparty.first_seen", "current payee", "yes"),
    "counterparty.first_seen_days": ("TRANSFER", "counterparty.first_seen", "current payee", "yes"),
    "counterparty.confirmed_fraud": ("TRANSFER", "counterparty.account_id", "current payee", "yes"),
    "counterparty.mins_since_beneficiary_add": ("TRANSFER with prior BENEFICIARY_ADD history", "customer.id and beneficiary.account_id", "prior events", "no"),
}

FEATURE_CONTEXT = {
    "f.agents_90m": "distinct MFS_CASHOUT agent IDs for this account, 90 minutes; includes current event",
    "f.bills_20m": "BILL_PAY count for this account, 20 minutes before; excludes current event",
    "f.card_30m": "CARD_TXN count for this card, 30 minutes before; excludes current event",
    "f.card_cnt_5m": "CARD_TXN count for this card, 5 minutes before; excludes current event",
    "f.card_count_10m": "CARD_TXN count for this card, 10 minutes before; excludes current event",
    "f.card_max_120m": "largest CARD_TXN amount for this card in 120 minutes; includes current event",
    "f.card_max_30m": "largest earlier CARD_TXN amount for this card in 30 minutes",
    "f.card_txn_15m": "CARD_TXN count for this card, 15 minutes before; excludes current event",
    "f.cash_count_60m": "MFS_CASHOUT count for this customer, 60 minutes before; excludes current event",
    "f.cash_max_45m": "largest earlier MFS_CASHOUT amount for this account in 45 minutes",
    "f.cashouts_10m": "MFS_CASHOUT count for this account, 10 minutes before; excludes current event",
    "f.cp_senders_30m": "distinct sending accounts transferring to this payee account in 30 minutes; includes current event",
    "f.cust_amt_60m": "sum of TRANSFER and LOGIN amounts for this customer in 60 minutes before; excludes current event",
    "f.dev_big_60m": "TRANSFER and MFS_CASHOUT count of at least 10000 from this device in 60 minutes before",
    "f.dev_fail_30m": "failed LOGIN count for this device in 30 minutes before",
    "f.dev_people_60m": "distinct customers using this device for LOGIN or TRANSFER in 60 minutes before",
    "f.devices_60m": "distinct devices used by this customer for LOGIN in 60 minutes before",
    "f.failed_25m": "failed LOGIN count for this customer in 25 minutes before",
    "f.last_memo": "memo of this account's most recent earlier TRANSFER",
    "f.last_out_memo": "memo of this account's most recent earlier TRANSFER or MFS_CASHOUT",
    "f.last_reset_method": "method of this customer's most recent earlier PASSWORD_RESET",
    "f.mins_since_device_change": "minutes since this customer's most recent earlier DEVICE_CHANGE",
    "f.mins_since_fail": "minutes since this customer's most recent earlier failed LOGIN",
    "f.mins_since_login": "minutes since this customer's most recent earlier successful LOGIN",
    "f.mins_since_out": "minutes since this account's most recent earlier money-out event",
    "f.mins_since_reset": "minutes since this customer's most recent earlier PASSWORD_RESET",
    "f.mins_since_sim_swap": "minutes since this customer's most recent earlier SIM_SWAP",
    "f.new_device": "new_device_id from this customer's most recent earlier DEVICE_CHANGE",
    "f.out_cnt_60m": "money-out count for this account, 60 minutes before; excludes current event",
    "f.out_new_sum_90m": "sum of earlier TRANSFER amounts to never-before-paid payees for this account in 90 minutes",
    "f.out_sum_30m_inc": "money-out amount sum for this account, 30 minutes; includes current event",
    "f.payers_60m": "distinct sending accounts transferring to this payee account in 60 minutes before",
    "f.senders_to_cp_60m": "distinct sending accounts transferring to this payee account in 60 minutes; includes current event",
    "f.senders_15m": "distinct sending accounts transferring to this payee account in 15 minutes; includes current event",
    "f.small_card_10m": "earlier CARD_TXN count for this card with amount at most 100, in 10 minutes",
    "f.tr_max_60m": "largest earlier TRANSFER amount for this account in 60 minutes",
}

ENUMS = {
    "event.type": frozenset(
        {
            "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
            "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE",
            "SALARY_CREDIT", "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
        }
    ),
    "event.customer.segment": frozenset(
        {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
    ),
    "event.customer.age_band": frozenset({"18-25", "26-35", "36-45", "46-59", "60+"}),
    "event.rail": frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"}),
    "event.entry_mode": frozenset({"ONLINE", "POS"}),
    "event.verdict": frozenset({"FRAUD", "LEGIT"}),
}


def _feature_metadata(fact: str) -> tuple[str, str, str, str]:
    meaning = FEATURE_CONTEXT.get(fact)
    window_match = re.search(r"_(\d+)m", fact)
    window = f"{window_match.group(1)} minutes before current event" if window_match else "latest earlier matching event"
    include_current = fact in {
        "f.agents_90m",
        "f.card_max_120m",
        "f.cp_senders_30m",
        "f.out_sum_30m_inc",
        "f.senders_15m",
        "f.senders_to_cp_60m",
    }

    if fact.startswith(("f.out_count_", "f.out_cnt_", "f.out_sum_")):
        event_kinds, key = "TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY", "account_id"
    elif fact.startswith(("f.failed_", "f.failed_logins_")):
        event_kinds, key = "LOGIN", "customer.id"
    elif fact.startswith("f.card_") or fact == "f.small_card_10m":
        event_kinds, key = "CARD_TXN", "card_id"
    elif fact.startswith(("f.cash_", "f.cashouts_")):
        event_kinds = "MFS_CASHOUT"
        key = "customer.id" if fact == "f.cash_count_60m" else "account_id"
    elif fact in {"f.cp_senders_30m", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m"}:
        event_kinds, key = "TRANSFER", "counterparty.account_id"
    elif fact == "f.agents_90m":
        event_kinds, key = "MFS_CASHOUT", "account_id"
    elif fact == "f.cust_amt_60m":
        event_kinds, key = "TRANSFER, LOGIN", "customer.id"
    elif fact in {"f.dev_big_60m", "f.dev_fail_30m", "f.dev_people_60m"}:
        event_kinds = {
            "f.dev_big_60m": "TRANSFER, MFS_CASHOUT",
            "f.dev_fail_30m": "LOGIN",
            "f.dev_people_60m": "LOGIN, TRANSFER",
        }[fact]
        key = "device_id"
    elif fact == "f.devices_60m":
        event_kinds, key = "LOGIN", "customer.id"
    elif fact == "f.out_new_sum_90m" or fact == "f.tr_max_60m":
        event_kinds, key = "TRANSFER", "account_id"
    elif fact in {"f.last_memo", "f.last_out_memo"}:
        event_kinds = "TRANSFER" if fact == "f.last_memo" else "TRANSFER, MFS_CASHOUT"
        key = "account_id"
    elif fact in {"f.last_reset_method", "f.mins_since_reset"}:
        event_kinds, key = "PASSWORD_RESET", "customer.id"
    elif fact == "f.mins_since_device_change" or fact == "f.new_device":
        event_kinds, key = "DEVICE_CHANGE", "customer.id"
    elif fact == "f.mins_since_fail" or fact == "f.mins_since_login":
        event_kinds, key = "LOGIN", "customer.id"
    elif fact == "f.mins_since_out":
        event_kinds, key = "TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY", "account_id"
    elif fact == "f.mins_since_sim_swap":
        event_kinds, key = "SIM_SWAP", "customer.id"
    else:
        event_kinds, key = "see the named feature family", "see feature definition"
    return (
        meaning or "history-derived count, sum, maximum, distinct count, or latest value",
        event_kinds,
        key,
        f"{window}; current event counts: {'yes' if include_current else 'no'}",
    )


def render_keyword_table() -> str:
    rows = []
    for fact in sorted(KEYWORDS):
        if fact.startswith("event."):
            detail = (
                f"current payload field `{fact[6:]}`; event kinds: {EVENT_KINDS[fact]}; "
                f"key: payload path `{fact[6:]}`; window: current event only; current event counts: yes."
            )
        elif fact in BUILTIN_CONTEXT:
            event_kinds, key, window, counts = BUILTIN_METADATA[fact]
            detail = (
                f"{BUILTIN_CONTEXT[fact]}; event kinds: {event_kinds}; key: {key}; "
                f"window: {window}; current event counts: {counts}."
            )
        else:
            meaning, event_kinds, key, window = _feature_metadata(fact)
            detail = (
                f"{meaning}; event kinds: {event_kinds}; key: {key}; "
                f"window: {window}."
            )
        rows.append(f"- `{fact}`: {detail}")
    return "\n".join(rows)

"""The keyword table of Rule Language Section 2.

Every fact, feature and event field a rule may read. The compiler links the
desk's English to these names; the facts engine computes their values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

# --- Event types -------------------------------------------------------------

LOGIN = "LOGIN"
DEVICE_CHANGE = "DEVICE_CHANGE"
SIM_SWAP = "SIM_SWAP"
PASSWORD_RESET = "PASSWORD_RESET"
BENEFICIARY_ADD = "BENEFICIARY_ADD"
TRANSFER = "TRANSFER"
MFS_CASHOUT = "MFS_CASHOUT"
CARD_TXN = "CARD_TXN"
BILL_PAY = "BILL_PAY"
SALARY_CREDIT = "SALARY_CREDIT"
REMITTANCE_IN = "REMITTANCE_IN"
ANALYST_VERDICT = "ANALYST_VERDICT"

MONEY_OUT_KINDS = (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY)
OUTGOING_KINDS = (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY)


# --- Feature definitions -----------------------------------------------------


@dataclass(frozen=True)
class FeatureSpec:
    """How one feature is computed.

    key: the field that must match between the past event and the current one.
    kinds: the event types that count.
    window: the look-back window in minutes, or None for a "latest earlier
        event" feature.
    counts_current: whether the current event itself may count.
    kind: "count" | "distinct" | "sum" | "max" | "latest" | "mins_since".
    """

    key: str
    kinds: tuple[str, ...]
    window: int | None
    counts_current: bool
    kind: str
    # Extra filters.
    amount_min: int | None = None
    amount_max: int | None = None
    success_is: bool | None = None
    requires_new_counterparty: bool = False
    requires_amount: bool = False
    # For "distinct" features: which field's distinct values are counted.
    key_value: str | None = None


def _f(
    key: str,
    kinds: tuple[str, ...],
    window: int | None,
    counts_current: bool,
    kind: str,
    **kwargs,
) -> FeatureSpec:
    return FeatureSpec(key, kinds, window, counts_current, kind, **kwargs)


#: Every feature keyword of the table, mapped to its definition.
FEATURES: dict[str, FeatureSpec] = {
    # --- counts -------------------------------------------------------------
    "f.agents_90m": _f(
        "account_id", (MFS_CASHOUT,), 90, True, "distinct", key_value="agent_id"
    ),
    "f.bills_20m": _f("account_id", (BILL_PAY,), 20, False, "count"),
    "f.card_30m": _f("card_id", (CARD_TXN,), 30, False, "count"),
    "f.card_cnt_5m": _f("card_id", (CARD_TXN,), 5, False, "count"),
    "f.card_count_10m": _f("card_id", (CARD_TXN,), 10, False, "count"),
    "f.card_txn_15m": _f("card_id", (CARD_TXN,), 15, False, "count"),
    "f.cash_count_60m": _f(
        "customer.id", (MFS_CASHOUT,), 60, False, "count"
    ),
    "f.cashouts_10m": _f("account_id", (MFS_CASHOUT,), 10, False, "count"),
    "f.cp_senders_30m": _f(
        "counterparty.account_id", (TRANSFER,), 30, True, "distinct",
        key_value="account_id",
    ),
    "f.dev_big_60m": _f(
        "device_id", (TRANSFER, MFS_CASHOUT), 60, False, "count",
        amount_min=10000,
    ),
    "f.dev_fail_30m": _f(
        "device_id", (LOGIN,), 30, False, "count", success_is=False
    ),
    "f.dev_people_60m": _f(
        "device_id", (LOGIN, TRANSFER), 60, False, "distinct",
        key_value="customer.id",
    ),
    "f.devices_60m": _f(
        "customer.id", (LOGIN,), 60, False, "distinct", key_value="device_id"
    ),
    "f.failed_25m": _f(
        "customer.id", (LOGIN,), 25, False, "count", success_is=False
    ),
    "f.failed_logins_20m": _f(
        "customer.id", (LOGIN,), 20, False, "count", success_is=False
    ),
    "f.failed_logins_30m": _f(
        "customer.id", (LOGIN,), 30, False, "count", success_is=False
    ),
    "f.failed_logins_45m": _f(
        "customer.id", (LOGIN,), 45, False, "count", success_is=False
    ),
    "f.failed_logins_60m": _f(
        "customer.id", (LOGIN,), 60, False, "count", success_is=False
    ),
    "f.out_cnt_60m": _f("account_id", OUTGOING_KINDS, 60, False, "count"),
    "f.out_count_10m": _f("account_id", OUTGOING_KINDS, 10, False, "count"),
    "f.out_count_15m": _f("account_id", OUTGOING_KINDS, 15, False, "count"),
    "f.out_count_20m": _f("account_id", OUTGOING_KINDS, 20, False, "count"),
    "f.out_count_25m": _f("account_id", OUTGOING_KINDS, 25, False, "count"),
    "f.out_count_30m": _f("account_id", OUTGOING_KINDS, 30, False, "count"),
    "f.payers_60m": _f(
        "counterparty.account_id", (TRANSFER,), 60, False, "distinct",
        key_value="account_id",
    ),
    "f.senders_15m": _f(
        "counterparty.account_id", (TRANSFER,), 15, True, "distinct",
        key_value="account_id",
    ),
    "f.senders_to_cp_60m": _f(
        "counterparty.account_id", (TRANSFER,), 60, True, "distinct",
        key_value="account_id",
    ),
    "f.small_card_10m": _f(
        "card_id", (CARD_TXN,), 10, False, "count", amount_max=100
    ),
    # --- sums ---------------------------------------------------------------
    "f.cust_amt_60m": _f(
        "customer.id", (TRANSFER, LOGIN), 60, False, "sum", requires_amount=True
    ),
    "f.out_new_sum_90m": _f(
        "account_id", (TRANSFER,), 90, False, "sum",
        requires_amount=True, requires_new_counterparty=True,
    ),
    "f.out_sum_15m": _f(
        "account_id", OUTGOING_KINDS, 15, False, "sum", requires_amount=True
    ),
    "f.out_sum_30m": _f(
        "account_id", OUTGOING_KINDS, 30, False, "sum", requires_amount=True
    ),
    "f.out_sum_60m": _f(
        "account_id", OUTGOING_KINDS, 60, False, "sum", requires_amount=True
    ),
    "f.out_sum_90m": _f(
        "account_id", OUTGOING_KINDS, 90, False, "sum", requires_amount=True
    ),
    "f.out_sum_30m_inc": _f(
        "account_id", OUTGOING_KINDS, 30, True, "sum", requires_amount=True
    ),
    # --- maxima -------------------------------------------------------------
    "f.card_max_30m": _f("card_id", (CARD_TXN,), 30, False, "max"),
    "f.card_max_120m": _f("card_id", (CARD_TXN,), 120, True, "max"),
    "f.cash_max_45m": _f("account_id", (MFS_CASHOUT,), 45, False, "max"),
    "f.tr_max_60m": _f("account_id", (TRANSFER,), 60, False, "max"),
    # --- mins_since ---------------------------------------------------------
    "f.mins_since_device_change": _f(
        "customer.id", (DEVICE_CHANGE,), None, False, "mins_since"
    ),
    "f.mins_since_fail": _f(
        "customer.id", (LOGIN,), None, False, "mins_since", success_is=False
    ),
    "f.mins_since_login": _f(
        "customer.id", (LOGIN,), None, False, "mins_since", success_is=True
    ),
    "f.mins_since_out": _f("account_id", OUTGOING_KINDS, None, False, "mins_since"),
    "f.mins_since_reset": _f(
        "customer.id", (PASSWORD_RESET,), None, False, "mins_since"
    ),
    "f.mins_since_sim_swap": _f(
        "customer.id", (SIM_SWAP,), None, False, "mins_since"
    ),
    # --- latest value -------------------------------------------------------
    "f.last_memo": _f("account_id", (TRANSFER,), None, False, "latest",
                      key_value="memo"),
    "f.last_out_memo": _f(
        "account_id", (TRANSFER, MFS_CASHOUT), None, False, "latest",
        key_value="memo",
    ),
    "f.last_reset_method": _f(
        "customer.id", (PASSWORD_RESET,), None, False, "latest", key_value="method"
    ),
    "f.new_device": _f(
        "customer.id", (DEVICE_CHANGE,), None, False, "latest",
        key_value="new_device_id",
    ),
}

#: Windows for the parameterised features, e.g. f.out_count_{N}m.
FEATURE_WINDOWS: dict[str, tuple[int, ...]] = {
    "f.failed_logins_{N}m": (20, 30, 45, 60),
    "f.out_count_{N}m": (10, 15, 20, 25, 30),
    "f.out_sum_{N}m": (15, 30, 60, 90),
}

#: Built-in facts of Rule Language Section 1.5.
BUILTIN_FACTS = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)

#: Every event field keyword of the table.
EVENT_FIELDS = frozenset(
    {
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
)

#: The outcome words of the table, said as plain English.
DECISION_WORDS: dict[str, str] = {
    "APPROVE": "approve",
    "HOLD": "hold",
    "DECLINE": "decline",
}

REASON_WORDS: dict[str, str] = {
    "ACCOUNT_TAKEOVER": "account takeover",
    "MULE_ACTIVITY": "mule activity",
    "SOCIAL_ENGINEERING_SCAM": "social engineering scam",
    "CARD_TESTING": "card testing",
    "DORMANT_REACTIVATION": "dormant reactivation",
    "NONE": "no fraud reason",
}

#: The reverse direction, for compiling "as an account takeover".
WORD_TO_DECISION = {v: k for k, v in DECISION_WORDS.items()}
WORD_TO_REASON = {v: k for k, v in REASON_WORDS.items()}
# Also accept the enum spelling itself ("ACCOUNT_TAKEOVER") as a fallback.
WORD_TO_DECISION.update({k.lower(): k for k in DECISION_WORDS})
WORD_TO_REASON.update({k.lower(): k for k in REASON_WORDS})

Operator = Literal[
    "eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any",
    "is_missing",
]

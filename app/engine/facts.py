"""Compute the facts and features of the keyword table for one event.

Section 1.6 of the Rule Language defines how each feature is computed:

1. History is every valid, non-duplicate event already processed in this night,
   in seq order, whatever decision it got.
2. A feature sees everything that already happened tonight, including events
   from before a RULES_UPDATE.
3. A past event counts only if it has the same value as the current event at
   the feature's key. If the current event has no value there, the feature is
   missing.
4. "In the W minutes before this event (both ends included)" means its ts
   lies in [t-W, t].
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))

from ..schemas.events import NightEvent
from .keywords import (
    BUILTIN_FACTS,
    EVENT_FIELDS,
    FEATURES,
    FeatureSpec,
)


def _get_path(obj: Any, path: str) -> Any:
    """Read a dotted path off a nested object; None when absent."""
    current = obj
    for part in path.split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            current = current.get(part)
        else:
            current = getattr(current, part, None)
    return current


def event_field(event: NightEvent | None, path: str) -> Any:
    """The value of an `event.<path>` keyword for the current event."""
    if event is None:
        return None
    # Accept the path with or without the "event." prefix.
    path = path.removeprefix("event.")
    if path == "type":
        return event.type
    if path.startswith("customer."):
        return _get_path(event.customer, path[len("customer."):])
    if path.startswith("counterparty."):
        return _get_path(event.counterparty, path[len("counterparty."):])
    if path.startswith("merchant."):
        return _get_path(event.merchant, path[len("merchant."):])
    if path.startswith("beneficiary."):
        return _get_path(event.beneficiary, path[len("beneficiary."):])
    simple = {
        "amount": "amount",
        "account_id": "account_id",
        "rail": "rail",
        "memo": "memo",
        "device_id": "device_id",
        "geo": "geo",
        "agent_id": "agent_id",
        "card_id": "card_id",
        "entry_mode": "entry_mode",
        "biller_category": "biller_category",
        "source": "source",
        "source_country": "source_country",
        "success": "success",
        "old_device_id": "old_device_id",
        "new_device_id": "new_device_id",
        "method": "method",
        "ref_seq": "ref_seq",
        "verdict": "verdict",
    }
    if path in simple:
        return getattr(event, simple[path], None)
    return None


def _in_window(event_ts: datetime, current_ts: datetime, minutes: int) -> bool:
    """Both ends of the window included: [t-W, t]."""
    delta = (current_ts - event_ts).total_seconds()
    return 0 <= delta <= minutes * 60


def _matches_key(spec: FeatureSpec, event: NightEvent, key_value: Any) -> bool:
    """Whether a past event shares the current event's value at the key."""
    if key_value is None:
        return False
    past = event_field(event, spec.key)
    if past is None:
        return False
    if isinstance(past, bool) != isinstance(key_value, bool):
        return False
    return past == key_value


def _feature_passes_filters(spec: FeatureSpec, event: NightEvent) -> bool:
    """The extra filters of a feature definition."""
    if spec.amount_min is not None:
        amount = event_field(event, "amount")
        if not isinstance(amount, int) or isinstance(amount, bool):
            return False
        if amount < spec.amount_min:
            return False
    if spec.amount_max is not None:
        amount = event_field(event, "amount")
        if not isinstance(amount, int) or isinstance(amount, bool):
            return False
        if amount > spec.amount_max:
            return False
    if spec.success_is is not None:
        success = event_field(event, "success")
        if success is not spec.success_is:
            return False
    if spec.requires_amount:
        amount = event_field(event, "amount")
        if not isinstance(amount, int) or isinstance(amount, bool):
            return False
    if spec.requires_new_counterparty:
        first_seen = event_field(event, "counterparty.first_seen")
        if first_seen is not None:
            return False
    return True


def compute_feature(
    keyword: str,
    current: NightEvent,
    history: Iterable[NightEvent],
) -> Any:
    """Compute one feature keyword for the current event."""
    spec = FEATURES.get(keyword)
    if spec is None:
        return None

    key_value = event_field(current, spec.key)
    if key_value is None:
        # "If the current event has no value there, the feature is missing."
        return None

    events = list(history)
    if spec.counts_current and all(past.seq != current.seq for past in events):
        events.append(current)

    current_ts = current.ts
    candidates: list[NightEvent] = []
    for past in events:
        if past.type not in spec.kinds:
            continue
        if past.seq == current.seq and not spec.counts_current:
            continue
        if spec.window is not None:
            if not _in_window(past.ts, current_ts, spec.window):
                continue
        elif past.ts >= current_ts and past.seq != current.seq:
            # A "latest earlier event" feature never looks forward.
            continue
        if not _matches_key(spec, past, key_value):
            continue
        if not _feature_passes_filters(spec, past):
            continue
        candidates.append(past)

    kind = spec.kind
    if kind == "count":
        return len(candidates)
    if kind == "distinct":
        values = set()
        for past in candidates:
            v = event_field(past, spec.key_value or "")
            if v is None:
                continue
            values.add((type(v).__name__, v))
        return len(values)
    if kind == "sum":
        total = 0
        for past in candidates:
            amount = event_field(past, "amount")
            if isinstance(amount, int) and not isinstance(amount, bool):
                total += amount
        return total
    if kind == "max":
        amounts = [
            event_field(past, "amount")
            for past in candidates
            if isinstance(event_field(past, "amount"), int)
            and not isinstance(event_field(past, "amount"), bool)
        ]
        if not amounts:
            return None
        return max(amounts)
    if kind == "latest":
        if not candidates:
            return None
        latest = max(candidates, key=lambda e: (e.ts, e.seq))
        value = event_field(latest, spec.key_value or "")
        return value
    if kind == "mins_since":
        if not candidates:
            return None
        latest = max(candidates, key=lambda e: (e.ts, e.seq))
        delta = (current_ts - latest.ts).total_seconds()
        if delta < 0:
            return None
        return int(delta // 60)
    return None


def _dhaka_hour(ts: datetime) -> int:
    """The hour a clock in Dhaka showed (UTC+06:00)."""
    if ts.tzinfo is not None:
        return ts.astimezone(DHAKA_TZ).hour
    return ts.replace(tzinfo=DHAKA_TZ).hour


def compute_builtin_fact(
    keyword: str,
    current: NightEvent,
    balance_before: int | None,
    confirmed_fraud_payees: set[str],
    beneficiary_adds: list[tuple[str, datetime, str | None]],
) -> Any:
    """Compute one of the built-in facts of Rule Language Section 1.5."""
    if keyword == "account.balance":
        if not current.is_money_out:
            return None
        return balance_before
    if keyword == "txn.hour":
        if not current.is_money_out:
            return None
        return _dhaka_hour(current.ts)
    if keyword == "txn.geo_is_home":
        if not current.is_money_out:
            return None
        geo = event_field(current, "geo")
        home = event_field(current, "customer.home_geo")
        if geo is None or home is None:
            return None
        return geo == home
    if keyword == "txn.amount_pct_of_monthly_avg":
        if not current.is_money_out:
            return None
        amount = current.amount
        avg = event_field(current, "customer.avg_monthly_out")
        if amount is None or avg is None:
            return None
        return (amount * 100) // max(1, avg)
    if keyword == "counterparty.is_new":
        if current.type != "TRANSFER":
            return None
        first_seen = event_field(current, "counterparty.first_seen")
        return first_seen is None
    if keyword == "counterparty.first_seen_days":
        if current.type != "TRANSFER":
            return None
        first_seen = event_field(current, "counterparty.first_seen")
        if first_seen is None:
            return None
        try:
            seen_date = datetime.strptime(first_seen, "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None
        current_date = (
            current.ts.astimezone(DHAKA_TZ).date()
            if current.ts.tzinfo is not None
            else current.ts.date()
        )
        return (current_date - seen_date).days
    if keyword == "counterparty.confirmed_fraud":
        if current.type != "TRANSFER":
            return None
        cp_account = event_field(current, "counterparty.account_id")
        if cp_account is None:
            return None
        return cp_account in confirmed_fraud_payees
    if keyword == "counterparty.mins_since_beneficiary_add":
        if current.type != "TRANSFER":
            return None
        cp_account = event_field(current, "counterparty.account_id")
        if cp_account is None:
            return None
        customer_id = event_field(current, "customer.id")
        best: datetime | None = None
        for acct, added_ts, cust in beneficiary_adds:
            if acct != cp_account:
                continue
            if customer_id is not None and cust is not None and cust != customer_id:
                continue
            if added_ts >= current.ts:
                continue
            if best is None or added_ts > best:
                best = added_ts
        if best is None:
            return None
        delta = (current.ts - best).total_seconds()
        if delta < 0:
            return None
        return int(delta // 60)
    return None


def compute_facts(
    current: NightEvent,
    history: list[NightEvent],
    balance_before: int | None,
    confirmed_fraud_payees: set[str],
    beneficiary_adds: list[tuple[str, datetime, str | None]],
    wanted: list[str],
    include_event_fields: bool = True,
) -> dict[str, Any]:
    """Compute every fact in `wanted` for the current event.

    `wanted` is the set of facts read by the enabled rules of the live
    ruleset: "Do not echo event.* fields, disabled rules' facts, or features
    no rule reads."

    `include_event_fields` controls whether the `event.*` fields are part of
    the result. The rules read them, but the response never echoes them, so
    the engine computes them with the field on and the response strips it.
    """
    facts: dict[str, Any] = {}
    for keyword in wanted:
        # "Do not echo event.* fields" - the current event's own fields are
        # read by the rule, never echoed back in the facts object.
        if not include_event_fields and keyword.startswith("event."):
            continue
        if keyword in FEATURES:
            facts[keyword] = compute_feature(keyword, current, history)
        elif keyword in BUILTIN_FACTS:
            facts[keyword] = compute_builtin_fact(
                keyword,
                current,
                balance_before,
                confirmed_fraud_payees,
                beneficiary_adds,
            )
        elif keyword in EVENT_FIELDS:
            facts[keyword] = event_field(current, keyword[len("event."):])
        else:
            facts[keyword] = None
    return facts

"""Turn a raw JSON payload into an event, with the bank's error codes.

Problem Statement Section 8.4 grades the status and the code:

- 400 MISSING_FIELD: a required field is absent, or present with the value null.
- 400 INVALID_FIELD: a field has the wrong type or an impossible value:
  a non-integer or non-positive amount, an unknown rail, a malformed
  timestamp, and so on.

Pydantic cannot tell those two apart on its own, so the raw payload is
checked before it is parsed.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .events import EVENT_TYPES, NightEvent

#: The fields every event carries.
ENVELOPE_FIELDS = ("session_id", "seq", "type", "ts", "received_at")

#: The fields each event type carries besides the envelope.
TYPE_FIELDS: dict[str, tuple[str, ...]] = {
    "ANALYST_VERDICT": ("ref_seq", "verdict"),
    "BENEFICIARY_ADD": ("customer", "beneficiary"),
    "BILL_PAY": ("customer", "account_id", "amount", "biller_category"),
    "CARD_TXN": (
        "customer",
        "account_id",
        "amount",
        "card_id",
        "merchant",
        "entry_mode",
    ),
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
    "TRANSFER": (
        "customer",
        "account_id",
        "amount",
        "rail",
        "device_id",
        "geo",
        "counterparty",
    ),
}

#: The enum-valued fields and their allowed values.
ENUMS: dict[str, tuple[str, ...]] = {
    "rail": ("NPSB", "BEFTN", "RTGS", "INTERNAL"),
    "entry_mode": ("ONLINE", "POS"),
    "verdict": ("FRAUD", "LEGIT"),
    "segment": ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
    "age_band": ("18-25", "26-35", "36-45", "46-59", "60+"),
}

#: The fields whose value must be a whole, positive number.
POSITIVE_AMOUNTS = ("amount",)

#: The fields whose value must be a whole number.
WHOLE_NUMBERS = ("seq", "ref_seq", "account_age_days", "last_active_days",
                 "avg_monthly_out", "hold_capacity_per_hour")


class PayloadError(Exception):
    """A payload the bank refuses, with its error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_timestamp(value: Any) -> None:
    if not isinstance(value, str):
        raise PayloadError("INVALID_FIELD")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise PayloadError("INVALID_FIELD") from exc


def _check_enum(path: str, value: Any) -> None:
    allowed = ENUMS.get(path)
    if allowed is None:
        return
    if not isinstance(value, str) or value not in allowed:
        raise PayloadError("INVALID_FIELD")


def _require_key(block: Any, key: str) -> None:
    """A block must carry the key, and the key must have a value."""
    if not isinstance(block, dict):
        return
    if key not in block or block[key] is None:
        raise PayloadError("MISSING_FIELD")


def _require_present(block: Any, key: str) -> None:
    """A block must carry the key, even when its value is null."""
    if not isinstance(block, dict):
        return
    if key not in block:
        raise PayloadError("MISSING_FIELD")


def _walk(node: Any, path: str) -> None:
    """Check the enums and the numbers inside a nested block."""
    if not isinstance(node, dict):
        return
    for key, value in node.items():
        here = f"{path}.{key}" if path else key
        if value is None:
            continue
        if here.startswith("customer."):
            if key in ("segment", "age_band"):
                _check_enum(key, value)
            if key in WHOLE_NUMBERS and not _is_int(value):
                raise PayloadError("INVALID_FIELD")
            continue
        _check_enum(here, value)
        if key in POSITIVE_AMOUNTS:
            if not _is_int(value):
                raise PayloadError("INVALID_FIELD")
            if value <= 0:
                raise PayloadError("INVALID_FIELD")
        if key in WHOLE_NUMBERS and not _is_int(value):
            raise PayloadError("INVALID_FIELD")
        if isinstance(value, dict):
            _walk(value, here)


def parse_event(payload: Any) -> NightEvent:
    """Parse one raw delivery into a `NightEvent`.

    Raises PayloadError with MISSING_FIELD or INVALID_FIELD.
    """
    if not isinstance(payload, dict):
        raise PayloadError("MALFORMED_JSON")

    # The type first: an unknown type is unknown whatever else is wrong.
    event_type = payload.get("type")
    if event_type is None:
        raise PayloadError("MISSING_FIELD")
    if not isinstance(event_type, str) or event_type not in EVENT_TYPES:
        raise PayloadError("UNKNOWN_TYPE")

    # The envelope.
    for field in ENVELOPE_FIELDS:
        if field not in payload or payload[field] is None:
            raise PayloadError("MISSING_FIELD")
    if not isinstance(payload["session_id"], str) or not payload["session_id"]:
        raise PayloadError("INVALID_FIELD")
    if not _is_int(payload["seq"]) or payload["seq"] < 1:
        raise PayloadError("INVALID_FIELD")
    _check_timestamp(payload["ts"])
    _check_timestamp(payload["received_at"])

    # The fields of the type.
    for field in TYPE_FIELDS.get(event_type, ()):
        if field not in payload or payload[field] is None:
            raise PayloadError("MISSING_FIELD")

    if event_type == "LOGIN" and not isinstance(payload.get("success"), bool):
        raise PayloadError("INVALID_FIELD")

    if event_type == "SESSION_START":
        cfg = payload.get("config")
        if not isinstance(cfg, dict):
            raise PayloadError("INVALID_FIELD")
        for ts_key in ("night_start", "night_end"):
            if ts_key not in cfg or cfg[ts_key] is None:
                raise PayloadError("MISSING_FIELD")
            _check_timestamp(cfg[ts_key])
        for int_key in ("hold_capacity_per_hour", "gap_timeout_ms"):
            if int_key not in cfg or cfg[int_key] is None:
                raise PayloadError("MISSING_FIELD")
            if not _is_int(cfg[int_key]) or cfg[int_key] < 0:
                raise PayloadError("INVALID_FIELD")
        accounts = cfg.get("accounts")
        if accounts is not None:
            if not isinstance(accounts, list):
                raise PayloadError("INVALID_FIELD")
            for acc in accounts:
                if not isinstance(acc, dict):
                    raise PayloadError("INVALID_FIELD")
                for req_k in ("account_id", "customer_id", "balance"):
                    if req_k not in acc or acc[req_k] is None:
                        raise PayloadError("MISSING_FIELD")
                if not isinstance(acc["account_id"], str) or not isinstance(
                    acc["customer_id"], str
                ):
                    raise PayloadError("INVALID_FIELD")
                if not _is_int(acc["balance"]):
                    raise PayloadError("INVALID_FIELD")

    # The values inside the blocks and the enums.
    _walk(payload, "")

    # The nested blocks that must have their own keys.
    _require_key(payload.get("counterparty"), "account_id")
    _require_present(payload.get("counterparty"), "first_seen")
    _require_key(payload.get("merchant"), "id")
    _require_key(payload.get("beneficiary"), "account_id")
    _require_key(payload.get("customer"), "id")

    try:
        return NightEvent.model_validate(payload)
    except Exception as exc:
        raise PayloadError("INVALID_FIELD") from exc

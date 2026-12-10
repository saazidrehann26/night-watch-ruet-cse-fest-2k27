"""Request-side schemas: the event envelope and every block a delivery can carry.

The grader sends a flat JSON object per event. Unknown fields are allowed and
ignored (Problem Statement Section 7.1), so the models stay permissive on the
way in and are validated explicitly by the pipeline.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Decision = Literal["APPROVE", "HOLD", "DECLINE", "ACK"]

ReasonCode = Literal[
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
    "ACCOUNT_FROZEN",
    "INSUFFICIENT_FUNDS",
    "HOLD_CAPACITY_EXCEEDED",
]

Rail = Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
EntryMode = Literal["ONLINE", "POS"]
Verdict = Literal["FRAUD", "LEGIT"]
Segment = Literal["STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"]
AgeBand = Literal["18-25", "26-35", "36-45", "46-59", "60+"]

EVENT_TYPES = (
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
)

# Money-in events are always credited; every other amount-bearing event is a
# money-out event (Problem Statement Section 10.1).
MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset(
    {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
)


class _Base(BaseModel):
    # Extra keys are ignored rather than rejected: "Fields that are not listed
    # in this document may appear on any event. Ignore them."
    model_config = ConfigDict(extra="ignore")


class Customer(_Base):
    id: str
    segment: Segment | None = None
    age_band: AgeBand | None = None
    account_age_days: int | None = None
    last_active_days: int | None = None
    avg_monthly_out: int | None = None
    home_geo: str | None = None


class Counterparty(_Base):
    account_id: str
    bank: str | None = None
    name: str | None = None
    # "The key itself is required" even when the value is null.
    first_seen: str | None = None


class Beneficiary(_Base):
    account_id: str
    bank: str | None = None
    name: str | None = None


class Merchant(_Base):
    id: str
    category: str | None = None
    country: str | None = None


class AccountConfig(_Base):
    account_id: str
    customer_id: str
    balance: int


class RuleDefault(_Base):
    decision: Decision
    reason: ReasonCode


class RuleSpec(_Base):
    id: str
    priority: int
    enabled: bool
    text: str


class Ruleset(_Base):
    version: str
    default: RuleDefault
    rules: list[RuleSpec] = Field(default_factory=list)


class SessionConfig(_Base):
    night_start: datetime
    night_end: datetime
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    accounts: list[AccountConfig] = Field(default_factory=list)
    rules: Ruleset | None = None


class NightEvent(_Base):
    """The envelope plus every per-type field, as one permissive model."""

    session_id: str
    seq: int
    type: str
    ts: datetime
    received_at: datetime

    # Per-type blocks.
    customer: Customer | None = None
    account_id: str | None = None
    amount: int | None = None
    rail: Rail | None = None
    device_id: str | None = None
    geo: str | None = None
    memo: str | None = None
    agent_id: str | None = None
    card_id: str | None = None
    merchant: Merchant | None = None
    entry_mode: EntryMode | None = None
    biller_category: str | None = None
    source: str | None = None
    source_country: str | None = None
    success: bool | None = None
    old_device_id: str | None = None
    new_device_id: str | None = None
    method: str | None = None
    beneficiary: Beneficiary | None = None
    counterparty: Counterparty | None = None
    ref_seq: int | None = None
    verdict: Verdict | None = None
    config: SessionConfig | None = None
    rules: Ruleset | None = None

    @property
    def is_money_in(self) -> bool:
        return self.type in MONEY_IN_TYPES

    @property
    def is_money_out(self) -> bool:
        return self.type in MONEY_OUT_TYPES

    @property
    def is_money(self) -> bool:
        return self.is_money_in or self.is_money_out


class EventBatch(BaseModel):
    """A wave of events delivered together."""

    events: list[NightEvent] = Field(default_factory=list)

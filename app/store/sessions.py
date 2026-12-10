"""Session state for one simulated night.

One session is one night. Nothing carries over from one night to another.

The store owns:
- the ordering of the night (events may arrive out of order);
- the responses already given, so a duplicate repeats the first answer;
- the accounts, their balances and their freeze status;
- the holds, and the analyst capacity consumed per hour.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..engine.compiler import CompiledRuleset
from ..engine.pipeline import AccountState
from ..schemas.events import NightEvent
from ..schemas.responses import DecisionResponse


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    ts: datetime
    open: bool = True


@dataclass
class Session:
    session_id: str
    status: str = "started"
    night_start: datetime | None = None
    night_end: datetime | None = None
    hold_capacity_per_hour: int = 0
    gap_timeout_ms: int = 1500

    accounts: dict[str, AccountState] = field(default_factory=dict)
    ruleset: CompiledRuleset | None = None
    rules_version: str | None = None
    rules_compiled: bool = False
    default_decision: str = "APPROVE"
    default_reason: str = "NONE"

    # Responses given, keyed by seq, for idempotency.
    responses: dict[int, DecisionResponse] = field(default_factory=dict)
    # The raw payload of each seq, so a changed payload is PAYLOAD_MISMATCH.
    payloads: dict[int, str] = field(default_factory=dict)
    # The seqs whose ruleset could not be compiled: they answer 422.
    failed_compilations: set[int] = field(default_factory=set)
    # Events already processed, in seq order.
    history: list[NightEvent] = field(default_factory=list)
    # Seqs that arrived but could not be processed yet.
    pending: dict[int, NightEvent] = field(default_factory=dict)
    pending_payloads: dict[int, str] = field(default_factory=dict)
    # The seqs whose delivery is waiting for its turn, so a duplicate of one
    # joins the same wait instead of starting a second one.
    waiting: set[int] = field(default_factory=set)

    # The seq the night has moved past: every seq below it is settled.
    current_seq: int = 0
    # The seq the night expects next.
    next_expected_seq: int = 1

    confirmed_fraud_payees: set[str] = field(default_factory=set)
    beneficiary_adds: list[tuple[str, datetime, str | None]] = field(
        default_factory=list
    )
    holds: dict[int, Hold] = field(default_factory=dict)
    hold_usage_by_hour: dict[str, int] = field(default_factory=dict)

    # Woken when the night moves past a seq, so a waiting out-of-order event
    # can answer as soon as its turn comes.
    condition: threading.Condition = field(
        default_factory=lambda: threading.Condition(threading.RLock())
    )
    # The seq whose gap the night has given up on.
    gap_given_up: int = 0

    def account_for_customer(self, customer_id: str) -> AccountState | None:
        for account in self.accounts.values():
            if account.customer_id == customer_id:
                return account
        return None

    def open_holds(self) -> list[Hold]:
        return [h for h in self.holds.values() if h.open]


class SessionStore:
    """Thread-safe registry of the sessions of every night.

    Nights are isolated: a session_id never sees another night's state.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            return self._sessions.get(session_id)

    def create(self, session_id: str) -> Session:
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = Session(session_id=session_id)
                self._sessions[session_id] = session
            return session

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def all(self) -> list[Session]:
        with self._lock:
            return list(self._sessions.values())

    def lock_for(self, session_id: str) -> threading.RLock:
        """A per-session lock, so one night's events never block another's."""
        with self._lock:
            session = self._sessions.get(session_id)
            if session is None:
                session = self.create(session_id)
            if not hasattr(session, "_lock"):
                object.__setattr__(session, "_lock", threading.RLock())
            return session._lock  # type: ignore[attr-defined]

    def account_summary(self, session: Session) -> list[dict[str, Any]]:
        return [
            {
                "account_id": account.account_id,
                "customer_id": account.customer_id,
                "balance": account.balance,
                "frozen": account.frozen,
                "holds_reserved": sum(account.holds.values()),
            }
            for account in sorted(
                session.accounts.values(), key=lambda a: a.account_id
            )
        ]

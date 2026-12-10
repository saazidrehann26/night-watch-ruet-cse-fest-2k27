"""Response-side schemas matching the Problem Statement Section 8 contract."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .events import Decision, ReasonCode


class Action(BaseModel):
    type: str
    account_id: str


class ErrorResponse(BaseModel):
    error: str


class DecisionResponse(BaseModel):
    """The single JSON object every valid event gets back.

    `balance_after`, `facts` and `explanation` are money-event fields; for other
    events they are omitted so the body matches the reference trace exactly.
    """

    model_config = ConfigDict(extra="ignore")

    decision: Decision
    reason_codes: list[ReasonCode] = Field(default_factory=lambda: ["NONE"])
    matched_rules: list[str] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    balance_after: int | None = None
    facts: dict[str, Any] | None = None
    explanation: str | None = None

    def to_body(self) -> dict[str, Any]:
        """Serialize to the exact wire body (dropping unset optional fields)."""
        return self.model_dump(exclude_none=True)


class HealthResponse(BaseModel):
    status: str = "ok"


class SessionSummary(BaseModel):
    session_id: str
    status: str
    night_start: str | None = None
    night_end: str | None = None
    hold_capacity_per_hour: int | None = None
    gap_timeout_ms: int | None = None
    rules_version: str | None = None
    rules_compiled: bool = False
    accounts: list[dict[str, Any]] = Field(default_factory=list)
    frozen_accounts: list[str] = Field(default_factory=list)
    next_expected_seq: int | None = None
    pending_seqs: list[int] = Field(default_factory=list)
    processed_count: int = 0
    holds_open: int = 0
    hold_usage_by_hour: dict[str, int] = Field(default_factory=dict)
    history: list[dict[str, Any]] = Field(default_factory=list)

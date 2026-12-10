"""The decision pipeline of Problem Statement Section 10.2.

Every valid, new money event goes through these steps in this order. The first
step that produces a response ends the pipeline, except that steps 5-7 always
follow step 4.

1. Money coming in. Credit the amount; respond APPROVE with ["NONE"]. No rules.
2. Frozen account. account_id is frozen: DECLINE with ["ACCOUNT_FROZEN"].
3. Funds. Available balance lower than amount: DECLINE with ["INSUFFICIENT_FUNDS"].
4. Rule engine. Evaluate the live ruleset.
5. Hold capacity. HOLD + capacity used up becomes APPROVE with
   ["HOLD_CAPACITY_EXCEEDED"]; matched_rules does not change.
6. Freeze. DECLINE + a matched DECLINE rule with freeze: true adds the FREEZE
   action and freezes the account.
7. Apply and store. Apply the money effect, set balance_after, store the
   response under its seq.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

DHAKA_TZ = timezone(timedelta(hours=6))

from ..schemas.events import NightEvent
from ..schemas.responses import Action, DecisionResponse
from .compiler import CompiledRuleset
from .facts import compute_facts
from .keywords import BUILTIN_FACTS, FEATURES
from .ruleset import evaluate_condition


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int
    frozen: bool = False
    # Amounts reserved by open holds, keyed by the seq that created them.
    holds: dict[int, int] = field(default_factory=dict)


@dataclass
class PipelineContext:
    """Everything the pipeline needs that is not on the event itself."""

    accounts: dict[str, AccountState]
    history: list[NightEvent]
    ruleset: CompiledRuleset | None
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    beneficiary_adds: list[tuple[str, datetime, str | None]] = field(
        default_factory=list
    )
    hold_capacity_per_hour: int = 0
    hold_usage_by_hour: dict[str, int] = field(default_factory=dict)
    default_decision: str = "APPROVE"
    default_reason: str = "NONE"

    def customer_id_of(self, account_id: str | None) -> str | None:
        if account_id is None:
            return None
        account = self.accounts.get(account_id)
        return account.customer_id if account else None


def dhaka_hour_key(ts: datetime) -> str:
    """The hour bucket a hold consumes capacity from (UTC+06:00)."""
    dhaka_ts = (
        ts.astimezone(DHAKA_TZ) if ts.tzinfo is not None else ts.replace(tzinfo=DHAKA_TZ)
    )
    return dhaka_ts.strftime("%Y-%m-%dT%H")


def build_response(
    decision: str,
    reason_codes: list[str],
    matched_rules: list[str],
    actions: list[Action] | None = None,
    balance_after: int | None = None,
    facts: dict[str, Any] | None = None,
    explanation: str | None = None,
) -> DecisionResponse:
    return DecisionResponse(
        decision=decision,  # type: ignore[arg-type]
        reason_codes=reason_codes,  # type: ignore[arg-type]
        matched_rules=matched_rules,
        actions=actions or [],
        balance_after=balance_after,
        facts=facts,
        explanation=explanation,
    )


def ack_response() -> DecisionResponse:
    """The plain ACK of Problem Statement Section 8."""
    return build_response("ACK", ["NONE"], [])


def _explain(
    decision: str,
    matched_rules: list[str],
    reason_codes: list[str],
    facts: dict[str, Any],
) -> str:
    """A human-readable explanation of the decision."""
    parts: list[str] = []
    if matched_rules:
        rule_part = ", ".join(matched_rules)
        parts.append(f"{decision} by {rule_part}")
    else:
        parts.append(decision)
    if reason_codes and reason_codes != ["NONE"]:
        parts.append(f"({', '.join(reason_codes)})")
    text = " ".join(parts)
    if facts:
        fact_part = ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
        text = f"{text}; facts: {fact_part}."
    else:
        text = f"{text}."
    return text


def _fmt(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def evaluate_rules(
    event: NightEvent,
    ctx: PipelineContext,
) -> tuple[str, list[str], list[str], dict[str, Any], str, bool]:
    """Step 4: run the live ruleset over the event.

    Returns (decision, reason_codes, matched_rules, facts, explanation, freeze).
    """
    ruleset = ctx.ruleset
    if ruleset is None:
        # A failed SESSION_START leaves the night with no rules: every event
        # that reaches the rule engine gets the ruleset's default.
        decision = ctx.default_decision
        reason_codes = [ctx.default_reason]
        return (
            decision,
            reason_codes,
            [],
            {},
            _explain(decision, [], reason_codes, {}),
            False,
        )

    account = ctx.accounts.get(event.account_id or "")
    balance_before = account.balance if account else None

    wanted = ruleset.facts_read
    # The rules read the event's own fields, but the response never echoes
    # them ("Do not echo event.* fields"), so the engine computes them all and
    # the response strips the event fields out.
    all_facts = compute_facts(
        event,
        ctx.history,
        balance_before,
        ctx.confirmed_fraud_payees,
        ctx.beneficiary_adds,
        wanted,
    )
    facts = {
        name: value
        for name, value in all_facts.items()
        if name in FEATURES or name in BUILTIN_FACTS
    }

    matched: list[str] = []
    reason_codes: list[str] = []
    decision: str | None = None
    freeze = False

    for rule in ruleset.enabled_rules:
        if not evaluate_condition(rule.when, all_facts):
            continue
        matched.append(rule.id)
        if rule.then_reason and rule.then_reason != "NONE":
            reason_codes.append(rule.then_reason)
        # The last matching rule sets the decision, unless a stop rule ended
        # the evaluation.
        decision = rule.then_decision
        if rule.then_decision == "DECLINE" and rule.then_freeze:
            freeze = True
        if rule.stop:
            break

    if decision is None:
        decision = ruleset.default_decision
        reason_codes = [ruleset.default_reason]

    if not reason_codes:
        reason_codes = ["NONE"]

    explanation = _explain(decision, matched, reason_codes, facts)
    return decision, reason_codes, matched, facts, explanation, freeze  # type: ignore[return-value]


def run_pipeline(
    event: NightEvent,
    ctx: PipelineContext,
) -> DecisionResponse:
    """Steps 1-7 of the decision pipeline for one money event."""
    account_id = event.account_id or ""
    account = ctx.accounts.get(account_id)
    amount = event.amount or 0

    # Step 1: money coming in.
    if event.is_money_in:
        if account is not None:
            account.balance += amount
        return build_response(
            "APPROVE",
            ["NONE"],
            [],
            balance_after=account.balance if account else None,
            facts={},
            explanation="APPROVE (NONE); money in is always credited.",
        )

    # Step 2: frozen account.
    if account is not None and account.frozen:
        return build_response(
            "DECLINE",
            ["ACCOUNT_FROZEN"],
            [],
            balance_after=account.balance,
            facts={},
            explanation="DECLINE (ACCOUNT_FROZEN); the account is frozen.",
        )

    # Step 3: funds.
    balance_before = account.balance if account else 0
    if balance_before < amount:
        return build_response(
            "DECLINE",
            ["INSUFFICIENT_FUNDS"],
            [],
            balance_after=balance_before,
            facts={},
            explanation=(
                "DECLINE (INSUFFICIENT_FUNDS); the available balance "
                f"{balance_before} is lower than the amount {amount}."
            ),
        )

    # Step 4: the rule engine.
    decision, reason_codes, matched, facts, explanation, freeze = evaluate_rules(
        event, ctx
    )

    # Step 5: hold capacity.
    if decision == "HOLD":
        hour_key = dhaka_hour_key(event.ts)
        used = ctx.hold_usage_by_hour.get(hour_key, 0)
        if used >= ctx.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            explanation = _explain(decision, matched, reason_codes, facts)
        else:
            ctx.hold_usage_by_hour[hour_key] = used + 1

    # Step 6: freeze.
    actions: list[Action] = []
    if decision == "DECLINE" and freeze and account is not None:
        actions.append(Action(type="FREEZE", account_id=account_id))
        account.frozen = True

    # Step 7: apply the money effect.
    balance_after = balance_before
    if account is not None:
        if decision == "APPROVE":
            account.balance -= amount
        elif decision == "HOLD":
            account.balance -= amount
            account.holds[event.seq] = amount
        balance_after = account.balance

    # "An approved INTERNAL transfer credits the receiving A- account
    # immediately. A held one credits it only if an analyst later says LEGIT."
    if (
        event.type == "TRANSFER"
        and event.rail == "INTERNAL"
        and decision == "APPROVE"
        and event.counterparty is not None
    ):
        receiver = ctx.accounts.get(event.counterparty.account_id)
        if receiver is not None:
            receiver.balance += amount

    return build_response(
        decision,
        reason_codes,
        matched,
        actions=actions,
        balance_after=balance_after,
        facts=facts,
        explanation=explanation,
    )

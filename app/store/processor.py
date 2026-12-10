"""Turn one delivered event into one response.

This module implements the parts of Problem Statement Sections 6, 8.4 and 10
that sit above the decision pipeline: validation, ordering, idempotency and
the analyst verdict.
"""

from __future__ import annotations

import json
from typing import Any

from ..engine.compiler import CompiledRuleset
from ..engine.pipeline import (
    AccountState,
    PipelineContext,
    ack_response,
    run_pipeline,
)
from ..engine.ruleset import compile_ruleset
from ..schemas.events import EVENT_TYPES, NightEvent
from ..schemas.responses import DecisionResponse
from .sessions import Session, SessionStore


class EventRejected(Exception):
    """An event the service refuses, with its HTTP status and error code."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"{status} {code}")
        self.status = status
        self.code = code


class CompilationFailed(Exception):
    """A ruleset the bank could not turn into rules (Section 1.8).

    The event still takes its seq's turn, and a duplicate of it gets the
    same 422.
    """


def _canonical_payload(event: NightEvent) -> str:
    """A stable representation of an event, for PAYLOAD_MISMATCH checks."""
    return json.dumps(
        event.model_dump(mode="json", exclude_none=False),
        sort_keys=True,
        separators=(",", ":"),
    )


#: The stored answer of an event whose ruleset could not be compiled.
_COMPILATION_FAILED_RESPONSE = DecisionResponse(
    decision="ACK", reason_codes=["NONE"], matched_rules=[], actions=[]
)


class NightProcessor:
    """Processes the deliveries of one session."""

    def __init__(self, store: SessionStore) -> None:
        self.store = store

    # --- validation ------------------------------------------------------

    def _validate(self, event: NightEvent, session: Session | None) -> None:
        if event.type not in EVENT_TYPES:
            raise EventRejected(400, "UNKNOWN_TYPE")

        if event.type == "SESSION_START":
            if event.config is None:
                raise EventRejected(400, "MISSING_FIELD")
            for account in event.config.accounts:
                if account.balance is None:
                    raise EventRejected(400, "MISSING_FIELD")
            return

        if session is None:
            raise EventRejected(400, "UNKNOWN_SESSION")

        if event.type == "RULES_UPDATE":
            if event.rules is None:
                raise EventRejected(400, "MISSING_FIELD")
            return

        if event.type == "SESSION_END":
            return

        # Money events: the account must belong to the night.
        if event.is_money:
            if event.account_id is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.amount is None:
                raise EventRejected(400, "MISSING_FIELD")
            if not isinstance(event.amount, int) or isinstance(event.amount, bool):
                raise EventRejected(400, "INVALID_FIELD")
            if event.amount <= 0:
                raise EventRejected(400, "INVALID_FIELD")
            if event.account_id not in session.accounts:
                raise EventRejected(400, "UNKNOWN_ACCOUNT")
            if event.type == "TRANSFER":
                if event.rail is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if event.rail not in ("NPSB", "BEFTN", "RTGS", "INTERNAL"):
                    raise EventRejected(400, "INVALID_FIELD")
                if event.counterparty is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if event.counterparty.account_id is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if (
                    event.rail == "INTERNAL"
                    and event.counterparty.account_id not in session.accounts
                ):
                    raise EventRejected(400, "UNKNOWN_ACCOUNT")
            if event.type == "CARD_TXN":
                if event.card_id is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if event.merchant is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if event.entry_mode is None:
                    raise EventRejected(400, "MISSING_FIELD")
                if event.entry_mode not in ("ONLINE", "POS"):
                    raise EventRejected(400, "INVALID_FIELD")
            if event.type == "MFS_CASHOUT" and event.agent_id is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.type == "BILL_PAY" and event.biller_category is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.type == "SALARY_CREDIT" and event.source is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.type == "REMITTANCE_IN" and event.source_country is None:
                raise EventRejected(400, "MISSING_FIELD")
            return

        # Non-money events that carry blocks.
        if event.type == "LOGIN":
            if event.success is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.device_id is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.geo is None:
                raise EventRejected(400, "MISSING_FIELD")
        elif event.type == "SIM_SWAP":
            if event.customer is None:
                raise EventRejected(400, "MISSING_FIELD")
        elif event.type == "DEVICE_CHANGE":
            if event.old_device_id is None or event.new_device_id is None:
                raise EventRejected(400, "MISSING_FIELD")
        elif event.type == "PASSWORD_RESET":
            if event.method is None:
                raise EventRejected(400, "MISSING_FIELD")
        elif event.type == "BENEFICIARY_ADD":
            if event.beneficiary is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.beneficiary.account_id is None:
                raise EventRejected(400, "MISSING_FIELD")
        elif event.type == "ANALYST_VERDICT":
            if event.ref_seq is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.verdict is None:
                raise EventRejected(400, "MISSING_FIELD")
            if event.verdict not in ("FRAUD", "LEGIT"):
                raise EventRejected(400, "INVALID_FIELD")
        return

    # --- rules compilation ------------------------------------------------

    def _compile(self, ruleset: Any) -> CompiledRuleset:
        return compile_ruleset(ruleset)

    # --- the main entry point --------------------------------------------

    def process(self, event: NightEvent) -> tuple[int, dict[str, Any]]:
        """Process one delivery and return (status, body)."""
        session = self.store.get(event.session_id)

        # A duplicate repeats the first answer, exactly.
        if session is not None and event.seq in session.responses:
            if session.payloads.get(event.seq) != _canonical_payload(event):
                raise EventRejected(409, "PAYLOAD_MISMATCH")
            if event.seq in session.failed_compilations:
                return 422, {"error": "COMPILATION_FAILED"}
            return 200, session.responses[event.seq].to_body()

        # The type of the event is checked before the session: an event of a
        # type the bank does not know is unknown whatever the session is.
        if event.type not in EVENT_TYPES:
            raise EventRejected(400, "UNKNOWN_TYPE")

        # The night has moved past this seq without it.
        if session is not None and event.seq < session.next_expected_seq:
            raise EventRejected(409, "STALE_SEQ")

        if event.type != "SESSION_START" and session is None:
            raise EventRejected(400, "UNKNOWN_SESSION")

        self._validate(event, session)

        if event.type == "SESSION_START":
            return self._process_session_start(event)
        assert session is not None
        try:
            return self._process_event(session, event)
        except CompilationFailed:
            # The event still takes its seq's turn, and a duplicate of it gets
            # the same 422 (Rule Language Section 1.8).
            with session.condition:
                session.responses[event.seq] = _COMPILATION_FAILED_RESPONSE
                session.payloads[event.seq] = _canonical_payload(event)
                session.failed_compilations.add(event.seq)
                self._advance(session, event.seq + 1)
                self._drain_pending_locked(session)
            return 422, {"error": "COMPILATION_FAILED"}

    # --- SESSION_START ----------------------------------------------------

    def _process_session_start(
        self, event: NightEvent
    ) -> tuple[int, dict[str, Any]]:
        config = event.config
        assert config is not None
        session = self.store.create(event.session_id)
        session.night_start = config.night_start
        session.night_end = config.night_end
        session.hold_capacity_per_hour = config.hold_capacity_per_hour
        session.gap_timeout_ms = config.gap_timeout_ms
        session.accounts = {
            acc.account_id: AccountState(
                account_id=acc.account_id,
                customer_id=acc.customer_id,
                balance=acc.balance,
            )
            for acc in config.accounts
        }
        session.status = "started"

        if config.rules is not None:
            session.default_decision = config.rules.default.decision
            session.default_reason = config.rules.default.reason
            try:
                session.ruleset = self._compile(config.rules)
                session.rules_version = config.rules.version
                session.rules_compiled = True
            except Exception:
                # A failed SESSION_START leaves the night with its config and
                # accounts but no rules. The event still takes its seq's turn,
                # and a duplicate of it gets the same 422.
                session.ruleset = None
                session.rules_version = config.rules.version
                session.rules_compiled = False
                session.responses[event.seq] = _COMPILATION_FAILED_RESPONSE
                session.payloads[event.seq] = _canonical_payload(event)
                session.failed_compilations.add(event.seq)
                with session.condition:
                    self._advance(session, event.seq + 1)
                    self._drain_pending_locked(session)
                return 422, {"error": "COMPILATION_FAILED"}

        self._record(session, event, ack_response())
        with session.condition:
            self._advance(session, event.seq + 1)
            self._drain_pending_locked(session)
        return 200, ack_response().to_body()

    # --- ordinary events --------------------------------------------------

    def _process_event(
        self, session: Session, event: NightEvent
    ) -> tuple[int, dict[str, Any]]:
        with session.condition:
            expected = session.next_expected_seq
        if event.seq > expected:
            # It arrived before its turn. Wait for the missing predecessor
            # until the gap timeout gives up on it, then answer.
            return self._process_out_of_order(session, event)

        with session.condition:
            if event.seq < session.next_expected_seq:
                raise EventRejected(409, "STALE_SEQ")
            response = self._apply(session, event)
            self._record(session, event, response)
            self._advance(session, event.seq + 1)
            self._drain_pending_locked(session)
            return 200, response.to_body()

    def _advance(self, session: Session, next_seq: int) -> None:
        """Move the night past a seq and wake anyone waiting for it."""
        with session.condition:
            session.next_expected_seq = next_seq
            session.condition.notify_all()

    def _process_out_of_order(
        self, session: Session, event: NightEvent
    ) -> tuple[int, dict[str, Any]]:
        """Answer an event that arrived before its turn.

        The night waits for the missing seq until the gap timeout gives up on
        it. A late copy of a dropped event arrives at least 4 s after its
        slot was given up, so a seq given up on is stale when it turns up.

        A duplicate of an event that is still waiting joins the same wait and
        gets the same answer.
        """
        timeout = max(0, session.gap_timeout_ms) / 1000.0
        canonical = _canonical_payload(event)
        with session.condition:
            if event.seq in session.responses:
                if session.payloads.get(event.seq) != canonical:
                    raise EventRejected(409, "PAYLOAD_MISMATCH")
                if event.seq in session.failed_compilations:
                    return 422, {"error": "COMPILATION_FAILED"}
                return 200, session.responses[event.seq].to_body()
            if event.seq < session.next_expected_seq:
                raise EventRejected(409, "STALE_SEQ")

            if event.seq not in session.waiting:
                session.pending[event.seq] = event
                session.pending_payloads[event.seq] = canonical
                session.waiting.add(event.seq)
            elif session.pending_payloads.get(event.seq) != canonical:
                raise EventRejected(409, "PAYLOAD_MISMATCH")

            # Wait until this seq is answered or skipped past.
            session.condition.wait_for(
                lambda: event.seq in session.responses
                or event.seq < session.next_expected_seq,
                timeout=timeout,
            )

            if (
                event.seq not in session.responses
                and event.seq >= session.next_expected_seq
            ):
                # The gap was given up: skip past the missing seq(s) to the
                # earliest pending seq (at most event.seq) and drain ready ones.
                ready_seqs = [
                    seq for seq in session.pending if seq >= session.next_expected_seq
                ]
                next_available = min(ready_seqs) if ready_seqs else event.seq
                session.gap_given_up = max(session.gap_given_up, next_available - 1)
                session.next_expected_seq = next_available
                self._drain_pending_locked(session)
                session.condition.notify_all()

            if event.seq in session.failed_compilations:
                return 422, {"error": "COMPILATION_FAILED"}
            response = session.responses.get(event.seq)
            if response is None:
                # The event was never processed (it was dropped or given up).
                raise EventRejected(409, "STALE_SEQ")
            return 200, response.to_body()

    def _drain_pending_locked(self, session: Session) -> None:
        """Process the events that were waiting for their turn, in seq order.

        The caller holds the session's condition lock.
        """
        while session.next_expected_seq in session.pending:
            event = session.pending.pop(session.next_expected_seq)
            session.pending_payloads.pop(event.seq, None)
            session.waiting.discard(event.seq)
            try:
                response = self._apply(session, event)
            except CompilationFailed:
                session.responses[event.seq] = _COMPILATION_FAILED_RESPONSE
                session.payloads[event.seq] = _canonical_payload(event)
                session.failed_compilations.add(event.seq)
            else:
                self._record(session, event, response)
            self._advance(session, event.seq + 1)

    def _apply(self, session: Session, event: NightEvent) -> DecisionResponse:
        """Run the event through the night and produce its response."""
        if event.type == "SESSION_END":
            session.status = "ended"
            return ack_response()

        if event.type == "RULES_UPDATE":
            assert event.rules is not None
            try:
                session.ruleset = self._compile(event.rules)
                session.rules_version = event.rules.version
                session.rules_compiled = True
                session.default_decision = event.rules.default.decision
                session.default_reason = event.rules.default.reason
            except Exception:
                # The previous ruleset stays in force. The event still takes
                # its seq's turn and a duplicate of it gets the same 422.
                raise CompilationFailed()
            self._record_history(session, event)
            return ack_response()

        if event.type == "ANALYST_VERDICT":
            self._record_history(session, event)
            self._apply_verdict(session, event)
            return ack_response()

        if event.type in ("LOGIN", "SIM_SWAP", "DEVICE_CHANGE", "PASSWORD_RESET",
                          "BENEFICIARY_ADD"):
            self._record_history(session, event)
            self._record_side_effects(session, event)
            return ack_response()

        if event.type == "SESSION_START":
            return ack_response()

        # A money event goes through the decision pipeline.
        ctx = PipelineContext(
            accounts=session.accounts,
            history=list(session.history),
            ruleset=session.ruleset,
            confirmed_fraud_payees=set(session.confirmed_fraud_payees),
            beneficiary_adds=list(session.beneficiary_adds),
            hold_capacity_per_hour=session.hold_capacity_per_hour,
            hold_usage_by_hour=session.hold_usage_by_hour,
            default_decision=session.default_decision,
            default_reason=session.default_reason,
        )
        response = run_pipeline(event, ctx)
        self._record_history(session, event)
        self._record_side_effects(session, event)
        if response.decision == "HOLD" and event.account_id:
            from .sessions import Hold

            session.holds[event.seq] = Hold(
                seq=event.seq,
                account_id=event.account_id,
                amount=event.amount or 0,
                ts=event.ts,
            )
        return response

    def _record_side_effects(self, session: Session, event: NightEvent) -> None:
        """Track the things a later event may read."""
        if event.type == "BENEFICIARY_ADD" and event.beneficiary is not None:
            customer_id = event.customer.id if event.customer else None
            session.beneficiary_adds.append(
                (event.beneficiary.account_id, event.ts, customer_id)
            )

    def _record_history(self, session: Session, event: NightEvent) -> None:
        session.history.append(event)
        session.history.sort(key=lambda e: e.seq)

    def _record(
        self, session: Session, event: NightEvent, response: DecisionResponse
    ) -> None:
        session.responses[event.seq] = response
        session.payloads[event.seq] = _canonical_payload(event)

    # --- analyst verdicts -------------------------------------------------

    def _apply_verdict(self, session: Session, event: NightEvent) -> None:
        """Apply the money effect of an ANALYST_VERDICT (Section 10.4)."""
        ref_seq = event.ref_seq
        if ref_seq is None:
            return
        # The event the verdict is about: find it in the history.
        target = next((e for e in session.history if e.seq == ref_seq), None)
        if target is None:
            return

        # A FRAUD verdict on a TRANSFER confirms the payee as a fraudster,
        # whatever decision that transfer originally received.
        if (
            event.verdict == "FRAUD"
            and target.type == "TRANSFER"
            and target.counterparty is not None
        ):
            session.confirmed_fraud_payees.add(target.counterparty.account_id)

        prior = session.responses.get(ref_seq)
        if prior is None or prior.decision != "HOLD":
            return
        hold = session.holds.get(ref_seq)
        if hold is None or not hold.open:
            return

        account = session.accounts.get(hold.account_id)
        if account is None:
            return

        if event.verdict == "FRAUD":
            # The reserved amount returns to the sender.
            account.balance += hold.amount
            account.holds.pop(ref_seq, None)
            hold.open = False
        elif event.verdict == "LEGIT":
            # The reservation becomes a final debit.
            account.holds.pop(ref_seq, None)
            hold.open = False
            if (
                target.type == "TRANSFER"
                and target.rail == "INTERNAL"
                and target.counterparty is not None
            ):
                receiver = session.accounts.get(target.counterparty.account_id)
                if receiver is not None:
                    receiver.balance += hold.amount

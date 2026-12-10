"""The bank mechanics of Problem Statement Section 10.

These are the steps of the decision pipeline that the P-03 reference night does
not exercise: frozen accounts, funds, hold capacity, the freeze action and the
analyst verdict.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from app.schemas.events import NightEvent
from app.store.processor import EventRejected, NightProcessor
from app.store.sessions import SessionStore

SESSION = "S-800"


def _processor() -> NightProcessor:
    return NightProcessor(SessionStore())


def _event(payload: dict[str, Any]) -> NightEvent:
    return NightEvent.model_validate(payload)


def _start(
    processor: NightProcessor,
    *,
    balance: int = 80000,
    rules: dict | None = None,
    hold_capacity: int = 5,
    accounts: list[dict] | None = None,
) -> tuple[int, dict[str, Any]]:
    return processor.process(
        _event(
            {
                "session_id": SESSION,
                "seq": 1,
                "type": "SESSION_START",
                "ts": "2026-12-10T22:30:00+06:00",
                "received_at": "2026-12-10T22:30:00+06:00",
                "config": {
                    "night_start": "2026-12-10T22:30:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": hold_capacity,
                    "gap_timeout_ms": 1500,
                    "accounts": accounts
                    or [
                        {
                            "account_id": "A-1",
                            "customer_id": "C-1",
                            "balance": balance,
                        }
                    ],
                    "rules": rules
                    or {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    },
                },
            }
        )
    )


def _transfer(
    seq: int,
    ts: str,
    amount: int,
    *,
    account_id: str = "A-1",
    payee: str = "X-1",
    rail: str = "NPSB",
) -> dict[str, Any]:
    return {
        "session_id": SESSION,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": {"id": "C-1"},
        "account_id": account_id,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": payee,
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
        "amount": amount,
    }


HOLD_RULE = {
    "version": "R-HOLD",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-HOLD",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is 1 Taka or more, hold it for the analysts as a "
                "mule activity, and keep checking the rest."
            ),
        }
    ],
}

DECLINE_FREEZE_RULE = {
    "version": "R-DECLINE",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-DECLINE",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is 1000 Taka or more, decline it as an account "
                "takeover and freeze the account, and don't check any further "
                "rules."
            ),
        }
    ],
}


class TestMoneyIn:
    def test_a_salary_credit_is_always_approved_and_credited(self) -> None:
        processor = _processor()
        _start(processor, balance=80000)
        status, body = processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 2,
                    "type": "SALARY_CREDIT",
                    "ts": "2026-12-10T23:00:00+06:00",
                    "received_at": "2026-12-10T23:00:00+06:00",
                    "customer": {"id": "C-1"},
                    "account_id": "A-1",
                    "amount": 25000,
                    "source": "ACME",
                }
            )
        )
        assert status == 200
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["NONE"]
        assert body["matched_rules"] == []
        assert body["balance_after"] == 105000

    def test_money_in_is_credited_even_into_a_frozen_account(self) -> None:
        processor = _processor()
        _start(processor, rules=DECLINE_FREEZE_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000)))
        _, body = processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "REMITTANCE_IN",
                    "ts": "2026-12-10T23:10:00+06:00",
                    "received_at": "2026-12-10T23:10:00+06:00",
                    "customer": {"id": "C-1"},
                    "account_id": "A-1",
                    "amount": 5000,
                    "source_country": "AE",
                }
            )
        )
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == 85000


class TestFrozenAccount:
    def test_a_frozen_account_declines_its_money_out(self) -> None:
        processor = _processor()
        _start(processor, rules=DECLINE_FREEZE_RULE)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000))
        )
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

        _, body = processor.process(
            _event(_transfer(3, "2026-12-10T23:05:00+06:00", 100))
        )
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["ACCOUNT_FROZEN"]
        assert body["matched_rules"] == []
        assert body["actions"] == []
        assert body["balance_after"] == 80000

    def test_the_freeze_lasts_for_the_rest_of_the_night(self) -> None:
        processor = _processor()
        _start(processor, rules=DECLINE_FREEZE_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000)))
        _, body = processor.process(
            _event(_transfer(3, "2026-12-11T02:00:00+06:00", 100))
        )
        assert body["reason_codes"] == ["ACCOUNT_FROZEN"]


class TestFunds:
    def test_a_transfer_over_the_balance_is_declined(self) -> None:
        processor = _processor()
        _start(processor, balance=1000)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000))
        )
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert body["matched_rules"] == []
        assert body["actions"] == []
        assert body["balance_after"] == 1000

    def test_the_funds_check_runs_before_the_rules(self) -> None:
        processor = _processor()
        _start(processor, balance=1000, rules=HOLD_RULE)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000))
        )
        assert body["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert body["matched_rules"] == []


class TestHoldCapacity:
    def test_a_hold_reserves_the_amount(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000))
        )
        assert body["decision"] == "HOLD"
        assert body["reason_codes"] == ["MULE_ACTIVITY"]
        assert body["balance_after"] == 65000

    def test_the_capacity_of_the_hour_is_used_up(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE, hold_capacity=1)
        _, first = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000))
        )
        assert first["decision"] == "HOLD"

        # The hour's capacity is gone: the next hold becomes an approval.
        _, second = processor.process(
            _event(_transfer(3, "2026-12-10T23:10:00+06:00", 1000))
        )
        assert second["decision"] == "APPROVE"
        assert second["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert second["matched_rules"] == ["R-HOLD"]
        # 80000 - 15000 held - 1000 approved
        assert second["balance_after"] == 64000

    def test_the_capacity_comes_back_in_the_next_hour(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE, hold_capacity=1)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        _, body = processor.process(
            _event(_transfer(3, "2026-12-11T00:10:00+06:00", 1000))
        )
        assert body["decision"] == "HOLD"

    def test_resolving_a_hold_does_not_give_the_capacity_back(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE, hold_capacity=1)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "LEGIT",
                }
            )
        )
        _, body = processor.process(
            _event(_transfer(4, "2026-12-10T23:10:00+06:00", 1000))
        )
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


class TestAnalystVerdict:
    def test_a_fraud_verdict_releases_the_amount(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "FRAUD",
                }
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-1"].balance == 80000

    def test_a_fraud_verdict_marks_the_payee_as_a_fraudster(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "FRAUD",
                }
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert "X-1" in session.confirmed_fraud_payees

    def test_a_legit_verdict_captures_the_amount(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "LEGIT",
                }
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-1"].balance == 65000

    def test_a_verdict_on_a_non_hold_has_no_money_effect(self) -> None:
        processor = _processor()
        _start(processor)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "FRAUD",
                }
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-1"].balance == 65000

    def test_a_repeated_verdict_changes_nothing_more(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        processor.process(_event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000)))
        verdict = {
            "session_id": SESSION,
            "seq": 3,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T23:05:00+06:00",
            "received_at": "2026-12-10T23:05:00+06:00",
            "customer": {"id": "C-1"},
            "ref_seq": 2,
            "verdict": "FRAUD",
        }
        processor.process(_event(verdict))
        processor.process(_event(dict(verdict, seq=4)))
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-1"].balance == 80000


class TestInternalTransfer:
    def test_an_approved_internal_transfer_credits_the_receiver(self) -> None:
        processor = _processor()
        _start(
            processor,
            accounts=[
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ],
        )
        _, body = processor.process(
            _event(
                _transfer(
                    2, "2026-12-10T23:00:00+06:00", 5000, payee="A-2", rail="INTERNAL"
                )
            )
        )
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == 75000
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-2"].balance == 5000

    def test_a_held_internal_transfer_is_not_credited_until_it_is_legit(
        self,
    ) -> None:
        processor = _processor()
        _start(
            processor,
            rules=HOLD_RULE,
            accounts=[
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
                {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
            ],
        )
        processor.process(
            _event(
                _transfer(
                    2, "2026-12-10T23:00:00+06:00", 5000, payee="A-2", rail="INTERNAL"
                )
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.accounts["A-2"].balance == 0

        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "LEGIT",
                }
            )
        )
        assert session.accounts["A-2"].balance == 5000


class TestValidation:
    def test_an_unknown_account_is_rejected(self) -> None:
        processor = _processor()
        _start(processor)
        with pytest.raises(EventRejected) as exc:
            processor.process(
                _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000, account_id="A-X"))
            )
        assert exc.value.code == "UNKNOWN_ACCOUNT"

    def test_a_non_positive_amount_is_rejected(self) -> None:
        processor = _processor()
        _start(processor)
        with pytest.raises(EventRejected) as exc:
            processor.process(
                _event(_transfer(2, "2026-12-10T23:00:00+06:00", 0))
            )
        assert exc.value.code == "INVALID_FIELD"

    def test_an_unknown_rail_is_rejected(self) -> None:
        from app.schemas.validation import PayloadError, parse_event

        payload = _transfer(2, "2026-12-10T23:00:00+06:00", 500)
        payload["rail"] = "CARRIER_PIGEON"
        with pytest.raises(PayloadError) as exc:
            parse_event(payload)
        assert exc.value.code == "INVALID_FIELD"

    def test_an_internal_transfer_to_an_unknown_account_is_rejected(self) -> None:
        processor = _processor()
        _start(processor)
        with pytest.raises(EventRejected) as exc:
            processor.process(
                _event(
                    _transfer(
                        2, "2026-12-10T23:00:00+06:00", 500, payee="A-Z", rail="INTERNAL"
                    )
                )
            )
        assert exc.value.code == "UNKNOWN_ACCOUNT"

    def test_a_rejected_event_is_not_stored(self) -> None:
        processor = _processor()
        _start(processor)
        with pytest.raises(EventRejected):
            processor.process(
                _event(_transfer(2, "2026-12-10T23:00:00+06:00", 0))
            )
        session = processor.store.get(SESSION)
        assert session is not None
        assert 2 not in session.responses
        assert session.next_expected_seq == 2


class TestCompilationFailure:
    BAD_RULES: ClassVar[dict] = {
        "version": "R-BAD",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-BAD",
                "priority": 1,
                "enabled": True,
                "text": "Do something entirely vague.",
            }
        ],
    }

    def test_a_failed_session_start_leaves_the_night_with_no_rules(self) -> None:
        processor = _processor()
        status, body = _start(processor, rules=self.BAD_RULES)
        assert status == 422
        assert body == {"error": "COMPILATION_FAILED"}

        session = processor.store.get(SESSION)
        assert session is not None
        assert session.ruleset is None
        # The night exists with its config and accounts but no rules.
        assert session.accounts["A-1"].balance == 80000

    def test_the_night_continues_after_a_failed_session_start(self) -> None:
        processor = _processor()
        _start(processor, rules=self.BAD_RULES)
        # Every event that reaches the rule engine gets the default.
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 15000))
        )
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["NONE"]
        assert body["balance_after"] == 65000

    def test_a_failed_rules_update_keeps_the_previous_ruleset(self) -> None:
        processor = _processor()
        _start(processor, rules=HOLD_RULE)
        session = processor.store.get(SESSION)
        assert session is not None
        assert session.rules_version == "R-HOLD"

        status, body = processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 2,
                    "type": "RULES_UPDATE",
                    "ts": "2026-12-10T23:00:00+06:00",
                    "received_at": "2026-12-10T23:00:00+06:00",
                    "rules": self.BAD_RULES,
                }
            )
        )
        assert status == 422
        assert body == {"error": "COMPILATION_FAILED"}
        assert session.rules_version == "R-HOLD"
        assert session.ruleset is not None

    def test_failed_session_start_uses_ruleset_default(self) -> None:
        processor = _processor()
        bad_with_hold_default = {
            "version": "R-BAD",
            "default": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"},
            "rules": [
                {
                    "id": "R-BAD",
                    "priority": 1,
                    "enabled": True,
                    "text": "Do something entirely vague.",
                }
            ],
        }
        status, _ = _start(processor, rules=bad_with_hold_default)
        assert status == 422
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000))
        )
        assert body["decision"] == "HOLD"
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]


class TestAuditPipelineAndOutOfOrder:
    def test_fraud_verdict_on_approved_transfer_marks_confirmed_fraud(self) -> None:
        processor = _processor()
        _start(processor)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 5000, payee="X-99"))
        )
        assert body["decision"] == "APPROVE"
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "ANALYST_VERDICT",
                    "ts": "2026-12-10T23:05:00+06:00",
                    "received_at": "2026-12-10T23:05:00+06:00",
                    "customer": {"id": "C-1"},
                    "ref_seq": 2,
                    "verdict": "FRAUD",
                }
            )
        )
        session = processor.store.get(SESSION)
        assert session is not None
        assert "X-99" in session.confirmed_fraud_payees

    def test_gap_timeout_advances_past_dropped_seq_and_answers_waiting_events(
        self,
    ) -> None:
        processor = _processor()
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:30:00+06:00",
                    "received_at": "2026-12-10T22:30:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:30:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5,
                        "gap_timeout_ms": 50,
                        "accounts": [
                            {
                                "account_id": "A-1",
                                "customer_id": "C-1",
                                "balance": 80000,
                            }
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [],
                        },
                    },
                }
            )
        )
        # seq 2 is dropped; seq 3 arrives and waits 50ms, then succeeds.
        status, body = processor.process(
            _event(_transfer(3, "2026-12-10T23:00:00+06:00", 1000))
        )
        assert status == 200
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == 79000

        # Subsequent seq 4 proceeds normally.
        status4, body4 = processor.process(
            _event(_transfer(4, "2026-12-10T23:01:00+06:00", 1000))
        )
        assert status4 == 200
        assert body4["balance_after"] == 78000

        # Late copy of dropped seq 2 is rejected as 409 STALE_SEQ.
        with pytest.raises(EventRejected) as exc:
            processor.process(_event(_transfer(2, "2026-12-10T22:59:00+06:00", 1000)))
        assert exc.value.code == "STALE_SEQ"

    def test_out_of_order_rules_update_compilation_failure_returns_422(self) -> None:
        processor = _processor()
        processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 1,
                    "type": "SESSION_START",
                    "ts": "2026-12-10T22:30:00+06:00",
                    "received_at": "2026-12-10T22:30:00+06:00",
                    "config": {
                        "night_start": "2026-12-10T22:30:00+06:00",
                        "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5,
                        "gap_timeout_ms": 50,
                        "accounts": [
                            {
                                "account_id": "A-1",
                                "customer_id": "C-1",
                                "balance": 80000,
                            }
                        ],
                        "rules": {
                            "version": "R-1",
                            "default": {"decision": "APPROVE", "reason": "NONE"},
                            "rules": [],
                        },
                    },
                }
            )
        )
        status, body = processor.process(
            _event(
                {
                    "session_id": SESSION,
                    "seq": 3,
                    "type": "RULES_UPDATE",
                    "ts": "2026-12-10T23:00:00+06:00",
                    "received_at": "2026-12-10T23:00:00+06:00",
                    "rules": TestCompilationFailure.BAD_RULES,
                }
            )
        )
        assert status == 422
        assert body == {"error": "COMPILATION_FAILED"}

    def test_validation_rejects_bool_balance_gap_timeout_and_non_bool_login_success(
        self,
    ) -> None:
        from app.schemas.validation import PayloadError, parse_event

        bad_login = {
            "session_id": SESSION,
            "seq": 2,
            "type": "LOGIN",
            "ts": "2026-12-10T23:00:00+06:00",
            "received_at": "2026-12-10T23:00:00+06:00",
            "customer": {"id": "C-1"},
            "device_id": "D-1",
            "geo": "Dhaka",
            "success": "true",
        }
        with pytest.raises(PayloadError) as exc:
            parse_event(bad_login)
        assert exc.value.code == "INVALID_FIELD"

        bad_start = {
            "session_id": SESSION,
            "seq": 1,
            "type": "SESSION_START",
            "ts": "2026-12-10T22:30:00+06:00",
            "received_at": "2026-12-10T22:30:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:30:00+06:00",
                "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5,
                "gap_timeout_ms": True,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 1000}
                ],
            },
        }
        with pytest.raises(PayloadError) as exc2:
            parse_event(bad_start)
        assert exc2.value.code == "INVALID_FIELD"

        bad_start["config"]["gap_timeout_ms"] = 1500
        bad_start["config"]["accounts"][0]["balance"] = True
        with pytest.raises(PayloadError) as exc3:
            parse_event(bad_start)
        assert exc3.value.code == "INVALID_FIELD"

    def test_multi_rule_stop_false_uses_last_matching_decision(self) -> None:
        rules = {
            "version": "R-MULTI",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-1",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the amount is 100 Taka or more, hold it for the "
                        "analysts as a mule activity, and keep checking the rest."
                    ),
                },
                {
                    "id": "R-2",
                    "priority": 20,
                    "enabled": True,
                    "text": (
                        "If the amount is 500 Taka or more, decline it as an "
                        "account takeover and freeze the account, and don't check "
                        "any further rules."
                    ),
                },
            ],
        }
        processor = _processor()
        _start(processor, rules=rules)
        _, body = processor.process(
            _event(_transfer(2, "2026-12-10T23:00:00+06:00", 1000))
        )
        assert body["matched_rules"] == ["R-1", "R-2"]
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]
        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]

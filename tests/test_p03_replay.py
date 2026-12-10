"""The full replay of the P-03 night, against the reference trace.

This is the deliverable's headline test: the event sequence of night `P-03`
(session `S-014`) with its out-of-order wave, its mid-night rules update and
its expected responses, exactly as the companion file gives them.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest

from app.store.sessions import SessionStore
from app.store.simulate import simulate

from .conftest import RULES_R2


class TestReferenceReplay:
    """Every delivery of the P-03 night, answered exactly as the trace says."""

    @pytest.fixture(scope="class")
    @staticmethod
    def replay(deliveries: list[dict[str, Any]]) -> dict[str, Any]:
        return simulate(deliveries)

    def test_every_delivery_is_answered(self, replay: dict[str, Any]) -> None:
        assert replay["errors"] == []
        assert len(replay["responses"]) == 7

    def test_every_response_matches_the_reference(self, replay: dict[str, Any]) -> None:
        expected = {
            d["event"]["seq"]: (d["status"], d["body"])
            for d in _reference_deliveries()
        }
        for entry in replay["responses"]:
            want_status, want_body = expected[entry["seq"]]
            assert entry["status"] == want_status
            assert entry["body"] == want_body

    def test_the_non_money_events_are_plain_acks(self, replay: dict[str, Any]) -> None:
        for entry in replay["responses"]:
            if entry["seq"] in (1, 2, 3, 4, 5, 7):
                assert entry["body"] == {
                    "decision": "ACK",
                    "reason_codes": ["NONE"],
                    "matched_rules": [],
                    "actions": [],
                }

    def test_the_transfer_is_held_by_r_ato_03(self, replay: dict[str, Any]) -> None:
        body = next(r["body"] for r in replay["responses"] if r["seq"] == 6)
        assert body["decision"] == "HOLD"
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert body["matched_rules"] == ["R-ATO-03"]
        assert body["actions"] == []
        assert body["balance_after"] == 65000

    def test_the_facts_are_exactly_the_four_the_rules_read(
        self, replay: dict[str, Any]
    ) -> None:
        body = next(r["body"] for r in replay["responses"] if r["seq"] == 6)
        assert body["facts"] == {
            "f.mins_since_sim_swap": 15,
            "counterparty.is_new": True,
            "f.out_count_10m": 0,
            "f.failed_logins_45m": 2,
        }

    def test_the_explanation_names_the_rule_the_reason_and_the_facts(
        self, replay: dict[str, Any]
    ) -> None:
        body = next(r["body"] for r in replay["responses"] if r["seq"] == 6)
        assert body["explanation"] == (
            "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: "
            "f.mins_since_sim_swap=15, counterparty.is_new=true, "
            "f.out_count_10m=0, f.failed_logins_45m=2."
        )

    def test_the_balance_is_the_opening_balance_minus_the_held_amount(
        self, replay: dict[str, Any]
    ) -> None:
        assert replay["summary"]["accounts"] == [
            {
                "account_id": "A-113",
                "customer_id": "C-113",
                "balance": 65000,
                "frozen": False,
                "holds_reserved": 15000,
            }
        ]

    def test_the_summary_counts_the_hold(self, replay: dict[str, Any]) -> None:
        assert replay["summary"]["holds"] == 1
        assert replay["summary"]["declines"] == 0
        assert replay["summary"]["freezes"] == 0
        assert replay["summary"]["held_taka"] == 15000


class TestOutOfOrderWave:
    """The `ooo` wave: seq 4 arrives before seq 3."""

    def test_the_out_of_order_events_are_still_answered_in_seq_order(
        self, processor
    ) -> None:
        by_seq = {d["event"]["seq"]: d["event"] for d in _reference_deliveries()}
        processor.process(_event(by_seq[1]))
        processor.process(_event(by_seq[2]))

        # The wave: seq 4 arrives first and waits for seq 3, which the
        # grader staggers by at most 100 ms.
        results: dict[int, tuple[int, dict]] = {}

        def deliver(seq: int) -> None:
            results[seq] = processor.process(_event(by_seq[seq]))

        wave = threading.Thread(target=deliver, args=(4,))
        wave.start()
        time.sleep(0.05)
        deliver(3)
        wave.join(timeout=5)

        assert results[4][0] == 200
        assert results[4][1]["decision"] == "ACK"
        assert results[3][0] == 200
        assert results[3][1]["decision"] == "ACK"

        # The night is now in order and the transfer is answered correctly.
        processor.process(_event(by_seq[5]))
        status, body = processor.process(_event(by_seq[6]))
        assert status == 200
        assert body["decision"] == "HOLD"
        assert body["facts"]["f.mins_since_sim_swap"] == 15
        assert body["facts"]["f.failed_logins_45m"] == 2

    def test_the_out_of_order_event_waits_for_its_turn(self, processor) -> None:
        """The event that arrives early is answered after the gap is filled."""
        by_seq = {d["event"]["seq"]: d["event"] for d in _reference_deliveries()}
        processor.process(_event(by_seq[1]))
        processor.process(_event(by_seq[2]))

        answered: list[int] = []

        def deliver(seq: int) -> None:
            processor.process(_event(by_seq[seq]))
            answered.append(seq)

        wave = threading.Thread(target=deliver, args=(4,))
        wave.start()
        time.sleep(0.05)
        # seq 4 has not answered yet: it is waiting for its turn.
        assert answered == []
        deliver(3)
        wave.join(timeout=5)
        assert sorted(answered) == [3, 4]

    def test_a_duplicate_of_a_waiting_event_gets_the_same_answer(
        self, processor
    ) -> None:
        """The same seq may reach the service more than once."""
        by_seq = {d["event"]["seq"]: d["event"] for d in _reference_deliveries()}
        processor.process(_event(by_seq[1]))
        processor.process(_event(by_seq[2]))

        answers: dict[int, tuple[int, dict]] = {}

        def deliver(seq: int) -> None:
            answers[seq] = processor.process(_event(by_seq[seq]))

        first = threading.Thread(target=deliver, args=(4,))
        first.start()
        time.sleep(0.05)
        duplicate = threading.Thread(target=deliver, args=(4,))
        duplicate.start()
        time.sleep(0.05)

        processor.process(_event(by_seq[3]))
        first.join(timeout=5)
        duplicate.join(timeout=5)

        assert answers[4][0] == 200
        assert answers[4][1] == {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }
        # The event was processed once, not twice.
        session = processor.store.get("S-014")
        assert session is not None
        assert [e.seq for e in session.history] == [2, 3, 4]

    def test_the_sim_swap_is_counted_from_its_event_time(
        self, processor
    ) -> None:
        """`ts` decides, not `received_at`: the swap is at 23:05."""
        body = _replay_to_the_transfer(processor)
        # 23:05 -> 23:20 is 15 minutes.
        assert body["facts"]["f.mins_since_sim_swap"] == 15

    def test_the_failed_logins_of_the_whole_window_count(
        self, processor
    ) -> None:
        """Both failed logins (22:40 and 23:03) fall in the 45 minutes."""
        body = _replay_to_the_transfer(processor)
        assert body["facts"]["f.failed_logins_45m"] == 2

    def test_the_counterparty_is_new(self, processor) -> None:
        body = _replay_to_the_transfer(processor)
        assert body["facts"]["counterparty.is_new"] is True

    def test_there_was_no_outgoing_payment_in_the_ten_minutes(
        self, processor
    ) -> None:
        body = _replay_to_the_transfer(processor)
        assert body["facts"]["f.out_count_10m"] == 0


class TestRulesUpdate:
    """The mid-night replacement of the ruleset, from R-1 to R-2."""

    def test_the_session_runs_r1_then_r2(self, processor) -> None:
        by_seq = {d["event"]["seq"]: d["event"] for d in _reference_deliveries()}
        processor.process(_event(by_seq[1]))
        session = processor.store.get("S-014")
        assert session is not None
        assert session.rules_version == "R-1"
        assert [r.id for r in session.ruleset.enabled_rules] == ["R-ATO-02"]

        processor.process(_event(by_seq[2]))

        def deliver(seq: int) -> None:
            processor.process(_event(by_seq[seq]))

        wave = threading.Thread(target=deliver, args=(4,))
        wave.start()
        time.sleep(0.05)
        deliver(3)
        wave.join(timeout=5)

        processor.process(_event(by_seq[5]))
        assert session.rules_version == "R-2"
        assert [r.id for r in session.ruleset.enabled_rules] == [
            "R-ATO-02",
            "R-ATO-03",
        ]

    def test_a_new_rule_reads_what_happened_before_the_update(
        self, processor
    ) -> None:
        """R-ATO-03 reads failed logins that arrived before the update."""
        body = _replay_to_the_transfer(processor)
        assert body["facts"]["f.failed_logins_45m"] == 2
        assert body["matched_rules"] == ["R-ATO-03"]


class TestShortCircuit:
    """A matching stop rule ends the evaluation (Rule Language Section 1.2)."""

    def _night(
        self,
        processor,
        amount: int,
        rules: dict,
        *,
        prior_transfer: bool = False,
    ) -> dict[str, Any]:
        """A night with a SIM swap, two failed logins and one transfer."""
        events = [
            {
                "session_id": "S-900",
                "seq": 1,
                "type": "SESSION_START",
                "ts": "2026-12-10T22:30:00+06:00",
                "received_at": "2026-12-10T22:30:00+06:00",
                "config": {
                    "night_start": "2026-12-10T22:30:00+06:00",
                    "night_end": "2026-12-11T04:00:00+06:00",
                    "hold_capacity_per_hour": 5,
                    "gap_timeout_ms": 1500,
                    "accounts": [
                        {
                            "account_id": "A-1",
                            "customer_id": "C-1",
                            "balance": 80000,
                        }
                    ],
                    "rules": rules,
                },
            },
            _login(2, "2026-12-10T23:03:00+06:00"),
            _login(3, "2026-12-10T23:04:00+06:00"),
            {
                "session_id": "S-900",
                "seq": 4,
                "type": "SIM_SWAP",
                "ts": "2026-12-10T23:05:00+06:00",
                "received_at": "2026-12-10T23:05:04+06:00",
                "customer": {"id": "C-1"},
            },
            _transfer(5, "2026-12-10T23:20:00+06:00", amount, "X-1"),
        ]
        if prior_transfer:
            events.insert(
                4,
                _transfer(
                    5, "2026-12-10T23:15:00+06:00", 1000, "X-2"
                ),
            )
            for i, event in enumerate(events):
                event["seq"] = i + 1
        for event in events:
            processor.process(_event(event))
        return processor.process(_event(events[-1]))[1]

    def test_a_big_transfer_is_declined_and_frozen_by_r_ato_02(self) -> None:
        processor = _processor()
        body = self._night(processor, 50000, RULES_R2)
        assert body["decision"] == "DECLINE"
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert body["matched_rules"] == ["R-ATO-02"]
        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert body["balance_after"] == 80000

    def test_r_ato_02_stops_the_evaluation(self) -> None:
        """R-ATO-03 would also match, but R-ATO-02 stops the evaluation."""
        processor = _processor()
        body = self._night(processor, 50000, RULES_R2)
        assert body["matched_rules"] == ["R-ATO-02"]

    def test_a_small_transfer_holds_and_keeps_checking(self) -> None:
        processor = _processor()
        body = self._night(processor, 15000, RULES_R2)
        assert body["decision"] == "HOLD"
        assert body["matched_rules"] == ["R-ATO-03"]
        assert body["actions"] == []
        assert body["balance_after"] == 65000

    def test_a_prior_outgoing_payment_also_triggers_r_ato_02(self) -> None:
        """`f.out_count_10m >= 1` is the second arm of R-ATO-02."""
        processor = _processor()
        body = self._night(processor, 1000, RULES_R2, prior_transfer=True)
        assert body["decision"] == "DECLINE"
        assert body["matched_rules"] == ["R-ATO-02"]
        assert body["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]


class TestFallbacks:
    """The default fallback and disabled rules."""

    def test_no_rule_matches_so_the_default_approves(self) -> None:
        rules = {
            "version": "R-NONE",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-NEVER",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the customer has failed to log in 99 or more times in "
                        "the 45 minutes before this event, decline it as an "
                        "account takeover, and don't check any further rules."
                    ),
                }
            ],
        }
        processor = _processor()
        body = _simple_night(processor, rules, amount=15000)
        assert body["decision"] == "APPROVE"
        assert body["reason_codes"] == ["NONE"]
        assert body["matched_rules"] == []
        assert body["balance_after"] == 65000

    def test_a_disabled_rule_is_skipped(self) -> None:
        rules = {
            "version": "R-OFF",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": False,
                    "text": (
                        "If the amount is 50000 Taka or more, decline it as an "
                        "account takeover, freeze the account, and don't check "
                        "any further rules."
                    ),
                }
            ],
        }
        processor = _processor()
        body = _simple_night(processor, rules, amount=60000)
        assert body["decision"] == "APPROVE"
        assert body["matched_rules"] == []
        assert body["actions"] == []
        assert body["balance_after"] == 20000

    def test_the_facts_of_a_disabled_rule_are_not_echoed(self) -> None:
        rules = {
            "version": "R-OFF",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-ATO-02",
                    "priority": 10,
                    "enabled": False,
                    "text": (
                        "If the amount is 50000 Taka or more, decline it as an "
                        "account takeover, freeze the account, and don't check "
                        "any further rules."
                    ),
                }
            ],
        }
        processor = _processor()
        body = _simple_night(processor, rules, amount=15000)
        # No enabled rule reads event.amount, so no fact is echoed.
        assert body["facts"] == {}


# --- helpers ------------------------------------------------------------------


def _reference_deliveries() -> list[dict[str, Any]]:
    """The deliveries of the P-03 night, read from the companion file."""
    from .conftest import NIGHT_FILE

    with NIGHT_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)["deliveries"]


def _event(payload: dict[str, Any]):
    from app.schemas.events import NightEvent

    return NightEvent.model_validate(payload)


def _processor() -> Any:
    from app.store.processor import NightProcessor

    return NightProcessor(SessionStore())


def _replay_to_the_transfer(processor: Any) -> dict[str, Any]:
    """Replay the P-03 night up to the transfer, and return its body.

    The `ooo` wave is delivered concurrently, the way the grader staggers
    it, so seq 4 really does arrive before seq 3.
    """
    by_seq = {d["event"]["seq"]: d["event"] for d in _reference_deliveries()}
    processor.process(_event(by_seq[1]))
    processor.process(_event(by_seq[2]))

    def deliver(seq: int) -> None:
        processor.process(_event(by_seq[seq]))

    wave = threading.Thread(target=deliver, args=(4,))
    wave.start()
    time.sleep(0.05)
    deliver(3)
    wave.join(timeout=5)

    processor.process(_event(by_seq[5]))
    _, body = processor.process(_event(by_seq[6]))
    return body


def _login(seq: int, ts: str) -> dict[str, Any]:
    return {
        "session_id": "S-900",
        "seq": seq,
        "type": "LOGIN",
        "ts": ts,
        "received_at": ts,
        "customer": {"id": "C-1"},
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": False,
    }


def _transfer(seq: int, ts: str, amount: int, payee: str) -> dict[str, Any]:
    return {
        "session_id": "S-900",
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": {"id": "C-1"},
        "account_id": "A-1",
        "rail": "NPSB",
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


def _simple_night(
    processor: Any, rules: dict, *, amount: int
) -> dict[str, Any]:
    """A night with only a transfer, and the given ruleset."""
    start = {
        "session_id": "S-901",
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:30:00+06:00",
        "received_at": "2026-12-10T22:30:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000}
            ],
            "rules": rules,
        },
    }
    transfer = {
        "session_id": "S-901",
        "seq": 2,
        "type": "TRANSFER",
        "ts": "2026-12-10T23:20:00+06:00",
        "received_at": "2026-12-10T23:20:03+06:00",
        "customer": {"id": "C-1"},
        "account_id": "A-1",
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-1",
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": None,
        },
        "amount": amount,
    }
    processor.process(_event(start))
    return processor.process(_event(transfer))[1]

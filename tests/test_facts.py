"""The facts engine: every fact and feature of the keyword table.

Rule Language Section 1.6 says how a feature is computed; Section 2 says what
each one means.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.engine.facts import compute_facts, compute_feature, event_field
from app.schemas.events import NightEvent

DHAKA = timezone(timedelta(hours=6))


def _ts(hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(2026, 12, 10, hour, minute, second, tzinfo=DHAKA)


def _event(seq: int, event_type: str, ts: datetime, **fields) -> NightEvent:
    payload = {
        "session_id": "S-1",
        "seq": seq,
        "type": event_type,
        "ts": ts.isoformat(),
        "received_at": ts.isoformat(),
    }
    payload.update(fields)
    return NightEvent.model_validate(payload)


def _login(seq: int, ts: datetime, success: bool = False, **fields) -> NightEvent:
    payload = {
        "customer": {"id": "C-1"},
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": success,
    }
    payload.update(fields)
    return _event(seq, "LOGIN", ts, **payload)


def _transfer(seq: int, ts: datetime, amount: int, payee: str = "X-1", **fields):
    payload = {
        "customer": {"id": "C-1", "avg_monthly_out": 30000, "home_geo": "Dhaka"},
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
    payload.update(fields)
    return _event(seq, "TRANSFER", ts, **payload)


class TestWindows:
    """The window of a feature includes both ends (Rule Language 1.6.4)."""

    def test_the_start_of_the_window_counts(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [_transfer(8, _ts(23, 10), 1000)]
        # 23:10 is exactly 10 minutes before 23:20.
        assert compute_feature("f.out_count_10m", current, history) == 1

    def test_just_before_the_window_does_not_count(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [_transfer(8, _ts(23, 9, 59), 1000)]
        assert compute_feature("f.out_count_10m", current, history) == 0

    def test_the_current_event_does_not_count(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = []
        assert compute_feature("f.out_count_10m", current, history) == 0

    def test_the_window_counts_the_earlier_event_only(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [_transfer(8, _ts(23, 15), 1000)]
        assert compute_feature("f.out_count_10m", current, history) == 1


class TestKeys:
    """A past event counts only if it shares the key (Rule Language 1.6.3)."""

    def test_a_past_event_of_another_account_does_not_count(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _event(
                8,
                "TRANSFER",
                _ts(23, 15),
                customer={"id": "C-1"},
                account_id="A-OTHER",
                rail="NPSB",
                counterparty={
                    "account_id": "X-1",
                    "first_seen": None,
                },
                amount=1000,
            )
        ]
        assert compute_feature("f.out_count_10m", current, history) == 0

    def test_a_past_event_without_the_key_never_counts(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _event(
                8,
                "CARD_TXN",
                _ts(23, 15),
                customer={"id": "C-1"},
                account_id="A-1",
                amount=100,
                card_id="CARD-9",
                merchant={"id": "M-1"},
                entry_mode="POS",
            )
        ]
        # The feature keys on card_id, which the current event does not have.
        assert compute_feature("f.card_count_10m", current, history) is None


class TestFeatureKinds:
    def test_mins_since_sim_swap(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [_event(8, "SIM_SWAP", _ts(23, 5), customer={"id": "C-1"})]
        assert compute_feature("f.mins_since_sim_swap", current, history) == 15

    def test_mins_since_sim_swap_rounds_down(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [_event(8, "SIM_SWAP", _ts(23, 4, 30), customer={"id": "C-1"})]
        assert compute_feature("f.mins_since_sim_swap", current, history) == 15

    def test_mins_since_sim_swap_is_missing_without_a_swap(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        assert compute_feature("f.mins_since_sim_swap", current, []) is None

    def test_failed_logins_counts_only_the_failures(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _login(2, _ts(22, 40)),
            _login(3, _ts(23, 3)),
            _login(4, _ts(23, 10), success=True),
        ]
        assert compute_feature("f.failed_logins_45m", current, history) == 2

    def test_distinct_counts_different_values(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000, device_id="D-1")
        history = [
            _login(2, _ts(23, 15), customer={"id": "C-1"}),
            _login(3, _ts(23, 16), customer={"id": "C-2"}),
            _login(4, _ts(23, 17), customer={"id": "C-2"}),
        ]
        assert compute_feature("f.dev_people_60m", current, history) == 2

    def test_sum_adds_the_amounts(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _transfer(2, _ts(23, 15), 500),
            _transfer(3, _ts(23, 16), 700),
        ]
        assert compute_feature("f.out_sum_30m", current, history) == 1200

    def test_max_takes_the_largest(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _transfer(2, _ts(23, 15), 500),
            _transfer(3, _ts(23, 16), 700),
        ]
        assert compute_feature("f.tr_max_60m", current, history) == 700

    def test_max_is_missing_when_nothing_counts(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        assert compute_feature("f.tr_max_60m", current, []) is None

    def test_latest_takes_the_most_recent_value(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        history = [
            _transfer(2, _ts(23, 15), 500, memo="first"),
            _transfer(3, _ts(23, 16), 700, memo="second"),
        ]
        assert compute_feature("f.last_memo", current, history) == "second"

    def test_a_count_is_zero_when_nothing_counts(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        assert compute_feature("f.out_count_10m", current, []) == 0


class TestBuiltInFacts:
    def test_account_balance_is_the_balance_before_the_event(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        facts = compute_facts(current, [], 80000, set(), [], ["account.balance"])
        assert facts["account.balance"] == 80000

    def test_txn_hour_is_the_dhaka_hour(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        facts = compute_facts(current, [], None, set(), [], ["txn.hour"])
        assert facts["txn.hour"] == 23

    def test_geo_is_home(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        facts = compute_facts(current, [], None, set(), [], ["txn.geo_is_home"])
        assert facts["txn.geo_is_home"] is True

    def test_amount_pct_of_monthly_avg(self) -> None:
        current = _transfer(9, _ts(23, 20), 15000)
        facts = compute_facts(
            current, [], None, set(), [], ["txn.amount_pct_of_monthly_avg"]
        )
        # floor(15000 * 100 / 30000)
        assert facts["txn.amount_pct_of_monthly_avg"] == 50

    def test_counterparty_is_new(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        facts = compute_facts(current, [], None, set(), [], ["counterparty.is_new"])
        assert facts["counterparty.is_new"] is True

    def test_counterparty_is_new_is_false_for_a_known_payee(self) -> None:
        current = _event(
            9,
            "TRANSFER",
            _ts(23, 20),
            customer={"id": "C-1"},
            account_id="A-1",
            rail="NPSB",
            counterparty={
                "account_id": "X-1",
                "first_seen": "2026-11-01",
            },
            amount=1000,
        )
        facts = compute_facts(current, [], None, set(), [], ["counterparty.is_new"])
        assert facts["counterparty.is_new"] is False

    def test_counterparty_is_missing_on_a_non_transfer(self) -> None:
        current = _login(9, _ts(23, 20))
        facts = compute_facts(current, [], None, set(), [], ["counterparty.is_new"])
        assert facts["counterparty.is_new"] is None

    def test_confirmed_fraud(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000)
        facts = compute_facts(
            current, [], None, {"X-1"}, [], ["counterparty.confirmed_fraud"]
        )
        assert facts["counterparty.confirmed_fraud"] is True


class TestEventFields:
    def test_an_event_field_is_read_from_the_event(self) -> None:
        current = _transfer(9, _ts(23, 20), 15000)
        assert event_field(current, "event.amount") == 15000
        assert event_field(current, "event.rail") == "NPSB"
        assert event_field(current, "event.customer.id") == "C-1"

    def test_an_absent_field_is_missing(self) -> None:
        current = _login(9, _ts(23, 20))
        assert event_field(current, "event.amount") is None
        assert event_field(current, "event.merchant.category") is None

    def test_an_empty_string_is_present(self) -> None:
        current = _transfer(9, _ts(23, 20), 1000, memo="")
        assert event_field(current, "event.memo") == ""

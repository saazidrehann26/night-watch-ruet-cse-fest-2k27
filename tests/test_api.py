"""The HTTP surface: the endpoints of the API contract."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.routes import store


@pytest.fixture(autouse=True)
def _clear_store() -> None:
    """Every test starts with no nights in memory."""
    store.clear()
    yield
    store.clear()


def _event(seq: int, event_type: str, ts: str, **fields: Any) -> dict[str, Any]:
    payload = {
        "session_id": "S-500",
        "seq": seq,
        "type": event_type,
        "ts": ts,
        "received_at": ts,
    }
    payload.update(fields)
    return payload


def _session_start(seq: int = 1, rules: dict | None = None) -> dict[str, Any]:
    return _event(
        seq,
        "SESSION_START",
        "2026-12-10T22:30:00+06:00",
        config={
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [
                {"account_id": "A-1", "customer_id": "C-1", "balance": 80000}
            ],
            "rules": rules
            or {
                "version": "R-1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    )


class TestHealth:
    def test_health_returns_ok(self, client: TestClient) -> None:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestDecide:
    def test_a_session_start_is_acked(self, client: TestClient) -> None:
        response = client.post("/decide", json=_session_start())
        assert response.status_code == 200
        assert response.json() == {
            "decision": "ACK",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
        }

    def test_malformed_json_is_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/decide", content=b"{not json", headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 400
        assert response.json() == {"error": "MALFORMED_JSON"}

    def test_a_missing_field_is_rejected(self, client: TestClient) -> None:
        response = client.post("/decide", json={"session_id": "S-500", "seq": 1})
        assert response.status_code == 400
        assert response.json() == {"error": "MISSING_FIELD"}

    def test_an_unknown_type_is_rejected(self, client: TestClient) -> None:
        response = client.post("/decide", json=_event(1, "NOT_A_TYPE", "2026-12-10T22:30:00+06:00"))
        assert response.status_code == 400
        assert response.json() == {"error": "UNKNOWN_TYPE"}

    def test_an_event_without_a_session_is_rejected(self, client: TestClient) -> None:
        response = client.post(
            "/decide",
            json=_event(
                2,
                "LOGIN",
                "2026-12-10T22:30:00+06:00",
                customer={"id": "C-1"},
                device_id="D-1",
                geo="Dhaka",
                success=False,
            ),
        )
        assert response.status_code == 400
        assert response.json() == {"error": "UNKNOWN_SESSION"}

    def test_a_duplicate_repeats_the_first_answer(self, client: TestClient) -> None:
        client.post("/decide", json=_session_start())
        login = _event(
            2,
            "LOGIN",
            "2026-12-10T22:40:00+06:00",
            customer={"id": "C-1"},
            device_id="D-1",
            geo="Dhaka",
            success=False,
        )
        first = client.post("/decide", json=login)
        second = client.post("/decide", json=login)
        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json() == first.json()

    def test_a_changed_payload_for_a_known_seq_is_a_mismatch(
        self, client: TestClient
    ) -> None:
        client.post("/decide", json=_session_start())
        base = _event(
            2,
            "LOGIN",
            "2026-12-10T22:40:00+06:00",
            customer={"id": "C-1"},
            device_id="D-1",
            geo="Dhaka",
            success=False,
        )
        client.post("/decide", json=base)
        changed = dict(base, geo="Chattogram")
        response = client.post("/decide", json=changed)
        assert response.status_code == 409
        assert response.json() == {"error": "PAYLOAD_MISMATCH"}


class TestEventsEndpoint:
    def test_a_single_event_is_answered(self, client: TestClient) -> None:
        response = client.post("/events", json=_session_start())
        assert response.status_code == 200
        assert response.json()["decision"] == "ACK"

    def test_a_batch_is_answered_in_order(self, client: TestClient) -> None:
        events = [
            _session_start(),
            _event(
                2,
                "LOGIN",
                "2026-12-10T22:40:00+06:00",
                customer={"id": "C-1"},
                device_id="D-1",
                geo="Dhaka",
                success=False,
            ),
        ]
        response = client.post("/events", json={"events": events})
        assert response.status_code == 200
        body = response.json()
        assert len(body["responses"]) == 2
        assert all(r["decision"] == "ACK" for r in body["responses"])

    def test_the_session_route_takes_the_session_from_the_path(
        self, client: TestClient
    ) -> None:
        response = client.post(
            "/sessions/S-501/events",
            json={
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
                    "rules": {
                        "version": "R-1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [],
                    },
                },
            },
        )
        assert response.status_code == 200
        assert response.json()["decision"] == "ACK"
        assert store.get("S-501") is not None


class TestSessionInspection:
    def test_an_unknown_session_is_not_found(self, client: TestClient) -> None:
        response = client.get("/sessions/NOPE")
        assert response.status_code == 404
        assert response.json() == {"error": "UNKNOWN_SESSION"}

    def test_a_session_shows_its_rules_and_accounts(
        self, client: TestClient
    ) -> None:
        client.post("/decide", json=_session_start())
        response = client.get("/sessions/S-500")
        assert response.status_code == 200
        body = response.json()
        assert body["session_id"] == "S-500"
        assert body["rules_version"] == "R-1"
        assert body["rules_compiled"] is True
        assert body["accounts"] == [
            {
                "account_id": "A-1",
                "customer_id": "C-1",
                "balance": 80000,
                "frozen": False,
                "holds_reserved": 0,
            }
        ]

    def test_a_session_shows_the_history(self, client: TestClient) -> None:
        client.post("/decide", json=_session_start())
        client.post(
            "/decide",
            json=_event(
                2,
                "LOGIN",
                "2026-12-10T22:40:00+06:00",
                customer={"id": "C-1"},
                device_id="D-1",
                geo="Dhaka",
                success=False,
            ),
        )
        body = client.get("/sessions/S-500").json()
        assert [h["seq"] for h in body["history"]] == [2]
        assert body["history"][0]["decision"] == "ACK"

    def test_a_frozen_account_shows_in_the_session(self, client: TestClient) -> None:
        rules = {
            "version": "R-F",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-FREEZE",
                    "priority": 10,
                    "enabled": True,
                    "text": (
                        "If the amount is 1 Taka or more, decline it as an "
                        "account takeover and freeze the account, and don't check "
                        "any further rules."
                    ),
                }
            ],
        }
        client.post("/decide", json=_session_start(rules=rules))
        client.post(
            "/decide",
            json=_event(
                2,
                "TRANSFER",
                "2026-12-10T23:20:00+06:00",
                customer={"id": "C-1"},
                account_id="A-1",
                rail="NPSB",
                device_id="D-1",
                geo="Dhaka",
                counterparty={
                    "account_id": "X-1",
                    "bank": "Eastern Bank",
                    "name": "Payee",
                    "first_seen": None,
                },
                amount=5000,
            ),
        )
        body = client.get("/sessions/S-500").json()
        assert body["frozen_accounts"] == ["A-1"]


class TestRuleTools:
    def test_a_valid_ruleset_validates(self, client: TestClient) -> None:
        from .conftest import RULES_R2

        response = client.post("/rules/validate", json={"rules": RULES_R2})
        assert response.status_code == 200
        body = response.json()
        assert body["valid"] is True
        assert body["version"] == "R-2"
        assert [r["id"] for r in body["rules"]] == ["R-ATO-02", "R-ATO-03"]

    def test_the_compiled_rules_are_shown(self, client: TestClient) -> None:
        from .conftest import EXPECTED_COMPILED_R2, RULES_R2

        response = client.post("/rules/validate", json={"rules": RULES_R2})
        body = response.json()
        compiled = {r["id"]: r["compiled"] for r in body["rules"]}
        for rule_id, expected in EXPECTED_COMPILED_R2.items():
            assert compiled[rule_id] == {"id": rule_id, **expected}

    def test_an_uncompilable_ruleset_is_rejected(self, client: TestClient) -> None:
        rules = {
            "version": "R-BAD",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-BAD",
                    "priority": 1,
                    "enabled": True,
                    "text": "Do something vague with the risk score.",
                }
            ],
        }
        response = client.post("/rules/validate", json={"rules": rules})
        assert response.status_code == 422
        assert "COMPILATION_FAILED" in response.json()["error"]

    def test_a_dry_run_evaluation_returns_the_decision(
        self, client: TestClient
    ) -> None:
        from .conftest import RULES_R2

        event = {
            "session_id": "S-600",
            "seq": 6,
            "type": "TRANSFER",
            "ts": "2026-12-10T23:20:00+06:00",
            "received_at": "2026-12-10T23:20:03+06:00",
            "customer": {"id": "C-1", "avg_monthly_out": 30000},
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
            "amount": 15000,
        }
        history = [
            {
                "session_id": "S-600",
                "seq": 2,
                "type": "LOGIN",
                "ts": "2026-12-10T23:03:00+06:00",
                "received_at": "2026-12-10T23:03:00+06:00",
                "customer": {"id": "C-1"},
                "device_id": "D-1",
                "geo": "Dhaka",
                "success": False,
            },
            {
                "session_id": "S-600",
                "seq": 3,
                "type": "LOGIN",
                "ts": "2026-12-10T23:04:00+06:00",
                "received_at": "2026-12-10T23:04:00+06:00",
                "customer": {"id": "C-1"},
                "device_id": "D-1",
                "geo": "Dhaka",
                "success": False,
            },
            {
                "session_id": "S-600",
                "seq": 4,
                "type": "SIM_SWAP",
                "ts": "2026-12-10T23:05:00+06:00",
                "received_at": "2026-12-10T23:05:04+06:00",
                "customer": {"id": "C-1"},
            },
        ]
        response = client.post(
            "/rules/evaluate",
            json={
                "rules": RULES_R2,
                "event": event,
                "history": history,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 80000}
                ],
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["decision"] == "HOLD"
        assert body["matched_rules"] == ["R-ATO-03"]
        assert body["reason_codes"] == ["ACCOUNT_TAKEOVER"]
        assert body["facts"]["f.mins_since_sim_swap"] == 15
        assert body["facts"]["f.failed_logins_45m"] == 2

    def test_a_dry_run_without_a_ruleset_is_rejected(
        self, client: TestClient
    ) -> None:
        response = client.post("/rules/evaluate", json={"event": {"seq": 1}})
        assert response.status_code == 400
        assert response.json() == {"error": "MISSING_FIELD"}


class TestSimulate:
    def test_the_night_is_replayed(self, client: TestClient) -> None:
        from .conftest import NIGHT_FILE

        with NIGHT_FILE.open(encoding="utf-8") as fh:
            night = json.load(fh)
        response = client.post("/simulate", json=night)
        assert response.status_code == 200
        body = response.json()
        assert len(body["responses"]) == 7
        assert body["errors"] == []

    def test_the_summary_reports_the_saved_taka(self, client: TestClient) -> None:
        from .conftest import NIGHT_FILE

        with NIGHT_FILE.open(encoding="utf-8") as fh:
            night = json.load(fh)
        body = client.post("/simulate", json=night).json()
        summary = body["summary"]
        assert summary["holds"] == 1
        assert summary["declines"] == 0
        assert summary["freezes"] == 0
        assert summary["held_taka"] == 15000
        assert summary["saved_taka"] == 15000

    def test_the_responses_match_the_reference(self, client: TestClient) -> None:
        from .conftest import NIGHT_FILE

        with NIGHT_FILE.open(encoding="utf-8") as fh:
            night = json.load(fh)
        body = client.post("/simulate", json=night).json()
        expected = {
            d["event"]["seq"]: d["body"] for d in night["deliveries"]
        }
        for entry in body["responses"]:
            assert entry["body"] == expected[entry["seq"]]

    def test_a_simulated_night_does_not_touch_the_live_store(
        self, client: TestClient
    ) -> None:
        from .conftest import NIGHT_FILE

        with NIGHT_FILE.open(encoding="utf-8") as fh:
            night = json.load(fh)
        client.post("/simulate", json=night)
        # The simulation runs in its own store; the live one is untouched.
        assert store.get("S-014") is None

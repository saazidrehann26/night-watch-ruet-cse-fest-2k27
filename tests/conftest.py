"""Shared fixtures: the P-03 night, the rulesets and a client for the API."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api.routes import create_app
from app.schemas.events import NightEvent
from app.store.processor import NightProcessor
from app.store.sessions import SessionStore

NIGHT_FILE = ROOT / "Night_Watch_Night_0.json"

# --- the rulesets of the P-03 night -----------------------------------------

RULES_R1 = {
    "version": "R-1",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the customer's SIM was swapped 60 minutes ago or less, and it's "
                "a transfer to a payee they have never paid before, and on top of "
                "both of those either the amount is 50000 Taka or more or the "
                "account has already sent 1 or more outgoing payments (transfers, "
                "MFS cash-outs, card payments or bill payments) in the 10 minutes "
                "before this one, then decline it as an account takeover, freeze "
                "the account, and don't check any further rules."
            ),
        }
    ],
}

RULES_R2 = {
    "version": "R-2",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-ATO-02",
            "priority": 10,
            "enabled": True,
            "text": (
                "Decline it as an account takeover and freeze the account when "
                "three things come together: the customer's latest SIM swap was "
                "60 minutes ago or less, it's a transfer to a payee this customer "
                "has never paid before, and either the amount is at least 50000 "
                "Taka or this account already made at least 1 outgoing payment (a "
                "transfer, MFS cash-out, card payment or bill payment) in the 10 "
                "minutes before this one. Once that matches, don't check any "
                "further rules."
            ),
        },
        {
            "id": "R-ATO-03",
            "priority": 20,
            "enabled": True,
            "text": (
                "If the customer has failed to log in 2 or more times in the 45 "
                "minutes before this event, and their SIM was swapped 60 minutes "
                "ago or less, hold it for the analysts as an account takeover, "
                "and keep checking the rest."
            ),
        },
    ],
}

#: The compiled form of R-2, exactly as Rule Language Section 1.7 gives it.
EXPECTED_COMPILED_R2 = {
    "R-ATO-02": {
        "when": {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {
                    "any": [
                        {"fact": "event.amount", "op": "gte", "value": 50000},
                        {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                    ]
                },
            ]
        },
        "then": {
            "decision": "DECLINE",
            "reason": "ACCOUNT_TAKEOVER",
            "freeze": True,
        },
        "stop": True,
    },
    "R-ATO-03": {
        "when": {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        },
        "then": {
            "decision": "HOLD",
            "reason": "ACCOUNT_TAKEOVER",
            "freeze": False,
        },
        "stop": False,
    },
}


@pytest.fixture(scope="session")
def night() -> dict[str, Any]:
    """The P-03 night, exactly as the companion file gives it."""
    with NIGHT_FILE.open(encoding="utf-8") as fh:
        return json.load(fh)


@pytest.fixture(scope="session")
def deliveries(night: dict[str, Any]) -> list[dict[str, Any]]:
    return night["deliveries"]


@pytest.fixture()
def store() -> SessionStore:
    return SessionStore()


@pytest.fixture()
def processor(store: SessionStore) -> NightProcessor:
    return NightProcessor(store)


@pytest.fixture()
def client() -> TestClient:
    return TestClient(create_app())


@pytest.fixture()
def p03_events(deliveries: list[dict[str, Any]]) -> list[NightEvent]:
    return [NightEvent.model_validate(d["event"]) for d in deliveries]

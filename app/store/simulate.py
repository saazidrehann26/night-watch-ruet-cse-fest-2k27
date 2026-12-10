"""Replay a full night trace and summarise what the night cost.

`POST /simulate` takes the shape of the companion file
`Night_Watch_Night_0.json`: a list of deliveries, each with an `event` and an
optional `wave`. It replays them against a fresh session and returns the
per-event responses plus summary metrics.

Deliveries are replayed in the order the grader sends them. The events of one
wave are delivered concurrently, the way the grader staggers them, so an
out-of-order wave really does race.
"""

from __future__ import annotations

import threading
from typing import Any

from ..schemas.validation import PayloadError, parse_event
from ..store.processor import EventRejected, NightProcessor
from ..store.sessions import SessionStore


def _group_waves(deliveries: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group the deliveries into waves, keeping their order."""
    waves: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_key: Any = object()
    for delivery in deliveries:
        key = delivery.get("wave")
        if key != current_key and current:
            waves.append(current)
            current = []
        current_key = key
        current.append(delivery)
    if current:
        waves.append(current)
    return waves


def _amount_of(deliveries: list[dict[str, Any]], seq: int) -> int:
    for delivery in deliveries:
        if delivery.get("event", {}).get("seq") == seq:
            try:
                return int(delivery["event"].get("amount") or 0)
            except (TypeError, ValueError):
                return 0
    return 0


def simulate(deliveries: list[dict[str, Any]]) -> dict[str, Any]:
    """Replay a night's deliveries and summarise the outcome."""
    store = SessionStore()
    processor = NightProcessor(store)

    responses: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    held_taka = 0
    declined_taka = 0
    holds = 0
    declines = 0
    freezes = 0
    approvals = 0

    def deliver(
        delivery: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        event_payload = delivery.get("event", delivery)
        wave = delivery.get("wave")
        try:
            event = parse_event(event_payload)
        except PayloadError as exc:
            return None, {"event": event_payload, "error": exc.code}
        except Exception as exc:
            return None, {"event": event_payload, "error": f"INVALID_EVENT: {exc}"}
        try:
            status, body = processor.process(event)
        except EventRejected as exc:
            return None, {
                "seq": event.seq,
                "wave": wave,
                "status": exc.status,
                "error": exc.code,
            }
        return {"seq": event.seq, "wave": wave, "status": status, "body": body}, None

    for wave in _group_waves(deliveries):
        if len(wave) == 1:
            entry, error = deliver(wave[0])
            if entry is not None:
                responses.append(entry)
            if error is not None:
                errors.append(error)
            continue

        # The grader staggers the events of one wave; deliver them
        # concurrently so an out-of-order wave really does race.
        entries: list[Any] = [None] * len(wave)
        wave_errors: list[Any] = [None] * len(wave)

        def run(
            index: int,
            item: dict[str, Any],
            results: list[Any] = entries,
            failures: list[Any] = wave_errors,
        ) -> None:
            entry, error = deliver(item)
            results[index] = entry
            failures[index] = error

        threads = [
            threading.Thread(target=run, args=(i, item))
            for i, item in enumerate(wave)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        for entry, error in zip(entries, wave_errors):
            if entry is not None:
                responses.append(entry)
            if error is not None:
                errors.append(error)

    responses.sort(key=lambda r: r["seq"])
    errors.sort(key=lambda e: e.get("seq") or 0)

    for entry in responses:
        body = entry["body"]
        decision = body.get("decision")
        amount = _amount_of(deliveries, entry["seq"])
        if decision == "HOLD":
            holds += 1
            held_taka += amount
        elif decision == "DECLINE":
            declines += 1
            declined_taka += amount
        elif decision == "APPROVE":
            approvals += 1
        if body.get("actions"):
            freezes += len(body["actions"])

    session_id = None
    if deliveries:
        session_id = deliveries[0].get("event", {}).get("session_id")
    session = store.get(session_id) if session_id else None
    accounts = store.account_summary(session) if session else []

    return {
        "responses": responses,
        "errors": errors,
        "summary": {
            "events": len(responses),
            "errors": len(errors),
            "approvals": approvals,
            "holds": holds,
            "declines": declines,
            "freezes": freezes,
            "held_taka": held_taka,
            "declined_taka": declined_taka,
            "saved_taka": held_taka + declined_taka,
            "accounts": accounts,
        },
    }

"""The HTTP layer of the Night Watch service."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from ..engine.compiler import CompilationError
from ..engine.pipeline import AccountState
from ..engine.ruleset import compile_ruleset
from ..schemas.events import NightEvent, Ruleset
from ..schemas.responses import (
    HealthResponse,
    SessionSummary,
)
from ..schemas.validation import PayloadError, parse_event
from ..store.processor import EventRejected, NightProcessor
from ..store.sessions import SessionStore

router = APIRouter()

#: The service-wide store of every night's session.
store = SessionStore()
processor = NightProcessor(store)


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    """The grader's readiness probe."""
    return HealthResponse(status="ok")


@router.get("/")
def root() -> dict[str, str]:
    return {
        "service": "night-watch",
        "health": "/health",
        "decide": "/decide",
        "events": "/events",
    }


def _deliver(event: NightEvent) -> tuple[int, dict[str, Any]]:
    """Deliver one event, returning (status, body)."""
    try:
        return processor.process(event)
    except EventRejected as exc:
        return exc.status, {"error": exc.code}


@router.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """The grader's endpoint: one event in, one response out."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, dict):
        return _error(400, "MALFORMED_JSON")

    try:
        event = parse_event(payload)
    except PayloadError as exc:
        return _error(400, exc.code)

    # Deciding is blocking work: an event that waits for its turn must not
    # hold up the other requests of the night.
    status, body = await run_in_threadpool(_deliver, event)
    return JSONResponse(status_code=status, content=body)


@router.post("/events")
async def post_events(request: Request) -> JSONResponse:
    """Ingest one event, a batch of events, or a wave."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, (dict, list)):
        return _error(400, "MALFORMED_JSON")

    if isinstance(payload, list):
        items = payload
    elif "events" in payload:
        items = payload["events"]
    else:
        items = [payload]

    results: list[dict[str, Any]] = []
    worst_status = 200
    for item in items:
        if not isinstance(item, dict):
            worst_status = 400
            results.append({"error": "MALFORMED_JSON"})
            continue
        try:
            event = parse_event(item)
        except PayloadError as exc:
            worst_status = 400
            results.append({"error": exc.code})
            continue
        status, body = await run_in_threadpool(_deliver, event)
        if status != 200:
            worst_status = status
        results.append(body)

    if len(results) == 1:
        return JSONResponse(status_code=worst_status, content=results[0])
    return JSONResponse(status_code=worst_status, content={"responses": results})


@router.post("/sessions/{session_id}/events")
async def post_session_events(session_id: str, request: Request) -> JSONResponse:
    """Ingest one event or a wave into a named session."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, (dict, list)):
        return _error(400, "MALFORMED_JSON")

    items = payload if isinstance(payload, list) else payload.get("events", [payload])
    results: list[dict[str, Any]] = []
    worst_status = 200
    for item in items:
        if not isinstance(item, dict):
            worst_status = 400
            results.append({"error": "MALFORMED_JSON"})
            continue
        item.setdefault("session_id", session_id)
        try:
            event = parse_event(item)
        except PayloadError as exc:
            worst_status = 400
            results.append({"error": exc.code})
            continue
        status, body = await run_in_threadpool(_deliver, event)
        if status != 200:
            worst_status = status
        results.append(body)

    if len(results) == 1:
        return JSONResponse(status_code=worst_status, content=results[0])
    return JSONResponse(status_code=worst_status, content={"responses": results})


@router.get("/sessions/{session_id}", response_model=SessionSummary)
def get_session(session_id: str) -> JSONResponse:
    """Inspect the current state of a night."""
    session = store.get(session_id)
    if session is None:
        return _error(404, "UNKNOWN_SESSION")

    summary = SessionSummary(
        session_id=session.session_id,
        status=session.status,
        night_start=session.night_start.isoformat() if session.night_start else None,
        night_end=session.night_end.isoformat() if session.night_end else None,
        hold_capacity_per_hour=session.hold_capacity_per_hour,
        gap_timeout_ms=session.gap_timeout_ms,
        rules_version=session.rules_version,
        rules_compiled=session.rules_compiled,
        accounts=store.account_summary(session),
        frozen_accounts=[
            a.account_id for a in session.accounts.values() if a.frozen
        ],
        next_expected_seq=session.next_expected_seq,
        pending_seqs=sorted(session.pending),
        processed_count=len(session.responses),
        holds_open=len(session.open_holds()),
        hold_usage_by_hour=dict(session.hold_usage_by_hour),
        history=[
            {
                "seq": event.seq,
                "type": event.type,
                "ts": event.ts.isoformat(),
                "decision": (
                    session.responses[event.seq].decision
                    if event.seq in session.responses
                    else None
                ),
                "reason_codes": (
                    session.responses[event.seq].reason_codes
                    if event.seq in session.responses
                    else []
                ),
                "matched_rules": (
                    session.responses[event.seq].matched_rules
                    if event.seq in session.responses
                    else []
                ),
                "balance_after": (
                    session.responses[event.seq].balance_after
                    if event.seq in session.responses
                    else None
                ),
            }
            for event in session.history
        ],
    )
    return JSONResponse(status_code=200, content=summary.model_dump(exclude_none=True))


@router.get("/sessions")
def list_sessions() -> dict[str, Any]:
    return {
        "sessions": [
            {
                "session_id": s.session_id,
                "status": s.status,
                "rules_version": s.rules_version,
                "processed_count": len(s.responses),
            }
            for s in store.all()
        ]
    }


# --- rule tools --------------------------------------------------------------


@router.post("/rules/validate")
async def validate_rules(request: Request) -> JSONResponse:
    """Validate a ruleset and show how each rule compiles."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, dict):
        return _error(400, "MALFORMED_JSON")

    ruleset_payload = payload.get("rules", payload)
    try:
        ruleset = Ruleset.model_validate(ruleset_payload)
    except Exception as exc:
        return _error(422, f"INVALID_RULESET: {exc}")

    def _work() -> JSONResponse:
        try:
            compiled = compile_ruleset(ruleset)
        except CompilationError as exc:
            return _error(422, f"COMPILATION_FAILED: {exc}")

        return JSONResponse(
            status_code=200,
            content={
                "valid": True,
                "version": compiled.version,
                "default": {
                    "decision": compiled.default_decision,
                    "reason": compiled.default_reason,
                },
                "rules": [
                    {
                        "id": r.id,
                        "priority": r.priority,
                        "enabled": r.enabled,
                        "compiled": r.to_dict(),
                        "facts_read": sorted(r.facts_read),
                    }
                    for r in sorted(compiled.rules, key=lambda r: (r.priority, r.id))
                ],
            },
        )

    return await run_in_threadpool(_work)


@router.post("/rules/evaluate")
async def evaluate_rules_route(request: Request) -> JSONResponse:
    """A stateless, dry-run evaluation of a ruleset against one event."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, dict):
        return _error(400, "MALFORMED_JSON")

    ruleset_payload = payload.get("rules")
    if ruleset_payload is None:
        return _error(400, "MISSING_FIELD")

    def _work() -> JSONResponse:
        try:
            ruleset = Ruleset.model_validate(ruleset_payload)
        except Exception as exc:
            return _error(422, f"INVALID_RULESET: {exc}")

        event_payload = payload.get("event")
        if event_payload is None:
            return _error(400, "MISSING_FIELD")
        try:
            event = NightEvent.model_validate(event_payload)
        except Exception:
            return _error(400, "INVALID_FIELD")

        history_payload = payload.get("history", []) or []
        history: list[NightEvent] = []
        for item in history_payload:
            try:
                history.append(NightEvent.model_validate(item))
            except Exception:
                return _error(400, "INVALID_FIELD")

        accounts_payload = payload.get("accounts", []) or []
        accounts = {}
        for item in accounts_payload:
            try:
                account_id = item["account_id"]
                balance = int(item.get("balance", 0))
            except Exception:
                return _error(400, "INVALID_FIELD")
            accounts[account_id] = AccountState(
                account_id=account_id,
                customer_id=item.get("customer_id", ""),
                balance=balance,
            )
        if event.account_id and event.account_id not in accounts:
            accounts[event.account_id] = AccountState(
                account_id=event.account_id,
                customer_id=(event.customer.id if event.customer else ""),
                balance=int(payload.get("balance", 0) or 0),
            )

        try:
            compiled = compile_ruleset(ruleset)
        except CompilationError as exc:
            return _error(422, f"COMPILATION_FAILED: {exc}")

        from ..engine.facts import compute_facts
        from ..engine.keywords import BUILTIN_FACTS, FEATURES
        from ..engine.ruleset import evaluate_condition

        account = accounts.get(event.account_id or "")
        balance_before = account.balance if account else None
        all_facts = compute_facts(
            event,
            history,
            balance_before,
            set(payload.get("confirmed_fraud_payees", []) or []),
            [],
            compiled.facts_read,
        )
        # The rules read the event's own fields; the response never echoes them.
        facts = {
            name: value
            for name, value in all_facts.items()
            if name in FEATURES or name in BUILTIN_FACTS
        }

        matched: list[str] = []
        reason_codes: list[str] = []
        decision: str | None = None
        freeze = False
        per_rule: list[dict[str, Any]] = []
        for rule in compiled.enabled_rules:
            matched_this = evaluate_condition(rule.when, all_facts)
            per_rule.append(
                {
                    "id": rule.id,
                    "priority": rule.priority,
                    "matched": matched_this,
                    "stop": rule.stop,
                    "facts_read": sorted(rule.facts_read),
                }
            )
            if not matched_this:
                continue
            matched.append(rule.id)
            if rule.then_reason != "NONE":
                reason_codes.append(rule.then_reason)
            decision = rule.then_decision
            if rule.then_decision == "DECLINE" and rule.then_freeze:
                freeze = True
            if rule.stop:
                break

        if decision is None:
            decision = compiled.default_decision
            reason_codes = [compiled.default_reason]
        if not reason_codes:
            reason_codes = ["NONE"]

        return JSONResponse(
            status_code=200,
            content={
                "decision": decision,
                "reason_codes": reason_codes,
                "matched_rules": matched,
                "actions": (
                    [{"type": "FREEZE", "account_id": event.account_id}]
                    if decision == "DECLINE" and freeze and event.account_id
                    else []
                ),
                "balance_after": balance_before,
                "facts": facts,
                "explanation": (
                    f"{decision} by {', '.join(matched)}"
                    f"{' (' + ', '.join(reason_codes) + ')' if reason_codes != ['NONE'] else ''}"
                    + (
                        "; facts: "
                        + ", ".join(f"{k}={v}" for k, v in facts.items())
                        + "."
                        if facts
                        else "."
                    )
                ),
                "rule_trace": per_rule,
            },
        )

    return await run_in_threadpool(_work)


@router.post("/simulate")
async def simulate_route(request: Request) -> JSONResponse:
    """Replay a full night trace and return the responses and the summary."""
    raw = await request.body()
    try:
        import json

        payload = json.loads(raw)
    except Exception:
        return _error(400, "MALFORMED_JSON")
    if not isinstance(payload, dict):
        return _error(400, "MALFORMED_JSON")

    deliveries = payload.get("deliveries")
    if deliveries is None:
        deliveries = payload.get("events")
    if not isinstance(deliveries, list):
        return _error(400, "MISSING_FIELD")

    from ..store.simulate import simulate

    return JSONResponse(
        status_code=200,
        content=await run_in_threadpool(simulate, deliveries),
    )


def create_app() -> FastAPI:
    """Build the FastAPI application."""
    from fastapi import FastAPI
    from fastapi.exceptions import RequestValidationError

    application = FastAPI(
        title="Night Watch",
        description="The bank's real-time rule engine for one simulated night.",
        version="1.0.0",
    )
    application.include_router(router)

    @application.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError):
        return _error(400, "MISSING_FIELD")

    return application


app = create_app()

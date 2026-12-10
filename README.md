# Night Watch

The bank's real-time rule engine for one simulated night. It ingests the
events of a night, keeps the bank's state for that night, reads the live
ruleset — whose rules arrive as spoken English and can be replaced mid-night —
and returns the one correct response to every event.

Built for the *Night Watch* challenge of RUET CSE Fest 2K27 (BYTE CITY AI
Hackathon, Mission 01).

---

## What it does

- **Ingest** one event, a batch or a wave, and answer each one synchronously.
- **Order** the night itself: events may arrive out of order, twice, late or
  never. The service puts the night back in order and never waits forever for
  a lost event.
- **Compute** the facts and features of the keyword table over the night's
  history, in *event time* (`ts`), not arrival time.
- **Compile** the risk desk's spoken English into an exact rule, and evaluate
  the live ruleset with the desk's short-circuit semantics.
- **Apply** the bank mechanics: balances, holds, analyst capacity, freezes and
  analyst verdicts.

The behaviour is pinned to the reference night `P-03` (session `S-014`), whose
seven deliveries are replayed byte-for-byte by the test suite.

---

## Setup

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

For the test suite as well:

```bash
pip install -r requirements-dev.txt
```

---

## Run

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

`app/main.py` is a thin entrypoint that re-exports the application, so
`uvicorn app.api.routes:app` works just as well.

Then check it is alive:

```bash
curl http://localhost:8000/health
# {"status":"ok"}
```

The service keeps every night in memory, isolated by `session_id`. It is
designed to be deployed as a single instance behind any HTTPS host; the state
of a night is never shared with another night.

---

## Test

```bash
pytest
```

```
123 passed
```

The suite covers:

| Area | What it pins down |
| --- | --- |
| `tests/test_compiler.py` | The two P-03 rulesets compile to exactly the rules of Rule Language §1.7; the condition forms, the operators, the strict types and the 422 path |
| `tests/test_facts.py` | Every feature of the keyword table: the windows (both ends included), the keys, the counts, the sums, the maxima, the "minutes since" features and the built-in facts |
| `tests/test_p03_replay.py` | The whole `P-03` night: the out-of-order wave, the `R-1` → `R-2` update, `f.failed_logins_45m = 2`, `f.mins_since_sim_swap = 15`, `counterparty.is_new = true`, `f.out_count_10m = 0`, the `HOLD` by `R-ATO-03` and `balance_after = 65000`; the short-circuit and the default fallback |
| `tests/test_pipeline.py` | The bank mechanics: money in, frozen accounts, funds, hold capacity, the freeze action, analyst verdicts, internal transfers and the error codes |
| `tests/test_api.py` | Every endpoint, the idempotency of a duplicate, `PAYLOAD_MISMATCH` and the dry-run rule tools |

---

## API

### `GET /health`

```bash
curl http://localhost:8000/health
```

```json
{"status":"ok"}
```

### `POST /decide`

The grader's endpoint: one event in, one response out. Every event type uses
this route; its `type` says which one it is.

```bash
curl -X POST http://localhost:8000/decide \
  -H "Content-Type: application/json" \
  -d '{
    "session_id": "S-014",
    "seq": 6,
    "type": "TRANSFER",
    "ts": "2026-12-10T23:20:00+06:00",
    "received_at": "2026-12-10T23:20:03+06:00",
    "customer": {"id": "C-113", "segment": "SALARIED", "age_band": "26-35",
                 "account_age_days": 1460, "last_active_days": 1,
                 "avg_monthly_out": 30000, "home_geo": "Rajshahi"},
    "account_id": "A-113",
    "rail": "NPSB",
    "device_id": "D-ff02",
    "geo": "Dhaka",
    "counterparty": {"account_id": "X-771", "bank": "Eastern Bank",
                     "name": "Rakib Traders", "first_seen": null},
    "amount": 15000,
    "memo": "invest bonus"
  }'
```

```json
{
  "decision": "HOLD",
  "reason_codes": ["ACCOUNT_TAKEOVER"],
  "matched_rules": ["R-ATO-03"],
  "actions": [],
  "balance_after": 65000,
  "facts": {
    "f.mins_since_sim_swap": 15,
    "counterparty.is_new": true,
    "f.out_count_10m": 0,
    "f.failed_logins_45m": 2
  },
  "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."
}
```

`POST /events` takes the same event, a list of events, or `{"events": [...]}`.
`POST /sessions/{session_id}/events` takes the session from the path.

A non-money event is answered with the plain ACK:

```json
{"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
```

### `GET /sessions/{session_id}`

The current state of a night: its rule version, the accounts and their
balances and freeze status, the open holds, the analyst capacity used per
hour and the recorded history. `404` when the night is unknown.

```bash
curl http://localhost:8000/sessions/S-014
```

### `POST /rules/validate`

Compiles a ruleset and shows the exact rule each text became.

```bash
curl -X POST http://localhost:8000/rules/validate \
  -H "Content-Type: application/json" \
  -d '{"rules": {
        "version": "R-2",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
          {"id": "R-ATO-03", "priority": 20, "enabled": true,
           "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."}
        ]}}'
```

```json
{
  "valid": true,
  "version": "R-2",
  "default": {"decision": "APPROVE", "reason": "NONE"},
  "rules": [
    {
      "id": "R-ATO-03",
      "priority": 20,
      "enabled": true,
      "compiled": {
        "id": "R-ATO-03",
        "when": {
          "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}
          ]
        },
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false},
        "stop": false
      },
      "facts_read": ["f.failed_logins_45m", "f.mins_since_sim_swap"]
    }
  ]
}
```

### `POST /rules/evaluate`

A stateless, dry-run evaluation: a ruleset, one event, and the history to
read, without touching a live night.

```bash
curl -X POST http://localhost:8000/rules/evaluate \
  -H "Content-Type: application/json" \
  -d '{"rules": {...}, "event": {...}, "history": [...],
       "accounts": [{"account_id": "A-113", "customer_id": "C-113", "balance": 80000}]}'
```

It answers with the same `decision`, `reason_codes`, `matched_rules`,
`actions`, `balance_after`, `facts` and `explanation` the live night would
give, plus a `rule_trace` showing each rule and whether it matched.

### `POST /simulate`

Replays a whole night and summarises what it cost. It takes the shape of the
companion file `Night_Watch_Night_0.json`.

```bash
curl -X POST http://localhost:8000/simulate \
  -H "Content-Type: application/json" \
  -d @Night_Watch_Night_0.json
```

```json
{
  "responses": [{"seq": 1, "wave": "seq", "status": 200, "body": {"decision": "ACK", "...": "..."}}],
  "errors": [],
  "summary": {
    "events": 7, "errors": 0, "approvals": 0, "holds": 1, "declines": 0,
    "freezes": 0, "held_taka": 15000, "declined_taka": 0, "saved_taka": 15000,
    "accounts": [{"account_id": "A-113", "customer_id": "C-113",
                  "balance": 65000, "frozen": false, "holds_reserved": 15000}]
  }
}
```

The events of one wave are delivered concurrently, the way the grader
staggers them, so an out-of-order wave really does race.

---

## How it works

```
   delivery
       │
       ▼
 ┌───────────────┐   400 / 409 / 422   ┌──────────────────┐
 │  validate     │ ──────────────────► │  error response  │
 └───────┬───────┘                     └──────────────────┘
         │ valid
         ▼
 ┌───────────────┐   duplicate?        ┌──────────────────┐
 │  order        │ ──────────────────► │  the first       │
 │  the night    │                     │  answer again    │
 └───────┬───────┘                     └──────────────────┘
         │ in seq order
         ▼
 ┌───────────────┐   not a money event ┌──────────────────┐
 │  apply        │ ──────────────────► │  ACK             │
 └───────┬───────┘                     └──────────────────┘
         │ money event
         ▼
 ┌───────────────────────────────────────────────┐
 │  1 money in   2 frozen   3 funds   4 rules     │
 │  5 capacity   6 freeze   7 apply              │
 └───────────────────────────────────────────────┘
```

### The rules are spoken

The desk says each rule in free English, but always with the same conventions.
`app/engine/compiler.py` links the phrases to the keyword table and rebuilds
the exact rule:

```json
{
  "id": "R-ATO-02",
  "when": {
    "all": [
      {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
      {"fact": "counterparty.is_new", "op": "eq", "value": true},
      {"any": [
        {"fact": "event.amount", "op": "gte", "value": 50000},
        {"fact": "f.out_count_10m", "op": "gte", "value": 1}
      ]}
    ]
  },
  "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true},
  "stop": true
}
```

The compiler is deliberately conservative. A phrase it cannot tie to exactly
one keyword, a vague boundary word ("over", "about"), a window the table does
not define, or a text that never says whether to stop: any of these make the
whole ruleset fail to compile, so the service answers `422
COMPILATION_FAILED` rather than guessing.

### The facts are read, not echoed

The rules read the current event's own fields, but the response never echoes
them. The `facts` object of a response carries only the facts and features an
**enabled** rule of the **live** ruleset reads — `event.*` fields excluded,
disabled rules' facts excluded, and features no rule reads excluded.

### The night is put back in order

An event that arrives before its turn waits on a per-session condition variable
until the missing seq arrives, up to the night's `gap_timeout_ms`. The moment
the gap is filled, the night moves on and every waiting event is answered in
seq order. A seq whose gap was given up on is stale, and so is any late copy
of it.

Nights are isolated: every `session_id` has its own accounts, rules, holds and
history, and one night never blocks another.

---

## Layout

```
app/
  schemas/
    events.py       the event envelope and every block a delivery can carry
    responses.py    the response contract of Problem Statement §8
    validation.py   the error codes of §8.4, decided on the raw payload
  engine/
    keywords.py     the keyword table of Rule Language §2
    compiler.py     spoken English -> the exact rule of §1
    ruleset.py      compiling a ruleset, evaluating a condition tree
    facts.py        computing the facts and features over the night's history
    pipeline.py     the decision pipeline of Problem Statement §10.2
  store/
    sessions.py     the state of one night
    processor.py    validation, ordering, idempotency, analyst verdicts
    simulate.py     replaying a whole night trace
  api/
    routes.py       the HTTP surface
  main.py           the ASGI entrypoint
tests/
```

---

## Error responses

| Status | Code | When |
| --- | --- | --- |
| 400 | `MALFORMED_JSON` | The body is not valid JSON, or not a JSON object |
| 400 | `MISSING_FIELD` | A required field is absent, or present with the value null |
| 400 | `INVALID_FIELD` | A field has the wrong type or an impossible value |
| 400 | `UNKNOWN_TYPE` | `type` is not one of the event types |
| 400 | `UNKNOWN_SESSION` | The `session_id` has had no `SESSION_START` |
| 400 | `UNKNOWN_ACCOUNT` | A money event's `account_id` is not in `config.accounts` |
| 409 | `PAYLOAD_MISMATCH` | A seq already held arrives with a different payload |
| 409 | `STALE_SEQ` | An event arrives after the night has moved past its seq |
| 422 | `COMPILATION_FAILED` | A valid `SESSION_START` or `RULES_UPDATE` could not be turned into rules |

An invalid event changes no state, is not stored and does not take its seq's
turn. A `422` is different: it does take its seq's turn, and a duplicate of it
gets the same `422`.

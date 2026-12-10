"""Compile a rule's English text into the exact rule of Rule Language Section 1.

The desk says each rule in free English, but always with the same conventions
(Section 1.7). This module links the phrases to the keyword table and rebuilds
`{id, when, then, stop}`.

The compiler is deliberately conservative: anything it cannot tie to exactly one
keyword makes the whole ruleset fail to compile, so the service answers
422 COMPILATION_FAILED (Rule Language Section 1.8) rather than guessing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .keywords import (
    BUILTIN_FACTS,
    FEATURE_WINDOWS,
    FEATURES,
    WORD_TO_DECISION,
    WORD_TO_REASON,
)


class CompilationError(Exception):
    """Raised when a rule text cannot be turned into an exact rule."""


# --- condition tree ----------------------------------------------------------


@dataclass
class Condition:
    """One node of a compiled condition tree."""

    fact: str | None = None
    op: str | None = None
    value: Any = None
    all: list[Condition] | None = None
    any: list[Condition] | None = None
    not_: Condition | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.all is not None:
            return {"all": [c.to_dict() for c in self.all]}
        if self.any is not None:
            return {"any": [c.to_dict() for c in self.any]}
        if self.not_ is not None:
            return {"not": self.not_.to_dict()}
        return {"fact": self.fact, "op": self.op, "value": self.value}


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: Condition
    then_decision: str
    then_reason: str
    then_freeze: bool
    stop: bool
    # The facts this rule reads, for the response's `facts` object.
    facts_read: set[str] = field(default_factory=set)
    # The same facts, in the order the condition reads them.
    facts_read_order: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "when": self.when.to_dict(),
            "then": {
                "decision": self.then_decision,
                "reason": self.then_reason,
                "freeze": self.then_freeze,
            },
            "stop": self.stop,
        }


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]

    @property
    def enabled_rules(self) -> list[CompiledRule]:
        """Enabled rules in evaluation order: priority ascending, then id."""
        return sorted(
            (r for r in self.rules if r.enabled), key=lambda r: (r.priority, r.id)
        )

    @property
    def facts_read(self) -> list[str]:
        """Every fact read by an enabled rule, in the order they are read.

        The order is the order the enabled rules are evaluated in, and within
        a rule the order its condition reads them in.
        """
        out: list[str] = []
        for rule in self.enabled_rules:
            for fact in rule.facts_read_order:
                if fact not in out:
                    out.append(fact)
        return out


# --- text normalisation ------------------------------------------------------


def _normalize(text: str) -> str:
    """Lower-case, collapse whitespace, normalise the typographic dashes."""
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"').replace("\u00a0", " ")
    text = re.sub(r"\s+", " ", text)
    # Only the prose is lower-cased: a quoted value keeps its case, because
    # "Strings are compared exactly: case-sensitive, no trimming."
    parts = re.split(r'("[^"]*")', text.strip())
    out = []
    for part in parts:
        if part.startswith('"') and part.endswith('"'):
            out.append(part)
        else:
            out.append(part.lower())
    return "".join(out)


# --- phrase tables ------------------------------------------------------------

#: Direct phrase -> keyword table for the features with a fixed meaning.
_FIXED_PHRASES: list[tuple[str, str]] = [
    # failed logins
    (
        r"failed to log in (\d+) or more times in the (\d+) minutes? before",
        "f.failed_logins_{N}m",
    ),
    (
        r"has failed to log in (\d+) or more times in the (\d+) minutes? before",
        "f.failed_logins_{N}m",
    ),
    (
        r"failed logins in the last (\d+) minutes",
        "f.failed_logins_{N}m",
    ),
    # outgoing payments: the four kinds are always said with them
    (
        r"(?:already )?(?:made|sent) (\d+) or more outgoing payments? "
        + r"\(transfers?, mfs cash-?outs?, card payments? or bill payments?\)",
        "f.out_count_{N}m",
    ),
    (
        r"(?:already )?(?:made|sent) at least (\d+) outgoing payments? "
        + r"\(transfers?, mfs cash-?outs?, card payments? or bill payments?\)",
        "f.out_count_{N}m",
    ),
    (
        r"(?:number of |count of )?(?:outgoing )?payments? "
        + r"\(transfers?, mfs cash-?outs?, card payments? or bill payments?\)",
        "f.out_count_{N}m",
    ),
    # SIM swap
    (
        r"(?:latest )?sim swap was (\d+) minutes? ago or less",
        "f.mins_since_sim_swap",
    ),
    (
        r"sim was swapped (\d+) minutes? ago or less",
        "f.mins_since_sim_swap",
    ),
    (
        r"sim was swapped (?:at most |no more than )?(\d+) minutes? ago",
        "f.mins_since_sim_swap",
    ),
    (
        r"sim card was swapped (\d+) minutes? ago or less",
        "f.mins_since_sim_swap",
    ),
    (
        r"minutes? since (?:the )?(?:latest )?sim swap",
        "f.mins_since_sim_swap",
    ),
    # new counterparty
    (
        r"transfer to a payee (?:this customer |the customer |they )?has never paid before",
        "counterparty.is_new",
    ),
    (
        r"transfer to a payee they have never paid before",
        "counterparty.is_new",
    ),
    (
        r"transfer to a payee this customer has never paid before",
        "counterparty.is_new",
    ),
    (
        r"payee (?:this customer |the customer |they )?has never paid before",
        "counterparty.is_new",
    ),
    (
        r"payee they have never paid before",
        "counterparty.is_new",
    ),
    (
        r"whether the payee is new",
        "counterparty.is_new",
    ),
    (
        r"payee is new",
        "counterparty.is_new",
    ),
    # device big transactions
    (
        (
            r"(?:transfers? or mfs cash-?outs?|mfs cash-?outs? or transfers?) "
            r"(?:of|from) the same device "
            r"(?:whose (?:event\.)?amount is |with (?:event\.)?amount )?"
            r"(?:at least )?10000(?: taka)? in the 60 minutes? before"
        ),
        "f.dev_big_60m",
    ),
    # device change / other "minutes since"
    (r"minutes? since (?:the )?device change", "f.mins_since_device_change"),
    (r"minutes? since (?:the )?password reset", "f.mins_since_reset"),
    (r"minutes? since (?:the )?outgoing payment", "f.mins_since_out"),
    (r"minutes? since (?:the )?last outgoing payment", "f.mins_since_out"),
    # geo
    (r"made from (?:the )?(?:customer'?s? )?home (?:city|district|geo|place)",
     "txn.geo_is_home"),
    (r"geo is (?:exactly )?(?:the )?customer'?s? home_geo", "txn.geo_is_home"),
    (r"is in the customer'?s? home (?:city|district)", "txn.geo_is_home"),
    # balance / hour / pct
    (r"available balance", "account.balance"),
    (r"account balance", "account.balance"),
    (r"hour of the day", "txn.hour"),
    (r"percent of (?:the )?(?:customer'?s? )?(?:average )?monthly (?:outgoing|out)",
     "txn.amount_pct_of_monthly_avg"),
    # confirmed fraud
    (r"payee (?:is |was )?(?:already )?confirmed as a fraudster",
     "counterparty.confirmed_fraud"),
    (r"confirmed fraudster payee", "counterparty.confirmed_fraud"),
    # beneficiary add
    (r"minutes? since (?:the )?(?:customer )?added (?:this|the) payee as a beneficiary",
     "counterparty.mins_since_beneficiary_add"),
    (r"minutes? since (?:the )?beneficiary was added",
     "counterparty.mins_since_beneficiary_add"),
]

#: Event field phrase -> keyword.
_EVENT_FIELD_PHRASES: list[tuple[str, str]] = [
    (r"\bthe amount\b", "event.amount"),
    (r"\bamount of (?:the|this) (?:payment|transfer|transaction)\b", "event.amount"),
    (r"\bthe rail\b", "event.rail"),
    (r"\bthe memo\b", "event.memo"),
    (r"\bthe device\b", "event.device_id"),
    (r"\bdevice (?:id|used)\b", "event.device_id"),
    (r"\bthe geo\b", "event.geo"),
    (r"\bthe segment\b", "event.customer.segment"),
    (r"\bthe age band\b", "event.customer.age_band"),
    (r"\bthe home (?:city|district|geo)\b", "event.customer.home_geo"),
    (r"\bthe payee'?s? account\b", "event.counterparty.account_id"),
    (r"\bthe merchant'?s? country\b", "event.merchant.country"),
    (r"\bthe merchant'?s? category\b", "event.merchant.category"),
    (r"\bthe card\b", "event.card_id"),
    (r"\bthe agent\b", "event.agent_id"),
    (r"\bthe biller category\b", "event.biller_category"),
    (r"\bthe entry mode\b", "event.entry_mode"),
    (r"\bthe customer'?s? segment\b", "event.customer.segment"),
    (r"\bthe customer'?s? age band\b", "event.customer.age_band"),
]

#: Boundary phrase -> operator.
_BOUNDARY_OPS: list[tuple[str, str]] = [
    (r"\bor more\b", "gte"),
    (r"\bat least\b", "gte"),
    (r"\bno less than\b", "gte"),
    (r"\bor less\b", "lte"),
    (r"\bno more than\b", "lte"),
    (r"\bat most\b", "lte"),
    (r"\bup to\b", "lte"),
    (r"\bexactly\b", "eq"),
    (r"\bequal to\b", "eq"),
    (r"\bis\b", "eq"),
    (r"\bmore than\b", "gt"),
    (r"\bgreater than\b", "gt"),
    (r"\bless than\b", "lt"),
    (r"\bfewer than\b", "lt"),
]

#: Words that may never appear in a boundary position (Section 1.7).
_VAGUE_BOUNDARY_WORDS = (
    "over", "under", "above", "below", "around", "about", "within", "between",
)


def _split_top_level(text: str, separators: tuple[str, ...]) -> list[str]:
    """Split on the given separator words, ignoring anything inside quotes."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    tokens = _tokenize(text)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == '"':
            current.append(tok)
            i += 1
            while i < len(tokens):
                current.append(tokens[i])
                if tokens[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        if tok in ("(", "["):
            depth += 1
        elif tok in (")", "]"):
            depth -= 1
        if depth == 0 and tok in separators:
            # "or less" / "or more" are boundary phrases, not separators.
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if tok == "or" and nxt in ("less", "more", "null", "equal", "one",
                                       "none", "missing"):
                current.append(tok)
                i += 1
                continue
            if tok == ",":
                if nxt in ("ignoring", "which"):
                    current.append(tok)
                    i += 1
                    continue
                if _in_list_clause(current) and _looks_like_list_continuation(
                    tokens, i + 1
                ):
                    current.append(tok)
                    i += 1
                    continue
            parts.append(_join_tokens(current))
            current = []
            i += 1
            continue
        current.append(tok)
        i += 1
    parts.append(_join_tokens(current))
    return [p.strip() for p in parts if p.strip()]


def _in_list_clause(current: list[str]) -> bool:
    """Return True if `current` tokens are inside an open list comparison."""
    joined = " ".join(current)
    last_op = max(
        joined.rfind("is one of"),
        joined.rfind("is none of"),
        joined.rfind("contains any of these"),
    )
    if last_op == -1:
        return False
    tail = joined[last_op:]
    return " and " not in tail and " or " not in tail


def _looks_like_list_continuation(tokens: list[str], start: int) -> bool:
    """Return True if the tokens at `start` look like another list item."""
    if start >= len(tokens):
        return False
    tok = tokens[start]
    if tok == '"':
        return True
    if tok in ("true", "false"):
        return True
    if re.fullmatch(r"-?\d+", tok):
        return True
    return bool(
        tok == "the"
        and start + 1 < len(tokens)
        and tokens[start + 1] in ("number", "string")
    )


def _tokenize(text: str) -> list[str]:
    """Split into words, keeping quoted strings and parentheses as tokens."""
    tokens: list[str] = []
    buf = ""
    in_quote = False
    for ch in text:
        if ch == '"':
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append('"')
            in_quote = not in_quote
            continue
        if in_quote:
            buf += ch
            continue
        if ch in "(),":
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
            continue
        if ch.isspace():
            if buf:
                tokens.append(buf)
                buf = ""
            continue
        buf += ch
    if buf:
        tokens.append(buf)
    return tokens


def _join_tokens(tokens: list[str]) -> str:
    """Re-assemble tokens into readable text, restoring quoted strings."""
    out: list[str] = []
    buf = ""
    in_quote = False
    for tok in tokens:
        if tok == '"':
            if in_quote:
                out.append('"' + buf + '"')
                buf = ""
                in_quote = False
            else:
                in_quote = True
            continue
        if in_quote:
            buf += tok
            continue
        out.append(tok)
    if buf:
        out.append('"' + buf + '"')
    return " ".join(out)


def _find_quoted(text: str) -> list[str]:
    """All double-quoted values in the text."""
    return re.findall(r'"([^"]*)"', text)


# --- fact resolution ---------------------------------------------------------


def _feature_keyword(template: str, window: int | None) -> str:
    """Expand a parameterised feature template with its window."""
    if window is None:
        raise CompilationError(f"feature {template} needs a window")
    if template in FEATURES:
        return template
    return template.replace("{N}", str(window))


@dataclass
class FactPhrase:
    """A resolved fact phrase: the keyword plus the literal it carries."""

    keyword: str
    # Numeric value the phrase itself carries, e.g. "60 minutes ago or less".
    number: int | None = None


def _resolve_fact_phrase(phrase: str) -> FactPhrase | None:
    """Map one fact phrase onto exactly one keyword of the table."""
    p = phrase.strip().strip(",.")
    if not p:
        return None

    # The fixed phrases first: they carry both the window and the threshold.
    for pattern, keyword in _FIXED_PHRASES:
        m = re.search(pattern, p)
        if m:
            groups = list(m.groups())
            if keyword == "f.failed_logins_{N}m":
                number = int(groups[0])
                window = int(groups[1])
                return FactPhrase(_feature_keyword(keyword, window), number=number)
            if keyword == "f.out_count_{N}m":
                threshold = int(groups[0]) if groups and groups[0] else None
                window_match = re.search(r"(\d+) minutes? before", p)
                if window_match is None:
                    return None
                window = int(window_match.group(1))
                return FactPhrase(
                    _feature_keyword(keyword, window), number=threshold
                )
            number = None
            if keyword == "f.mins_since_sim_swap":
                number = int(groups[0])
            return FactPhrase(keyword, number=number)

    # The remaining parameterised features: the window is all they carry.
    window_match = re.search(r"(\d+) minutes? before", p)
    if window_match:
        window = int(window_match.group(1))
        if window in FEATURE_WINDOWS["f.failed_logins_{N}m"]:
            return FactPhrase(_feature_keyword("f.failed_logins_{N}m", window))
        if window in FEATURE_WINDOWS["f.out_count_{N}m"]:
            return FactPhrase(_feature_keyword("f.out_count_{N}m", window))

    # Event field phrases.
    for pattern, keyword in _EVENT_FIELD_PHRASES:
        if re.search(pattern, p):
            return FactPhrase(keyword)

    # Bare keyword names.
    for keyword in FEATURES:
        if keyword in p:
            return FactPhrase(keyword)
    for keyword in BUILTIN_FACTS:
        if keyword in p:
            return FactPhrase(keyword)

    return None


# --- condition parsing -------------------------------------------------------

_NUMERIC_FACTS = frozenset(
    {
        "event.amount",
        "event.customer.account_age_days",
        "event.customer.last_active_days",
        "event.customer.avg_monthly_out",
        "event.ref_seq",
        "f.agents_90m",
        "f.cp_senders_30m",
        "f.dev_big_60m",
        "f.dev_people_60m",
        "f.payers_60m",
        "f.senders_15m",
        "f.senders_to_cp_60m",
        "f.mins_since_sim_swap",
        "f.mins_since_device_change",
        "f.mins_since_fail",
        "f.mins_since_login",
        "f.mins_since_out",
        "f.mins_since_reset",
        "f.failed_logins_20m",
        "f.failed_logins_30m",
        "f.failed_logins_45m",
        "f.failed_logins_60m",
        "f.out_count_10m",
        "f.out_count_15m",
        "f.out_count_20m",
        "f.out_count_25m",
        "f.out_count_30m",
        "f.out_sum_15m",
        "f.out_sum_30m",
        "f.out_sum_60m",
        "f.out_sum_90m",
        "f.out_sum_30m_inc",
        "f.out_new_sum_90m",
        "f.out_cnt_60m",
        "f.cust_amt_60m",
        "f.card_max_30m",
        "f.card_max_120m",
        "f.cash_max_45m",
        "f.tr_max_60m",
        "f.bills_20m",
        "f.card_30m",
        "f.card_cnt_5m",
        "f.card_count_10m",
        "f.card_txn_15m",
        "f.cash_count_60m",
        "f.cashouts_10m",
        "f.dev_fail_30m",
        "f.devices_60m",
        "f.failed_25m",
        "f.small_card_10m",
        "txn.amount_pct_of_monthly_avg",
        "txn.hour",
        "account.balance",
        "counterparty.first_seen_days",
        "counterparty.mins_since_beneficiary_add",
    }
)


def _extract_comparison_int(phrase: str) -> int | None:
    """Extract the integer literal of a comparison phrase (preferring the threshold)."""
    for pattern in (
        r"(?<![A-Za-z0-9_.-])(-?\d+)\s*(?:taka|minutes?)?\s*(?:or more|or less)\b",
        (
            r"\b(?:at least|no less than|no more than|at most|up to|exactly|equal to|"
            r"is not equal to|is something other than|is|more than|greater than|"
            r"less than|fewer than)\s*(?:the number\s*)?(-?\d+)\b"
        ),
    ):
        m = re.search(pattern, phrase)
        if m:
            return int(m.group(1))
    matches = re.findall(r"(?<![A-Za-z0-9_.-])(-?\d+)\b", phrase)
    if matches:
        return int(matches[-1])
    return None


def _parse_value(
    keyword: str, phrase: str, number: int | None, op: str | None = None
) -> object:
    """The literal the fact is compared against."""
    quoted = _find_quoted(phrase)
    if quoted:
        return quoted[0]

    if number is not None:
        return number

    # A number the phrase names explicitly wins over the default value, so
    # "whether the payee is new equals the number 1" compares against 1 and
    # never matches a boolean.
    if keyword in _BOOLEAN_FACTS:
        m = re.search(r"\bthe number (-?\d+)\b", phrase)
        if m:
            return int(m.group(1))

    # A number in the phrase, when the fact is numeric (or an unknown/unlisted
    # feature/concept compared numerically).
    if (
        keyword in _NUMERIC_FACTS
        or keyword.startswith(("f.", "unknown."))
        or op in ("gt", "gte", "lt", "lte")
    ):
        num = _extract_comparison_int(phrase)
        if num is not None:
            return num

    # Booleans.
    if re.search(r"\btrue\b", phrase):
        return True
    if re.search(r"\bfalse\b", phrase):
        return False
    if keyword == "counterparty.is_new":
        return True
    if keyword == "counterparty.confirmed_fraud":
        return True

    # Enum-valued event fields.
    if keyword == "event.rail":
        for rail in ("npsb", "beftn", "rtgs", "internal"):
            if re.search(rf"\b{rail}\b", phrase):
                return rail.upper()
    if keyword == "event.customer.segment":
        squeezed = phrase.replace(" ", "_")
        for seg in (
            "student", "salaried", "business", "elderly", "expat_family", "general",
        ):
            if re.search(rf"\b{seg}\b", squeezed):
                return seg.upper()
    if keyword == "event.entry_mode":
        for mode in ("online", "pos"):
            if re.search(rf"\b{mode}\b", phrase):
                return mode.upper()
    if keyword == "event.verdict":
        for v in ("fraud", "legit"):
            if re.search(rf"\b{v}\b", phrase):
                return v.upper()

    # A plain string value: the last bare word of the phrase.
    words = re.findall(r"[A-Za-z0-9+_-]+", phrase)
    if words:
        return words[-1]
    return None


def _find_operator(phrase: str) -> str | None:
    """The comparison operator of one fact phrase."""
    if re.search(r"\bis missing or null\b", phrase):
        return "is_missing"
    if re.search(r"\bis not equal to\b|\bis something other than\b", phrase):
        return "neq"
    if re.search(r"\bcontains any of these\b", phrase):
        return "contains_any"
    if re.search(r"\bis none of\b|\bis none of these\b", phrase):
        return "not_in"
    if re.search(r"\bis one of\b|\bis one of these\b", phrase):
        return "in"
    # The desk never uses a vague boundary word (Rule Language Section 1.7).
    for word in _VAGUE_BOUNDARY_WORDS:
        if re.search(rf"\b{word}\b", phrase):
            raise CompilationError(f"vague boundary word {word!r}")
    for pattern, op in _BOUNDARY_OPS:
        if re.search(pattern, phrase):
            return op
    return None


def _split_list_items(tail: str) -> list[str]:
    """Split a list tail on commas outside double quotes, keeping inner spacing."""
    parts: list[str] = []
    buf: list[str] = []
    in_quote = False
    for ch in tail:
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
        elif ch == "," and not in_quote:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _parse_list_values(phrase: str) -> list[Any] | None:
    """Parse elements of an `in` / `not_in` list (strings, ints, bools)."""
    m = re.search(
        r"\b(?:is one of these|is one of|is none of these|is none of)\b\s*:?\s*(.+)$",
        phrase,
    )
    if not m:
        quoted = _find_quoted(phrase)
        return quoted if quoted else None
    tail = m.group(1).strip()
    if re.search(r"\ban empty list\b", tail):
        return []
    items: list[Any] = []
    for raw_part in _split_list_items(tail):
        part = raw_part.strip().rstrip(".")
        if not part:
            continue
        q = _find_quoted(part)
        if q:
            items.append(q[0])
            continue
        if re.search(r"\btrue\b", part):
            items.append(True)
            continue
        if re.search(r"\bfalse\b", part):
            items.append(False)
            continue
        num_match = re.search(r"(?<![A-Za-z0-9_.-])(-?\d+)\b", part)
        if num_match:
            items.append(int(num_match.group(1)))
            continue
        return None
    return items if items else None


def _parse_leaf(phrase: str) -> Condition:
    """Parse one fact comparison."""
    op = _find_operator(phrase)
    resolved = _resolve_fact_phrase(phrase)
    if resolved is None:
        if op is None:
            raise CompilationError(f"no keyword fits {phrase!r}")
        # Rule Language §1.2 & §1.6 item 5: an unknown concept compiles to a
        # missing fact keyword that evaluates to None rather than failing 422.
        slug = re.sub(r"[^a-z0-9]+", "_", phrase.lower()).strip("_")[:48] or "fact"
        resolved = FactPhrase(keyword=f"unknown.{slug}")
    if op is None:
        # A boolean fact stated as a plain assertion ("it is a transfer to a
        # payee they have never paid before") compares equal to true.
        if resolved.keyword in _BOOLEAN_FACTS:
            return Condition(fact=resolved.keyword, op="eq", value=True)
        raise CompilationError(f"no operator in {phrase!r}")
    if op == "is_missing":
        return Condition(fact=resolved.keyword, op="is_missing", value=None)
    if op in ("in", "not_in"):
        values = _parse_list_values(phrase)
        if values is None:
            raise CompilationError(f"list comparison without a list: {phrase!r}")
        return Condition(fact=resolved.keyword, op=op, value=values)
    if op == "contains_any":
        values = _find_quoted(phrase)
        if not values:
            raise CompilationError(f"contains_any without a list: {phrase!r}")
        return Condition(fact=resolved.keyword, op=op, value=values)
    value = _parse_value(resolved.keyword, phrase, resolved.number, op=op)
    return Condition(fact=resolved.keyword, op=op, value=value)


_BOOLEAN_FACTS = frozenset(
    {
        "counterparty.is_new",
        "counterparty.confirmed_fraud",
        "txn.geo_is_home",
    }
)


_GROUP_HEAD = (
    "all of these",
    "any one of these",
    "every one of these",
    "one of these",
    "three things",
    "two things",
    "four things",
    "things",
    "both",
    "either",
    "all of",
    "any of",
)


def _parse_condition(text: str) -> Condition:
    """Parse a condition: a group (all/any/not) or a single fact comparison."""
    t = text.strip().strip(",.;")
    if not t:
        raise CompilationError("empty condition")

    # A leading negation over the whole group it covers.
    not_match = re.match(r"^(?:it is not the case that |not )(.+)$", t)
    if not_match:
        return Condition(not_=_parse_condition(not_match.group(1)))

    # "all of an empty list of conditions are met, which is always true"
    if re.search(r"all of an empty list", t):
        return Condition(all=[])
    # "one of an empty list of values, which is never true"
    if re.search(r"one of an empty list", t) and _resolve_fact_phrase(t) is None:
        return Condition(any=[])

    # "either A or B" names a nested any-group.
    either_match = re.match(r"^either\s+(.+)$", t)
    if either_match:
        either_parts = _split_top_level(either_match.group(1), ("or",))
        if len(either_parts) < 2:
            raise CompilationError(f"unbalanced either/or group: {t!r}")
        return Condition(
            any=[
                _parse_condition(part) for part in either_parts
            ]
        )

    # "the memo is missing or null" is one comparison, not a group.
    if re.search(r"\bis missing or null\b", t):
        return _parse_leaf(t)

    # A clause may name several facts separated by commas: "the SIM was
    # swapped 60 minutes ago or less, it's a transfer to a payee they have
    # never paid before". Each comma-separated part that names a fact of
    # its own becomes one member of an all-group.
    comma_parts = _split_top_level(t, (",",))
    if len(comma_parts) > 1:
        fact_parts = [
            part
            for part in comma_parts
            if _resolve_fact_phrase(part) is not None
            or _find_operator(part) is not None
        ]
        if len(fact_parts) > 1:
            return Condition(all=[_parse_condition(p) for p in fact_parts])

    # "all of these: ..." / "any one of these: ..." / "three things: ..."
    head_alt = "|".join(re.escape(h) for h in _GROUP_HEAD)
    group_match = re.match(rf"^({head_alt})\s*:\s*(.+)$", t)
    if group_match:
        head = group_match.group(1)
        body = group_match.group(2)
        children = _split_top_level(body, ("and", "or"))
        if head in ("all of these", "every one of these", "all of", "both"):
            return Condition(all=[_parse_condition(c) for c in children])
        return Condition(any=[_parse_condition(c) for c in children])

    # "both ... and ..."
    both_match = re.match(r"^both\s+(.+)$", t)
    if both_match:
        both_parts = _split_top_level(both_match.group(1), ("and",))
        if len(both_parts) < 2:
            raise CompilationError(f"unbalanced both/and group: {t!r}")
        return Condition(
            all=[
                _parse_condition(part) for part in both_parts
            ]
        )

    # A bare "and" / "or" chain of leaves.
    and_parts = _split_top_level(t, ("and",))
    if len(and_parts) > 1:
        return Condition(all=[_parse_condition(p) for p in and_parts])
    or_parts = _split_top_level(t, ("or",))
    if len(or_parts) > 1:
        return Condition(any=[_parse_condition(p) for p in or_parts])

    return _parse_leaf(t)


# --- outcome parsing ---------------------------------------------------------


def _parse_outcome(text: str) -> tuple[str, str, bool, bool]:
    """Read the outcome out of a rule text.

    Returns (decision, reason, freeze, stop).
    """
    t = text.strip()

    # Stop flag: always said.
    if re.search(r"don'?t check any further rules", t):
        stop = True
    elif re.search(r"keep checking the rest", t):
        stop = False
    else:
        raise CompilationError("rule text does not say whether to stop")

    # Freeze.
    freeze = bool(re.search(r"freeze the account", t))

    # Decision word.
    decision: str | None = None
    for word, code in WORD_TO_DECISION.items():
        if re.search(rf"\b{re.escape(word)}\b", t):
            decision = code
            break
    if decision is None:
        raise CompilationError("rule text names no decision")

    # Reason word.
    reason: str | None = None
    for word, code in WORD_TO_REASON.items():
        if re.search(rf"\b{re.escape(word)}\b", t):
            reason = code
            break
    if reason is None:
        raise CompilationError("rule text names no reason")

    return decision, reason, freeze, stop


def _split_when_then(text: str) -> tuple[str, str]:
    """Cut a rule text into its condition part and its outcome part."""
    t = text.strip()

    # The outcome always ends with the stop clause.
    stop_match = re.search(
        r"(?:,\s*)?(?:once (?:that|this) (?:matches|is found|happens)\s*[:,]?\s*)?"
        r"(?:and\s+)?"
        r"(?:don'?t check any further rules|keep checking the rest)",
        t,
    )
    if not stop_match:
        raise CompilationError("rule text does not say whether to stop")
    outcome_tail = t[stop_match.start():]
    head = t[: stop_match.start()]

    # The condition and the outcome are separated by a marker. The desk may
    # say the outcome first ("decline it ... when three things come together:
    # ...") or the condition first ("if ... then decline it ...").
    # The desk may say the outcome first ("decline it ... when three things
    # come together: ...") or the condition first ("if ... then decline it").
    marker = re.search(
        r"\b(?:when|if|once)\b\s*(?:the\s+)?"
        r"(?:three things|two things|four things|things|all of these|"
        r"any one of these|every one of these|one of these)?\s*"
        r"(?:come together|comes together|come|comes|happen|holds|is met)?\s*"
        r"(?::|,)",
        head,
    )

    if marker is not None and marker.start() > 0:
        # Outcome first: the condition follows the marker, the outcome the
        # text before it.
        condition = head[marker.end():].strip()
        outcome = head[: marker.start()].strip()
    else:
        # Condition first: the decision word starts the outcome. Take its
        # last occurrence so a condition that mentions "hold" is not
        # mistaken for the outcome.
        positions: list[int] = []
        for word in ("approve", "hold", "decline"):
            for m in re.finditer(rf"\b{word}\b", head):
                positions.append(m.start())
        if not positions:
            raise CompilationError("rule text names no decision")
        outcome_start = max(positions)
        condition = head[:outcome_start].strip()
        condition = re.sub(
            r"(?:,\s*)?(?:and|or|then|when|but)\s*$", "", condition
        ).strip()
        outcome = head[outcome_start:].strip()

    condition = condition.rstrip(",").strip()
    if not condition:
        raise CompilationError("rule text has no condition")

    # A leading "if" belongs to the condition.
    condition = re.sub(r"^if\s+", "", condition)

    return condition, (outcome + " " + outcome_tail)


# --- entry points ------------------------------------------------------------


def _collect_facts(cond: Condition) -> set[str]:
    """Every fact keyword the condition reads."""
    if cond.all is not None:
        out: set[str] = set()
        for c in cond.all:
            out |= _collect_facts(c)
        return out
    if cond.any is not None:
        out = set()
        for c in cond.any:
            out |= _collect_facts(c)
        return out
    if cond.not_ is not None:
        return _collect_facts(cond.not_)
    return {cond.fact} if cond.fact else set()


def _collect_facts_in_order(cond: Condition) -> list[str]:
    """Every fact keyword the condition reads, in the order it reads them."""
    if cond.all is not None:
        out: list[str] = []
        for c in cond.all:
            for fact in _collect_facts_in_order(c):
                if fact not in out:
                    out.append(fact)
        return out
    if cond.any is not None:
        out = []
        for c in cond.any:
            for fact in _collect_facts_in_order(c):
                if fact not in out:
                    out.append(fact)
        return out
    if cond.not_ is not None:
        return _collect_facts_in_order(cond.not_)
    return [cond.fact] if cond.fact else []


def compile_rule(
    rule_id: str, priority: int, enabled: bool, text: str
) -> CompiledRule:
    """Compile one rule's text into an exact rule."""
    norm = _normalize(text)
    when_text, outcome_text = _split_when_then(norm)
    when = _parse_condition(when_text)
    decision, reason, freeze, stop = _parse_outcome(outcome_text)
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then_decision=decision,
        then_reason=reason,
        then_freeze=freeze,
        stop=stop,
        facts_read=_collect_facts(when),
        facts_read_order=_collect_facts_in_order(when),
    )

"""Compile a whole ruleset, and the evaluation of compiled conditions."""

from __future__ import annotations

from typing import Any

from .compiler import (
    CompiledRule,
    CompiledRuleset,
    Condition,
    compile_rule,
)


def compile_ruleset(ruleset: Any) -> CompiledRuleset:
    """Compile a `Ruleset` schema into an exact, runnable ruleset.

    Raises CompilationError if any rule cannot be turned into an exact rule.
    """
    compiled: list[CompiledRule] = []
    for spec in ruleset.rules:
        compiled.append(
            compile_rule(spec.id, spec.priority, spec.enabled, spec.text)
        )
    return CompiledRuleset(
        version=ruleset.version,
        default_decision=ruleset.default.decision,
        default_reason=ruleset.default.reason,
        rules=compiled,
    )


def evaluate_condition(cond: Condition, facts: dict[str, Any]) -> bool:
    """Evaluate a condition tree against a facts mapping.

    Every leaf is exactly true or false; nothing raises (Rule Language
    Section 1.3). A missing fact makes the leaf false, except for
    `is_missing`, which is true when the fact is missing or null.
    """
    if cond.all is not None:
        return all(evaluate_condition(c, facts) for c in cond.all)
    if cond.any is not None:
        return any(evaluate_condition(c, facts) for c in cond.any)
    if cond.not_ is not None:
        return not evaluate_condition(cond.not_, facts)

    fact_name = cond.fact or ""
    op = cond.op or ""
    value = cond.value

    if op == "is_missing":
        return _is_missing(facts, fact_name)

    actual = facts.get(fact_name, None)
    if actual is None:
        return False

    if op == "eq":
        return _same_type(actual, value) and actual == value
    if op == "neq":
        # A missing fact or a type mismatch makes the leaf false, and `neq`
        # includes those cases.
        if not _same_type(actual, value):
            return False
        return actual != value
    if op in ("gt", "gte", "lt", "lte"):
        if isinstance(actual, bool) or not isinstance(actual, int):
            return False
        if isinstance(value, bool) or not isinstance(value, int):
            return False
        if op == "gt":
            return actual > value
        if op == "gte":
            return actual >= value
        if op == "lt":
            return actual < value
        return actual <= value
    if op == "in":
        if not isinstance(value, list):
            return False
        return any(_same_type(actual, item) and actual == item for item in value)
    if op == "not_in":
        if not isinstance(value, list):
            return False
        return not any(
            _same_type(actual, item) and actual == item for item in value
        )
    if op == "contains_any":
        if not isinstance(actual, str) or not isinstance(value, list):
            return False
        import unicodedata

        haystack = unicodedata.normalize("NFC", actual).lower()
        for item in value:
            if not isinstance(item, str):
                continue
            needle = unicodedata.normalize("NFC", item).lower()
            if needle in haystack:
                return True
        return False
    return False


def _is_missing(facts: dict[str, Any], name: str) -> bool:
    if name not in facts:
        return True
    return facts[name] is None


def _same_type(actual: Any, value: Any) -> bool:
    """Strict type equality: booleans are not numbers (Rule Language 1.4)."""
    if isinstance(actual, bool) != isinstance(value, bool):
        return False
    if isinstance(actual, bool):
        return True
    if isinstance(actual, int) and isinstance(value, int):
        return True
    if isinstance(actual, str) and isinstance(value, str):
        return True
    if isinstance(actual, list) and isinstance(value, list):
        return True
    if actual is None or value is None:
        return actual is None and value is None
    return False

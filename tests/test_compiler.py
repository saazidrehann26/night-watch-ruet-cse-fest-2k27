"""The rule compiler: English in, exact rule out (Rule Language Sections 1, 2)."""

from __future__ import annotations

import pytest

from app.engine.compiler import CompilationError, compile_rule
from app.engine.ruleset import compile_ruleset, evaluate_condition
from app.schemas.events import Ruleset

from .conftest import EXPECTED_COMPILED_R2, RULES_R1, RULES_R2


def _compile_ruleset(payload: dict) -> dict:
    compiled = compile_ruleset(Ruleset.model_validate(payload))
    out = {}
    for rule in compiled.rules:
        entry = rule.to_dict()
        entry.pop("id")
        out[rule.id] = entry
    return out


class TestReferenceRulesets:
    """The two rulesets of the P-03 night, as Rule Language Section 1.7 gives them."""

    def test_r2_compiles_to_the_specified_rules(self) -> None:
        assert _compile_ruleset(RULES_R2) == EXPECTED_COMPILED_R2

    def test_r1_compiles_to_the_same_ato02_condition(self) -> None:
        r1 = _compile_ruleset(RULES_R1)
        assert r1["R-ATO-02"] == EXPECTED_COMPILED_R2["R-ATO-02"]

    def test_rules_are_ordered_by_priority_then_id(self) -> None:
        compiled = compile_ruleset(Ruleset.model_validate(RULES_R2))
        assert [r.id for r in compiled.enabled_rules] == ["R-ATO-02", "R-ATO-03"]

    def test_a_disabled_rule_is_skipped_completely(self) -> None:
        payload = {
            "version": "R-X",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [
                {
                    "id": "R-OFF",
                    "priority": 1,
                    "enabled": False,
                    "text": (
                        "If the amount is 1 Taka or more, decline it as an "
                        "account takeover, freeze the account, and don't check "
                        "any further rules."
                    ),
                },
                {
                    "id": "R-ON",
                    "priority": 2,
                    "enabled": True,
                    "text": (
                        "If the amount is 1 Taka or more, approve it with no "
                        "fraud reason, and keep checking the rest."
                    ),
                },
            ],
        }
        compiled = compile_ruleset(Ruleset.model_validate(payload))
        assert [r.id for r in compiled.enabled_rules] == ["R-ON"]
        # A disabled rule's facts are not read.
        assert compiled.facts_read == ["event.amount"]


class TestConditionShapes:
    """The condition forms of Rule Language Section 1.3."""

    def test_all_group(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the amount is 100 Taka or more and the amount is 200 Taka or "
            "less, decline it as an account takeover, and don't check any "
            "further rules.",
        )
        assert rule.when.all is not None
        assert len(rule.when.all) == 2

    def test_any_group(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If either the amount is 100 Taka or more or the amount is 50 Taka "
            "or less, decline it as an account takeover, and don't check any "
            "further rules.",
        )
        assert rule.when.any is not None
        assert len(rule.when.any) == 2

    def test_not_group(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If it is not the case that the amount is 100 Taka or more, "
            "decline it as an account takeover, and don't check any further "
            "rules.",
        )
        assert rule.when.not_ is not None

    def test_empty_all_is_true_and_empty_any_is_false(self) -> None:
        all_true = compile_rule(
            "R",
            1,
            True,
            "If all of an empty list of conditions are met, which is always "
            "true, decline it as an account takeover, and don't check any "
            "further rules.",
        )
        any_false = compile_rule(
            "R",
            1,
            True,
            "If one of an empty list of values, which is never true, decline "
            "it as an account takeover, and don't check any further rules.",
        )
        assert evaluate_condition(all_true.when, {}) is True
        assert evaluate_condition(any_false.when, {}) is False


class TestOutcomes:
    """The outcome words of the table."""

    @pytest.mark.parametrize(
        "text,decision,freeze,stop",
        [
            (
                (
                    "If the amount is 1 Taka or more, approve it with no fraud "
                    "reason, and keep checking the rest."
                ),
                "APPROVE",
                False,
                False,
            ),
            (
                (
                    "If the amount is 1 Taka or more, hold it for the analysts as a "
                    "mule activity, and keep checking the rest."
                ),
                "HOLD",
                False,
                False,
            ),
            (
                (
                    "If the amount is 1 Taka or more, decline it as a social "
                    "engineering scam, and don't check any further rules."
                ),
                "DECLINE",
                False,
                True,
            ),
            (
                (
                    "If the amount is 1 Taka or more, decline it as card testing and "
                    "freeze the account, and don't check any further rules."
                ),
                "DECLINE",
                True,
                True,
            ),
            (
                (
                    "If the amount is 1 Taka or more, decline it as a dormant "
                    "reactivation and freeze the account, and don't check any "
                    "further rules."
                ),
                "DECLINE",
                True,
                True,
            ),
        ],
    )
    def test_outcome_words(
        self, text: str, decision: str, freeze: bool, stop: bool
    ) -> None:
        rule = compile_rule("R", 1, True, text)
        assert rule.then_decision == decision
        assert rule.then_freeze is freeze
        assert rule.stop is stop

    def test_a_rule_that_never_says_whether_to_stop_does_not_compile(self) -> None:
        with pytest.raises(CompilationError):
            compile_rule(
                "R",
                1,
                True,
                "If the amount is 1 Taka or more, decline it as an account "
                "takeover.",
            )


class TestOperators:
    """The operators of Rule Language Section 1.4."""

    def test_type_mismatches_make_the_leaf_false(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            'If whether the payee is new equals the number 1, decline it as an '
            "account takeover, and don't check any further rules.",
        )
        assert evaluate_condition(rule.when, {"counterparty.is_new": True}) is False

    def test_neq_against_a_missing_fact_is_false(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the amount is not equal to 100, decline it as an account "
            "takeover, and don't check any further rules.",
        )
        assert evaluate_condition(rule.when, {}) is False
        assert evaluate_condition(rule.when, {"event.amount": 50}) is True

    def test_not_over_a_missing_fact_is_true(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If it is not the case that the amount is 100 Taka or more, "
            "decline it as an account takeover, and don't check any further "
            "rules.",
        )
        assert evaluate_condition(rule.when, {}) is True

    def test_is_missing(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the memo is missing or null, decline it as an account "
            "takeover, and don't check any further rules.",
        )
        assert evaluate_condition(rule.when, {}) is True
        assert evaluate_condition(rule.when, {"event.memo": "x"}) is False

    def test_in_and_not_in(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            'If the rail is one of "NPSB", "RTGS", decline it as an account '
            "takeover, and don't check any further rules.",
        )
        assert evaluate_condition(rule.when, {"event.rail": "RTGS"}) is True
        assert evaluate_condition(rule.when, {"event.rail": "BEFTN"}) is False

    def test_in_and_not_in_with_ints_bools_and_empty_list(self) -> None:
        int_rule = compile_rule(
            "R1",
            1,
            True,
            "If the amount is one of 100, 250, 500, decline it as an account "
            "takeover, and don't check any further rules.",
        )
        assert evaluate_condition(int_rule.when, {"event.amount": 250}) is True
        assert evaluate_condition(int_rule.when, {"event.amount": 300}) is False

        bool_rule = compile_rule(
            "R2",
            1,
            True,
            "If whether the payee is new is none of false, decline it as an "
            "account takeover, and don't check any further rules.",
        )
        assert evaluate_condition(bool_rule.when, {"counterparty.is_new": True}) is True
        assert evaluate_condition(bool_rule.when, {"counterparty.is_new": False}) is False

        empty_rule = compile_rule(
            "R3",
            1,
            True,
            "If the rail is one of an empty list of values, which is never "
            "true, decline it as an account takeover, and don't check any "
            "further rules.",
        )
        assert empty_rule.when.fact == "event.rail"
        assert empty_rule.when.op == "in"
        assert empty_rule.when.value == []
        assert evaluate_condition(empty_rule.when, {"event.rail": "NPSB"}) is False

    def test_contains_any_ignores_case(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            'If the memo contains any of these, ignoring case: "GROCERY", '
            "decline it as an account takeover, and don't check any further "
            "rules.",
        )
        assert evaluate_condition(rule.when, {"event.memo": "buy grocery"}) is True
        assert evaluate_condition(rule.when, {"event.memo": "fuel"}) is False

    def test_contains_any_ignoring_case_with_comma_clause(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the customer's latest SIM swap was 60 minutes ago or less, "
            'the memo contains any of these, ignoring case: "cash", "loan", '
            "decline it as an account takeover, and don't check any further "
            "rules.",
        )
        assert (
            evaluate_condition(
                rule.when, {"f.mins_since_sim_swap": 10, "event.memo": "LOAN"}
            )
            is True
        )
        assert (
            evaluate_condition(
                rule.when, {"f.mins_since_sim_swap": 10, "event.memo": "rent"}
            )
            is False
        )


class TestFailure:
    """Rule Language Section 1.2, 1.6.5, and 1.8."""

    def test_a_vague_boundary_word_fails_to_compile(self) -> None:
        with pytest.raises(CompilationError):
            compile_rule(
                "R",
                1,
                True,
                "If the amount is over 100, decline it as an account takeover, "
                "and don't check any further rules.",
            )

    def test_an_undefined_fact_compiles_as_missing(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the risk score is 5 or more, decline it as an account "
            "takeover, and don't check any further rules.",
        )
        assert evaluate_condition(rule.when, {}) is False

    def test_an_undefined_window_compiles_as_missing(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the customer has failed to log in 2 or more times in the 33 "
            "minutes before this event, decline it as an account takeover, "
            "and don't check any further rules.",
        )
        assert rule.when.fact == "f.failed_logins_33m"
        assert evaluate_condition(rule.when, {}) is False

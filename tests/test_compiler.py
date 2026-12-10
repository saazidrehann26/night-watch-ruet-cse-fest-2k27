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

    def test_an_undefined_outgoing_window_40m_compiles_as_missing(self) -> None:
        rule = compile_rule(
            "R",
            1,
            True,
            "If the account has already made 2 or more outgoing payments "
            "(transfers, MFS cash-outs, card payments or bill payments) in the "
            "40 minutes before this one, decline it as an account takeover, and "
            "don't check any further rules.",
        )
        assert rule.when.fact == "f.out_count_40m"
        assert evaluate_condition(rule.when, {}) is False


class TestFullKeywordAndConventionCoverage:
    """Rule Language Section 1.7 and Section 2 full coverage."""

    def test_newly_mapped_feature_phrases_compile_to_exact_keywords(self) -> None:
        cases = [
            (
                "If the number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event is 3 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.agents_90m",
                "gte",
                3,
            ),
            (
                "If the number of different accounts among transfers to the same payee in the 30 minutes before this event is 2 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.cp_senders_30m",
                "gte",
                2,
            ),
            (
                "If the number of different accounts among earlier transfers to the same payee in the 60 minutes before this event is 4 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.payers_60m",
                "gte",
                4,
            ),
            (
                "If the number of different accounts among transfers to the same payee in the 60 minutes before this event (current event also counts) is 4 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.senders_to_cp_60m",
                "gte",
                4,
            ),
            (
                "If the number of different accounts among transfers to the same payee in the 15 minutes before this event is 2 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.senders_15m",
                "gte",
                2,
            ),
            (
                "If the number of different customers on the same device in the 60 minutes before this event is 2 or more, decline it as an account takeover, and don't check any further rules.",
                "f.dev_people_60m",
                "gte",
                2,
            ),
            (
                "If the number of different devices used by the same customer in the 60 minutes before this event is 3 or more, hold it for the analysts as an account takeover, and don't check any further rules.",
                "f.devices_60m",
                "gte",
                3,
            ),
            (
                "If earlier card payments on the same card whose amount is at most 100 in the 10 minutes before this event is 3 or more, decline it as card testing, and don't check any further rules.",
                "f.small_card_10m",
                "gte",
                3,
            ),
            (
                "If earlier card payments on the same card in the 5 minutes before this event is 2 or more, hold it for the analysts as card testing, and don't check any further rules.",
                "f.card_cnt_5m",
                "gte",
                2,
            ),
            (
                "If earlier bill payments from the same account in the 20 minutes before this event is 3 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.bills_20m",
                "gte",
                3,
            ),
            (
                "If earlier MFS cash-outs from the same account in the 10 minutes before this event is 2 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.cashouts_10m",
                "gte",
                2,
            ),
            (
                "If earlier MFS cash-outs by the same customer in the 60 minutes before this event is 3 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.cash_count_60m",
                "gte",
                3,
            ),
            (
                "If transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 minutes before this event is 2 or more, decline it as an account takeover, and don't check any further rules.",
                "f.dev_big_60m",
                "gte",
                2,
            ),
            (
                "If failed logins of the same device in the 30 minutes before this event is 3 or more, hold it for the analysts as an account takeover, and don't check any further rules.",
                "f.dev_fail_30m",
                "gte",
                3,
            ),
            (
                "If the sum of amounts over earlier outgoing payments in the 30 minutes before this event (including the current event) is 50000 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.out_sum_30m_inc",
                "gte",
                50000,
            ),
            (
                "If the sum of amounts over earlier outgoing payments in the 60 minutes before this event is 80000 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.out_sum_60m",
                "gte",
                80000,
            ),
            (
                "If the sum of amounts over earlier transfers from the same account to a new payee in the 90 minutes before this event is 40000 or more, hold it for the analysts as a social engineering scam, and don't check any further rules.",
                "f.out_new_sum_90m",
                "gte",
                40000,
            ),
            (
                "If the largest amount among card payments on the same card in the 120 minutes before this event is 20000 or more, hold it for the analysts as card testing, and don't check any further rules.",
                "f.card_max_120m",
                "gte",
                20000,
            ),
            (
                'If the memo of the latest earlier transfer or MFS cash-out is "loan", hold it for the analysts as a social engineering scam, and don\'t check any further rules.',
                "f.last_out_memo",
                "eq",
                "loan",
            ),
            (
                'If the reset method of the latest earlier password reset is "CALL_CENTER", hold it for the analysts as an account takeover, and don\'t check any further rules.',
                "f.last_reset_method",
                "eq",
                "CALL_CENTER",
            ),
            (
                "If the number of outgoing payments in the 60 minutes before this event is 5 or more, hold it for the analysts as mule activity, and don't check any further rules.",
                "f.out_cnt_60m",
                "gte",
                5,
            ),
            (
                "If days since the customer's last activity before tonight is 180 or more, hold it for the analysts as a dormant reactivation, and don't check any further rules.",
                "event.customer.last_active_days",
                "gte",
                180,
            ),
            (
                "If how many days ago the customer first paid this payee is 7 or less, hold it for the analysts as mule activity, and don't check any further rules.",
                "counterparty.first_seen_days",
                "lte",
                7,
            ),
        ]
        for text, expected_fact, expected_op, expected_value in cases:
            rule = compile_rule("R", 1, True, text)
            assert rule.when.fact == expected_fact, text
            assert rule.when.op == expected_op, text
            assert rule.when.value == expected_value, text

    def test_plain_word_enums_and_strict_type_mismatch_literals(self) -> None:
        elderly = compile_rule(
            "R1",
            1,
            True,
            "If it is for elderly customers and the customer is aged 60 or more, "
            "hold it for the analysts as a social engineering scam, and don't "
            "check any further rules.",
        )
        assert elderly.when.all is not None
        assert elderly.when.all[0].fact == "event.customer.segment"
        assert elderly.when.all[0].value == "ELDERLY"
        assert elderly.when.all[1].fact == "event.customer.age_band"
        assert elderly.when.all[1].op == "eq"
        assert elderly.when.all[1].value == "60+"

        rtgs = compile_rule(
            "R2",
            1,
            True,
            "If it is sent by RTGS and the entry mode is point of sale, "
            "approve it with no fraud reason, and don't check any further rules.",
        )
        assert rtgs.when.all is not None
        assert rtgs.when.all[0].fact == "event.rail"
        assert rtgs.when.all[0].value == "RTGS"
        assert rtgs.when.all[1].fact == "event.entry_mode"
        assert rtgs.when.all[1].value == "POS"

        str_num = compile_rule(
            "R3",
            1,
            True,
            'If the amount equals the string "7000", decline it as an account '
            "takeover, and don't check any further rules.",
        )
        assert str_num.when.fact == "event.amount"
        assert str_num.when.value == "7000"
        assert evaluate_condition(str_num.when, {"event.amount": 7000}) is False

    def test_empty_lists_and_groups(self) -> None:
        none_empty = compile_rule(
            "R1",
            1,
            True,
            "If the rail is none of an empty list of values, which is always "
            "true, approve it with no fraud reason, and don't check any further "
            "rules.",
        )
        assert none_empty.when.fact == "event.rail"
        assert none_empty.when.op == "not_in"
        assert none_empty.when.value == []
        assert evaluate_condition(none_empty.when, {"event.rail": "NPSB"}) is True

        any_empty = compile_rule(
            "R2",
            1,
            True,
            "If any of an empty list of conditions are met, which is never "
            "true, decline it as an account takeover, and don't check any "
            "further rules.",
        )
        assert any_empty.when.any == []
        assert evaluate_condition(any_empty.when, {}) is False

"""Flag evaluation: order, kill switch, rollout inside rules, explanations."""

import pytest

from feature_flags import Condition, Flag, FlagError, Rule, Variant, parse_flag

KEYS = [f"user-{index}" for index in range(2000)]


def rule(name, *conditions, value=True, percentage=None, variants=()):
    return Rule(
        name=name,
        conditions=tuple(conditions),
        value=value,
        percentage=percentage,
        variants=tuple(variants),
    )


class TestDefaults:
    def test_a_flag_with_no_rules_serves_its_default(self):
        decision = Flag("f", default="x").evaluate({})
        assert decision.value == "x"
        assert decision.default
        assert decision.reason == "no rule matched"

    def test_evaluate_accepts_no_context_at_all(self):
        assert Flag("f", default=True).evaluate().value is True

    def test_decision_is_truthy_on_its_value(self):
        assert bool(Flag("f", default=True).evaluate())
        assert not bool(Flag("f", default=False).evaluate())
        assert bool(Flag("f", default="blue").evaluate())
        assert not bool(Flag("f", default="").evaluate())


class TestRuleOrder:
    FLAG = Flag(
        "f",
        default="default",
        rules=(
            rule("staff", Condition("role", "equals", "staff"), value="staff"),
            rule("br", Condition("country", "equals", "br"), value="br"),
            rule("catch-all", value="all"),
        ),
    )

    def test_first_match_wins(self):
        decision = self.FLAG.evaluate({"role": "staff", "country": "br"})
        assert decision.value == "staff"
        assert decision.rule == "staff"

    def test_a_later_rule_applies_when_the_first_does_not(self):
        assert self.FLAG.evaluate({"country": "br"}).value == "br"

    def test_a_conditionless_rule_matches_everyone(self):
        assert self.FLAG.evaluate({"country": "us"}).value == "all"

    def test_the_default_is_unreachable_behind_a_catch_all(self):
        assert self.FLAG.evaluate({}).value == "all"

    def test_all_conditions_in_a_rule_must_hold(self):
        flag = Flag(
            "f",
            rules=(
                rule(
                    "both",
                    Condition("country", "equals", "br"),
                    Condition("plan", "equals", "pro"),
                ),
            ),
        )
        assert flag.evaluate({"country": "br", "plan": "pro"}).value is True
        assert flag.evaluate({"country": "br", "plan": "free"}).value is False


class TestKillSwitch:
    def test_a_disabled_flag_skips_every_rule(self):
        flag = Flag("f", default=False, enabled=False, rules=(rule("all"),))
        decision = flag.evaluate({})
        assert decision.value is False
        assert decision.reason == "flag is off"

    def test_off_value_overrides_a_true_default(self):
        """A flag defaulting to True needs an off value, or "off" does nothing."""
        flag = Flag("f", default=True, enabled=False, off_value=False)
        assert flag.evaluate({}).value is False

    def test_without_an_off_value_a_true_default_still_serves_true(self):
        flag = Flag("f", default=True, enabled=False)
        assert flag.evaluate({}).value is True


class TestRollout:
    FLAG = Flag(
        "f",
        default=False,
        rules=(
            rule("ramp", Condition("country", "equals", "br"), percentage=30),
        ),
    )

    def test_only_matching_contexts_enter_the_rollout(self):
        assert not any(
            self.FLAG.evaluate({"country": "us", "user_id": key}).value
            for key in KEYS[:200]
        )

    def test_about_the_right_share_of_matching_contexts_is_on(self):
        on = sum(
            1
            for key in KEYS
            if self.FLAG.evaluate({"country": "br", "user_id": key}).value
        )
        assert abs(on / len(KEYS) * 100 - 30) < 4

    def test_the_decision_carries_the_bucket_whichever_way_it_went(self):
        """Including when the subject fell outside.

        "no rule matched" with no bucket leaves an operator nothing to check
        the threshold against, and that is the question they always have.
        """
        for key in ["u1", "u2", "u3", "u4", "u5"]:
            decision = self.FLAG.evaluate({"country": "br", "user_id": key})
            assert decision.bucket is not None

    def test_falling_outside_names_the_rollout_it_missed(self):
        outside = next(
            self.FLAG.evaluate({"country": "br", "user_id": key})
            for key in KEYS
            if not self.FLAG.evaluate({"country": "br", "user_id": key}).value
        )
        assert "outside the rollout of ramp (30%)" in outside.reason
        assert f"of {10_000}" in outside.reason

    def test_a_subject_inside_says_so(self):
        inside = next(
            self.FLAG.evaluate({"country": "br", "user_id": key})
            for key in KEYS
            if self.FLAG.evaluate({"country": "br", "user_id": key}).value
        )
        assert "inside 30% rollout" in inside.reason

    def test_falling_outside_a_percentage_lets_the_next_rule_decide(self):
        """A narrow rule must not shadow a broader one below it.

        If being outside the percentage counted as a match that served the
        default, the catch-all below would never run for Brazilian users.
        """
        flag = Flag(
            "f",
            default="default",
            rules=(
                rule(
                    "narrow",
                    Condition("country", "equals", "br"),
                    percentage=10,
                    value="ramp",
                ),
                rule("catch-all", value="all"),
            ),
        )
        values = {
            flag.evaluate({"country": "br", "user_id": key}).value
            for key in KEYS[:400]
        }
        assert values == {"ramp", "all"}, values

    def test_a_percentage_with_no_subject_falls_back_and_says_so(self):
        decision = self.FLAG.evaluate({"country": "br"})
        assert decision.default
        assert "no 'user_id'" in decision.reason

    def test_the_subject_attribute_is_configurable(self):
        flag = Flag(
            "f",
            rules=(rule("ramp", percentage=50),),
            subject_attribute="account_id",
        )
        decision = flag.evaluate({"account_id": "a1"})
        assert decision.bucket is not None

    def test_a_numeric_subject_is_accepted(self):
        flag = Flag("f", rules=(rule("ramp", percentage=50),))
        assert flag.evaluate({"user_id": 17}).bucket is not None

    def test_percentage_outside_the_range_is_rejected(self):
        with pytest.raises(FlagError, match="outside 0..100"):
            Rule(name="r", percentage=101)


class TestSalt:
    def test_two_flags_at_the_same_percentage_pick_different_users(self):
        first = Flag("flag-a", rules=(rule("r", percentage=20),))
        second = Flag("flag-b", rules=(rule("r", percentage=20),))
        differences = sum(
            1
            for key in KEYS
            if first.evaluate({"user_id": key}).value
            != second.evaluate({"user_id": key}).value
        )
        assert differences > 0

    def test_a_shared_salt_couples_two_flags(self):
        """For a backend change and the UI that depends on it."""
        first = Flag("flag-a", salt="release-7", rules=(rule("r", percentage=20),))
        second = Flag("flag-b", salt="release-7", rules=(rule("r", percentage=20),))
        assert all(
            first.evaluate({"user_id": key}).value
            == second.evaluate({"user_id": key}).value
            for key in KEYS
        )


class TestVariants:
    FLAG = Flag(
        "f",
        default="none",
        rules=(
            rule(
                "split",
                variants=(Variant("control", 1), Variant("treatment", 1)),
            ),
        ),
    )

    def test_a_variant_name_is_the_value_when_no_value_is_given(self):
        decision = self.FLAG.evaluate({"user_id": "u1"})
        assert decision.value == decision.variant
        assert decision.variant in {"control", "treatment"}

    def test_a_variant_value_overrides_its_name(self):
        flag = Flag(
            "f",
            rules=(
                rule("split", variants=(Variant("blue", 1, value="#00f"),)),
            ),
        )
        decision = flag.evaluate({"user_id": "u1"})
        assert decision.value == "#00f"
        assert decision.variant == "blue"

    def test_assignment_is_stable_across_evaluations(self):
        first = self.FLAG.evaluate({"user_id": "u1"}).variant
        assert all(
            self.FLAG.evaluate({"user_id": "u1"}).variant == first
            for _ in range(5)
        )

    def test_all_zero_weights_fall_back_and_say_so(self):
        flag = Flag(
            "f",
            default="none",
            rules=(rule("split", variants=(Variant("a", 0),)),),
        )
        decision = flag.evaluate({"user_id": "u1"})
        assert decision.value == "none"
        assert "weight zero" in decision.reason

    def test_a_percentage_and_variants_together_are_rejected(self):
        with pytest.raises(FlagError, match="both a percentage and variants"):
            Rule(name="r", percentage=50, variants=(Variant("a", 1),))

    def test_duplicate_variant_names_are_rejected(self):
        with pytest.raises(FlagError, match="duplicate variant names"):
            Rule(name="r", variants=(Variant("a", 1), Variant("a", 1)))


class TestValidation:
    def test_a_flag_needs_a_key(self):
        with pytest.raises(FlagError, match="needs a key"):
            Flag("")

    def test_duplicate_rule_names_are_rejected(self):
        """Rule names appear in decisions, so they must identify one rule."""
        with pytest.raises(FlagError, match="two rules named 'r'"):
            Flag("f", rules=(rule("r"), rule("r")))

    def test_unnamed_rules_may_repeat(self):
        Flag("f", rules=(Rule(), Rule()))


class TestParsing:
    def test_a_minimal_flag(self):
        flag = parse_flag("f", {})
        assert flag.key == "f"
        assert flag.default is False

    def test_rules_get_positional_names(self):
        flag = parse_flag("f", {"rules": [{}, {}]})
        assert [r.name for r in flag.rules] == ["rule-1", "rule-2"]

    def test_a_single_condition_mapping_is_accepted(self):
        flag = parse_flag(
            "f",
            {"rules": [{"conditions": {"attribute": "c", "operator": "equals", "value": 1}}]},
        )
        assert len(flag.rules[0].conditions) == 1

    def test_unknown_flag_keys_are_rejected(self):
        with pytest.raises(FlagError, match="unknown keys: defualt"):
            parse_flag("f", {"defualt": True})

    def test_unknown_rule_keys_are_rejected(self):
        with pytest.raises(FlagError, match="unknown keys: percent"):
            parse_flag("f", {"rules": [{"name": "r", "percent": 10}]})

    def test_a_bad_condition_names_its_rule(self):
        with pytest.raises(FlagError, match="rule 'r':"):
            parse_flag(
                "f",
                {"rules": [{"name": "r", "conditions": [{"operator": "equals"}]}]},
            )

    def test_a_non_numeric_variant_weight_is_rejected(self):
        with pytest.raises(FlagError, match="non-numeric weight"):
            parse_flag(
                "f",
                {"rules": [{"variants": [{"name": "a", "weight": "half"}]}]},
            )

    def test_rules_must_be_a_list(self):
        with pytest.raises(FlagError, match="'rules' must be a list"):
            parse_flag("f", {"rules": {"name": "r"}})

    def test_round_trip_through_to_dict_preserves_behaviour(self):
        flag = Flag(
            "f",
            default="off",
            salt="s",
            subject_attribute="account_id",
            rules=(
                rule("a", Condition("country", "in", ["br", "pt"]), percentage=25),
                rule("b", variants=(Variant("x", 1, value=1), Variant("y", 2))),
            ),
        )
        rebuilt = parse_flag("f", flag.to_dict())
        context = {"account_id": "a1", "country": "br"}
        assert rebuilt.evaluate(context).to_dict() == flag.evaluate(context).to_dict()


class TestExplanations:
    def test_an_explanation_names_the_rule_once(self):
        flag = Flag("f", rules=(rule("staff", Condition("role", "equals", "s")),))
        text = flag.evaluate({"role": "s"}).explain()
        assert text.count("'staff'") == 1

    def test_an_explanation_carries_the_variant(self):
        flag = Flag("f", rules=(rule("r", variants=(Variant("blue", 1),)),))
        text = flag.evaluate({"user_id": "u1"}).explain()
        assert "blue" in text and "bucket" in text

    def test_describe_lists_every_rule(self):
        flag = Flag(
            "f",
            description="checkout rewrite",
            rules=(rule("a", Condition("age", "gte", 18)), rule("b", percentage=5)),
        )
        text = flag.describe()
        assert "checkout rewrite" in text
        assert "age is at least 18" in text
        assert "5% of them" in text

    def test_describe_says_when_there_are_no_rules(self):
        assert "always the default" in Flag("f").describe()

    def test_describe_marks_a_disabled_flag(self):
        assert "OFF" in Flag("f", enabled=False).describe()


class TestWithRule:
    def test_with_rule_appends_without_mutating(self):
        flag = Flag("f", rules=(rule("a"),))
        grown = flag.with_rule(rule("b"))
        assert [r.name for r in grown.rules] == ["a", "b"]
        assert [r.name for r in flag.rules] == ["a"]

    def test_with_rule_can_insert_first(self):
        flag = Flag("f", rules=(rule("a"),))
        assert [r.name for r in flag.with_rule(rule("b"), at=0).rules] == ["b", "a"]


class TestExplanationsDoNotRepeat:
    """An explanation that says the same thing twice is harder to scan."""

    def test_the_bucket_appears_once(self):
        flag = Flag(
            "f",
            rules=(Rule(name="ramp", percentage=30),),
        )
        for key in [f"user-{i}" for i in range(20)]:
            text = flag.evaluate({"user_id": key}).explain()
            assert text.count("bucket") == 1, text


class TestDescribeVariants:
    def test_a_split_does_not_claim_a_value_it_never_serves(self):
        """The variants supply the value; the rule's own value is unused."""
        flag = Flag(
            "f",
            rules=(rule("split", variants=(Variant("a", 2), Variant("b", 1))),),
        )
        text = flag.describe()
        assert "split a=2, b=1" in text
        assert "->" not in text

    def test_a_plain_rule_still_shows_its_value(self):
        flag = Flag("f", rules=(rule("r", value="x"),))
        assert "-> 'x'" in flag.describe()

"""Conditions: typed comparison, and absence never matching."""

from datetime import date, datetime

import pytest

from feature_flags import Condition, ConditionError, parse_condition


class TestEquality:
    def test_equal_values_match(self):
        assert Condition("country", "equals", "br").matches({"country": "br"})

    def test_different_values_do_not_match(self):
        assert not Condition("country", "equals", "br").matches({"country": "pt"})

    def test_not_equals_inverts(self):
        condition = Condition("country", "not_equals", "br")
        assert condition.matches({"country": "pt"})
        assert not condition.matches({"country": "br"})

    def test_true_does_not_equal_one(self):
        """A boolean attribute compared with a number is a mistake in the rule.

        Python says ``True == 1``; a flag must not, or a rule written for a
        count silently fires for a flag.
        """
        assert not Condition("n", "equals", 1).matches({"n": True})
        assert not Condition("n", "equals", True).matches({"n": 1})

    def test_booleans_still_compare_with_booleans(self):
        assert Condition("beta", "equals", True).matches({"beta": True})
        assert not Condition("beta", "equals", True).matches({"beta": False})


class TestMissingAttributes:
    """Absence is not a value, so nothing compares equal to it."""

    @pytest.mark.parametrize(
        "operator,value",
        [
            ("equals", "br"),
            ("not_equals", "br"),
            ("in", ["br"]),
            ("not_in", ["br"]),
            ("contains", "b"),
            ("not_contains", "b"),
            ("matches", "*"),
            ("not_matches", "*"),
            ("gte", 1),
            ("lt", 1),
            ("version_gte", "1.0"),
        ],
    )
    def test_no_operator_matches_a_missing_attribute(self, operator, value):
        condition = Condition("country", operator, value)
        assert not condition.matches({})

    def test_negated_operators_are_the_dangerous_case(self):
        """``country != "br"`` must not hold for a context with no country.

        Otherwise a rollout limited to one country escapes through every
        caller that forgot to populate the field.
        """
        assert not Condition("country", "not_equals", "br").matches({"plan": "pro"})
        assert not Condition("country", "not_in", ["br"]).matches({"plan": "pro"})

    def test_explicit_none_is_also_absence(self):
        assert not Condition("country", "not_equals", "br").matches({"country": None})


class TestMembership:
    def test_in_matches_a_member(self):
        assert Condition("country", "in", ["br", "pt"]).matches({"country": "pt"})

    def test_in_rejects_a_non_member(self):
        assert not Condition("country", "in", ["br", "pt"]).matches({"country": "us"})

    def test_in_accepts_any_collection(self):
        for collection in ([1, 2], (1, 2), {1, 2}, frozenset({1, 2})):
            assert Condition("n", "in", collection).matches({"n": 2})

    def test_in_needs_a_collection(self):
        with pytest.raises(ConditionError, match="collection"):
            Condition("country", "in", "br")

    def test_unhashable_context_value_does_not_crash(self):
        assert not Condition("x", "in", [1, 2]).matches({"x": ["a"]})

    def test_contains_looks_inside_the_context_value(self):
        assert Condition("tags", "contains", "beta").matches(
            {"tags": ["alpha", "beta"]}
        )
        assert not Condition("tags", "contains", "beta").matches({"tags": ["alpha"]})

    def test_contains_on_a_string_is_a_substring(self):
        assert Condition("email", "contains", "@corp.").matches(
            {"email": "a@corp.example"}
        )

    def test_contains_against_a_scalar_does_not_match(self):
        assert not Condition("n", "contains", 1).matches({"n": 5})


class TestOrdering:
    def test_numeric_comparison(self):
        assert Condition("age", "gte", 18).matches({"age": 18})
        assert not Condition("age", "gte", 18).matches({"age": 17})
        assert Condition("age", "lt", 18).matches({"age": 17})

    def test_int_and_float_compare(self):
        assert Condition("score", "gt", 1).matches({"score": 1.5})

    def test_string_against_number_does_not_match(self):
        """A coerced comparison is how ``"10" < "9"`` turns a flag off."""
        assert not Condition("version", "gte", 5).matches({"version": "5"})
        assert not Condition("version", "gte", "5").matches({"version": 5})

    def test_strings_are_not_ordered_at_all(self):
        assert not Condition("v", "gt", "a").matches({"v": "b"})

    def test_datetimes_compare(self):
        assert Condition("seen", "gte", datetime(2024, 1, 1)).matches(
            {"seen": datetime(2024, 6, 1)}
        )

    def test_date_against_datetime_does_not_match(self):
        assert not Condition("seen", "gte", date(2024, 1, 1)).matches(
            {"seen": datetime(2024, 6, 1)}
        )

    def test_bool_is_not_ordered_against_a_number(self):
        assert not Condition("n", "gte", 1).matches({"n": True})


class TestSemanticVersions:
    @pytest.mark.parametrize(
        "actual,expected,result",
        [
            ("1.2.3", "1.2.0", True),
            ("1.2.0", "1.2.3", False),
            ("2.0", "1.9.9", True),
            ("10.0.0", "9.0.0", True),
            ("v1.2.3", "1.2.3", True),
            ("1.2.3-beta.1", "1.2.3", True),
            ("1", "1.0.0", True),
        ],
    )
    def test_version_gte(self, actual, expected, result):
        condition = Condition("app_version", "version_gte", expected)
        assert condition.matches({"app_version": actual}) is result

    def test_ten_is_above_nine(self):
        """The whole reason versions get their own operator."""
        assert Condition("v", "version_gte", "9.0.0").matches({"v": "10.0.0"})
        assert not Condition("v", "gte", "9.0.0").matches({"v": "10.0.0"})

    def test_version_lt(self):
        assert Condition("v", "version_lt", "2.0.0").matches({"v": "1.9.9"})
        assert not Condition("v", "version_lt", "2.0.0").matches({"v": "2.0.0"})

    def test_unparsable_version_does_not_match(self):
        assert not Condition("v", "version_gte", "1.0").matches({"v": "nightly"})


class TestPatterns:
    def test_glob_matches(self):
        assert Condition("host", "matches", "*.example.com").matches(
            {"host": "api.example.com"}
        )
        assert not Condition("host", "matches", "*.example.com").matches(
            {"host": "example.com"}
        )

    def test_glob_is_case_sensitive(self):
        assert not Condition("host", "matches", "*.EXAMPLE.com").matches(
            {"host": "api.example.com"}
        )

    def test_regex_metacharacters_are_literal(self):
        """A glob, not a regular expression: ``.+`` is not "anything"."""
        assert not Condition("host", "matches", ".+").matches({"host": "abc"})

    def test_starts_and_ends_with(self):
        assert Condition("email", "ends_with", "@corp.com").matches(
            {"email": "a@corp.com"}
        )
        assert Condition("path", "starts_with", "/admin").matches(
            {"path": "/admin/users"}
        )


class TestValidation:
    def test_unknown_operator_lists_the_known_ones(self):
        with pytest.raises(ConditionError) as info:
            Condition("x", "approximately", 1)
        assert "version_gte" in str(info.value)

    def test_empty_attribute_is_rejected(self):
        with pytest.raises(ConditionError, match="attribute name"):
            Condition("", "equals", 1)

    def test_parse_requires_attribute(self):
        with pytest.raises(ConditionError, match="'attribute'"):
            parse_condition({"operator": "equals", "value": 1})

    def test_parse_requires_operator(self):
        with pytest.raises(ConditionError, match="'operator'"):
            parse_condition({"attribute": "country"})

    def test_parse_rejects_unknown_keys(self):
        """A typo in a config key must not be silently ignored."""
        with pytest.raises(ConditionError, match="unknown condition keys: op"):
            parse_condition({"attribute": "c", "operator": "equals", "op": "x"})

    def test_parse_round_trips_through_to_dict(self):
        condition = Condition("country", "in", ["br", "pt"])
        assert parse_condition(condition.to_dict()).matches({"country": "br"})


class TestDescribe:
    def test_describe_reads_as_a_phrase(self):
        assert Condition("age", "gte", 18).describe() == "age is at least 18"

    def test_describe_truncates_long_member_lists(self):
        condition = Condition("country", "in", [f"c{i}" for i in range(10)])
        text = condition.describe()
        assert "+6 more" in text

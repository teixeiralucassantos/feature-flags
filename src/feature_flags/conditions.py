"""Targeting conditions: the part of a flag that looks at the context.

A condition is a single comparison between one attribute of the evaluation
context and a value fixed when the flag was written. Conditions never look
at the clock, never look at randomness, and never look at anything but the
context they are handed, which is what makes a rule evaluation reproducible
from its inputs alone.

Two decisions here are worth stating, because the obvious alternatives are
both wrong in ways that are hard to see from the call site.

A *missing* attribute never matches. Not even ``not_equals``, and not even
``not_in``. The tempting reading is that ``country != "br"`` should hold for
a context with no country at all, but a flag that turns itself on for every
request whose context was built incompletely is the worst possible failure
mode: the rollout you carefully limited to one country escapes through every
caller that forgot a field. Absence is not a value, so no comparison with a
value succeeds.

Comparisons are *typed*, and a type mismatch is a non-match rather than an
error or a coercion. ``version >= 5`` against the string ``"5"`` does not
match, because the day it coerces is the day ``"10" < "9"`` silently turns a
flag off for every user on the newest build.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Callable, Iterable, Mapping, Sequence

__all__ = [
    "Condition",
    "ConditionError",
    "OPERATORS",
    "describe_operator",
    "parse_condition",
]


class ConditionError(ValueError):
    """A condition that cannot be built, as opposed to one that does not match."""


#: Types that may be compared with ``<``, ``<=``, ``>`` and ``>=``. Strings
#: are deliberately absent: lexicographic comparison of version-like strings
#: is a bug generator, and semantic versions get their own operator.
_ORDERED = (int, float, datetime, date)

_SEMVER = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?\s*$")


def _semver_key(value: Any) -> tuple[int, int, int] | None:
    """Parse a dotted version into a comparable tuple, or ``None``."""
    if isinstance(value, (int, float)):
        return (int(value), 0, 0)
    if not isinstance(value, str):
        return None
    match = _SEMVER.match(value)
    if match is None:
        return None
    major, minor, patch = match.groups()
    return (int(major), int(minor or 0), int(patch or 0))


def _same_kind(left: Any, right: Any) -> bool:
    """Whether two values may be ordered against each other.

    ``bool`` is excluded from the numeric family on purpose. Python says
    ``True == 1``, but a flag comparing a boolean attribute with a number is
    a mistake in the rule, not an intent to compare.
    """
    if isinstance(left, bool) or isinstance(right, bool):
        return False
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return True
    return type(left) is type(right)


def _as_set(value: Any) -> frozenset[Any] | None:
    if isinstance(value, (str, bytes)):
        return None
    if isinstance(value, Iterable):
        try:
            return frozenset(value)
        except TypeError:
            return None
    return None


def _op_equals(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return actual == expected


def _op_in(actual: Any, expected: Any) -> bool:
    members = _as_set(expected)
    if members is None:
        return False
    try:
        return actual in members
    except TypeError:
        return False


def _op_contains(actual: Any, expected: Any) -> bool:
    """The context value is a collection (or string) holding the expected one."""
    if isinstance(actual, str):
        return isinstance(expected, str) and expected in actual
    members = _as_set(actual)
    if members is None:
        return False
    try:
        return expected in members
    except TypeError:
        return False


def _ordered(compare: Callable[[Any, Any], bool]) -> Callable[[Any, Any], bool]:
    def operator(actual: Any, expected: Any) -> bool:
        if not isinstance(actual, _ORDERED) or not isinstance(expected, _ORDERED):
            return False
        if not _same_kind(actual, expected):
            return False
        return compare(actual, expected)

    return operator


def _semver(compare: Callable[[Any, Any], bool]) -> Callable[[Any, Any], bool]:
    def operator(actual: Any, expected: Any) -> bool:
        left, right = _semver_key(actual), _semver_key(expected)
        if left is None or right is None:
            return False
        return compare(left, right)

    return operator


def _op_matches(actual: Any, expected: Any) -> bool:
    """Shell-style glob, not a regular expression.

    Flag rules are written by people who want ``*.example.com``, and a regular
    expression accepted from a configuration file is an easy denial of service.
    """
    if not isinstance(actual, str) or not isinstance(expected, str):
        return False
    return fnmatch.fnmatchcase(actual, expected)


def _op_starts_with(actual: Any, expected: Any) -> bool:
    return (
        isinstance(actual, str)
        and isinstance(expected, str)
        and actual.startswith(expected)
    )


def _op_ends_with(actual: Any, expected: Any) -> bool:
    return (
        isinstance(actual, str)
        and isinstance(expected, str)
        and actual.endswith(expected)
    )


#: Every operator, by name. Each takes ``(actual, expected)`` and returns a
#: plain bool; none of them raise, because a rule that cannot be evaluated is
#: a rule that does not match, and an exception here would take down the
#: request rather than the feature.
OPERATORS: dict[str, Callable[[Any, Any], bool]] = {
    "equals": _op_equals,
    "not_equals": lambda a, e: not _op_equals(a, e),
    "in": _op_in,
    "not_in": lambda a, e: not _op_in(a, e),
    "contains": _op_contains,
    "not_contains": lambda a, e: not _op_contains(a, e),
    "matches": _op_matches,
    "not_matches": lambda a, e: not _op_matches(a, e),
    "starts_with": _op_starts_with,
    "ends_with": _op_ends_with,
    "gt": _ordered(lambda a, e: a > e),
    "gte": _ordered(lambda a, e: a >= e),
    "lt": _ordered(lambda a, e: a < e),
    "lte": _ordered(lambda a, e: a <= e),
    "version_gte": _semver(lambda a, e: a >= e),
    "version_lt": _semver(lambda a, e: a < e),
}

_DESCRIPTIONS = {
    "equals": "is",
    "not_equals": "is not",
    "in": "is one of",
    "not_in": "is none of",
    "contains": "contains",
    "not_contains": "does not contain",
    "matches": "matches",
    "not_matches": "does not match",
    "starts_with": "starts with",
    "ends_with": "ends with",
    "gt": "is greater than",
    "gte": "is at least",
    "lt": "is less than",
    "lte": "is at most",
    "version_gte": "is version",
    "version_lt": "is below version",
}


def describe_operator(name: str) -> str:
    """A human phrase for an operator, for explanations and error messages."""
    return _DESCRIPTIONS.get(name, name)


@dataclass(frozen=True)
class Condition:
    """One comparison against one context attribute."""

    attribute: str
    operator: str
    value: Any = None

    def __post_init__(self) -> None:
        if not self.attribute:
            raise ConditionError("a condition needs an attribute name")
        if self.operator not in OPERATORS:
            known = ", ".join(sorted(OPERATORS))
            raise ConditionError(
                f"unknown operator {self.operator!r}; known operators: {known}"
            )
        if self.operator in {"in", "not_in"} and _as_set(self.value) is None:
            raise ConditionError(
                f"operator {self.operator!r} needs a collection of values, "
                f"got {type(self.value).__name__}"
            )

    def matches(self, context: Mapping[str, Any]) -> bool:
        """Whether ``context`` satisfies this condition.

        A context missing the attribute never matches, whatever the operator.
        """
        if self.attribute not in context:
            return False
        actual = context[self.attribute]
        if actual is None:
            return False
        return OPERATORS[self.operator](actual, self.value)

    def describe(self) -> str:
        if self.operator in {"in", "not_in"}:
            members = sorted((str(item) for item in self.value))
            shown = ", ".join(members[:4])
            if len(members) > 4:
                shown += f", +{len(members) - 4} more"
            return f"{self.attribute} {describe_operator(self.operator)} [{shown}]"
        return (
            f"{self.attribute} {describe_operator(self.operator)} {self.value!r}"
        )

    def to_dict(self) -> dict[str, Any]:
        value = self.value
        if isinstance(value, frozenset) or isinstance(value, set):
            value = sorted(value, key=str)
        return {
            "attribute": self.attribute,
            "operator": self.operator,
            "value": value,
        }


def parse_condition(raw: Mapping[str, Any]) -> Condition:
    """Build a condition from a plain mapping, as read from configuration."""
    if "attribute" not in raw:
        raise ConditionError("a condition needs an 'attribute' key")
    if "operator" not in raw:
        raise ConditionError(
            f"condition on {raw['attribute']!r} needs an 'operator' key"
        )
    unknown = set(raw) - {"attribute", "operator", "value"}
    if unknown:
        raise ConditionError(
            f"unknown condition keys: {', '.join(sorted(unknown))}"
        )
    return Condition(
        attribute=str(raw["attribute"]),
        operator=str(raw["operator"]),
        value=raw.get("value"),
    )

"""Flags, rules, and the evaluation that turns a context into a decision.

A flag is an ordered list of rules over a default. Evaluation walks the rules
in order, takes the first whose conditions all match, and falls back to the
default when none do. The order is the author's, preserved exactly, because
"first match wins" is only predictable if the order is the one written down.

Every decision carries its own explanation. A flag that can only answer
"true" leaves an operator guessing which of eleven rules fired, and that
guess is usually wrong; a decision that names the rule, the bucket and the
reason is the difference between a five-minute investigation and an hour of
adding log statements to production.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping, Sequence

from .conditions import Condition, ConditionError, parse_condition
from .rollout import BUCKETS, Variant, bucket_of, in_rollout, pick_variant

__all__ = [
    "Decision",
    "Flag",
    "FlagError",
    "Rule",
    "parse_flag",
]


class FlagError(ValueError):
    """A flag definition that cannot be built."""


@dataclass(frozen=True)
class Decision:
    """The outcome of evaluating one flag against one context."""

    flag: str
    value: Any
    reason: str
    rule: str | None = None
    variant: str | None = None
    bucket: int | None = None
    default: bool = False

    def __bool__(self) -> bool:
        """So ``if flags.is_enabled(...)`` and ``if decision:`` agree.

        A decision whose value is not a bool is truthy on the value's own
        terms, which is what a string or numeric variant should do.
        """
        return bool(self.value)

    def explain(self) -> str:
        """One line naming the value, the reason, and how it was reached.

        The rule is only appended when the reason does not already name it,
        so an explanation never reads "rule 'staff' matched, rule 'staff'".
        """
        detail = [self.reason]
        if self.rule and f"{self.rule!r}" not in self.reason:
            detail.append(f"rule {self.rule!r}")
        if self.variant and f"{self.variant!r}" not in self.reason:
            detail.append(f"variant {self.variant!r}")
        if self.bucket is not None and "bucket" not in self.reason:
            detail.append(f"bucket {self.bucket}")
        return f"{self.flag} = {self.value!r}  ({', '.join(detail)})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "flag": self.flag,
            "value": self.value,
            "reason": self.reason,
            "rule": self.rule,
            "variant": self.variant,
            "bucket": self.bucket,
            "default": self.default,
        }


@dataclass(frozen=True)
class Rule:
    """A set of conditions and what to serve when they all hold.

    All conditions must match: a rule is an AND. An OR is written as two
    rules, which keeps the structure flat enough to read in a diff. Nested
    boolean trees in a config file are how flag systems become unreviewable.
    """

    conditions: tuple[Condition, ...] = ()
    value: Any = True
    name: str = ""
    percentage: float | None = None
    variants: tuple[Variant, ...] = ()

    def __post_init__(self) -> None:
        if self.percentage is not None and not 0 <= self.percentage <= 100:
            raise FlagError(
                f"rule {self.name or '<unnamed>'!r} has percentage "
                f"{self.percentage}, which is outside 0..100"
            )
        if self.variants and self.percentage is not None:
            raise FlagError(
                f"rule {self.name or '<unnamed>'!r} has both a percentage and "
                "variants; a weighted split already divides the traffic, so "
                "combining the two hides which one decided"
            )
        names = [variant.name for variant in self.variants]
        if len(set(names)) != len(names):
            raise FlagError(f"rule {self.name!r} has duplicate variant names")

    @property
    def label(self) -> str:
        return self.name or "<unnamed>"

    def matches(self, context: Mapping[str, Any]) -> bool:
        """Whether every condition holds. A rule with none matches everything."""
        return all(condition.matches(context) for condition in self.conditions)

    def describe(self) -> str:
        if self.conditions:
            body = " and ".join(c.describe() for c in self.conditions)
        else:
            body = "everyone"
        if self.percentage is not None:
            body += f", {self.percentage:g}% of them"
        if self.variants:
            split = ", ".join(f"{v.name}={v.weight:g}" for v in self.variants)
            # No "-> value" for a split: the variants supply the value, and
            # printing the rule's unused one claims the flag serves something
            # it never serves.
            return f"{self.label}: {body}, split {split}"
        return f"{self.label}: {body} -> {self.value!r}"

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "conditions": [c.to_dict() for c in self.conditions],
            "value": self.value,
        }
        if self.percentage is not None:
            data["percentage"] = self.percentage
        if self.variants:
            data["variants"] = [
                {"name": v.name, "weight": v.weight, "value": v.value}
                for v in self.variants
            ]
        return data


@dataclass(frozen=True)
class Flag:
    """A named flag: rules over a default, plus a kill switch."""

    key: str
    default: Any = False
    rules: tuple[Rule, ...] = ()
    enabled: bool = True
    off_value: Any = None
    description: str = ""
    subject_attribute: str = "user_id"
    salt: str = ""

    def __post_init__(self) -> None:
        if not self.key:
            raise FlagError("a flag needs a key")
        names = [rule.name for rule in self.rules if rule.name]
        if len(set(names)) != len(names):
            duplicate = next(n for n in names if names.count(n) > 1)
            raise FlagError(
                f"flag {self.key!r} has two rules named {duplicate!r}; rule "
                "names appear in decisions, so they have to identify one rule"
            )

    @property
    def bucket_salt(self) -> str:
        """What enters the digest alongside the subject key.

        Defaults to the flag key so two flags at the same percentage do not
        select the same subjects. An explicit salt is for the opposite case:
        two flags that are meant to move together, such as a backend change
        and the UI that depends on it.
        """
        return self.salt or self.key

    def subject_of(self, context: Mapping[str, Any]) -> str | None:
        value = context.get(self.subject_attribute)
        if value is None:
            return None
        return str(value)

    def evaluate(self, context: Mapping[str, Any] | None = None) -> Decision:
        """Decide this flag for ``context``."""
        context = dict(context or {})
        #: Remembered so the fallback decision can still report it. A subject
        #: that fell outside every rollout is the single most common thing an
        #: operator asks about, and "no rule matched" with no bucket gives
        #: them nothing to check the threshold against.
        last_bucket: int | None = None
        missed: list[str] = []
        if not self.enabled:
            # The kill switch serves ``off_value`` when one was given, and
            # otherwise the default. Those differ: a flag whose default is
            # True needs an off value of False, or turning it off does
            # nothing, which is a trap worth making explicit in the config.
            value = self.off_value if self.off_value is not None else self.default
            return Decision(
                flag=self.key, value=value, reason="flag is off", default=True
            )

        for rule in self.rules:
            if not rule.matches(context):
                continue
            if rule.percentage is not None or rule.variants:
                subject = self.subject_of(context)
                if subject is None:
                    # A percentage with nothing to bucket on cannot be
                    # answered consistently, and guessing with randomness
                    # would make the same request flap between answers. The
                    # honest result is the default, said out loud.
                    return Decision(
                        flag=self.key,
                        value=self.default,
                        reason=(
                            f"rule {rule.label!r} matched but the context has "
                            f"no {self.subject_attribute!r} to bucket on"
                        ),
                        rule=rule.name or None,
                        default=True,
                    )
                bucket = bucket_of(self.bucket_salt, subject)
                last_bucket = bucket
                if rule.variants:
                    variant = pick_variant(
                        self.bucket_salt, subject, rule.variants
                    )
                    if variant is None:
                        return Decision(
                            flag=self.key,
                            value=self.default,
                            reason=(
                                f"rule {rule.label!r} matched but every "
                                "variant has weight zero"
                            ),
                            rule=rule.name or None,
                            bucket=bucket,
                            default=True,
                        )
                    return Decision(
                        flag=self.key,
                        value=variant.value if variant.value is not None else variant.name,
                        reason=f"rule {rule.label!r} matched, variant assigned",
                        rule=rule.name or None,
                        variant=variant.name,
                        bucket=bucket,
                    )
                if not in_rollout(self.bucket_salt, subject, rule.percentage):
                    # Falling outside the percentage is not a match, and the
                    # next rule gets its turn. Treating it as a match that
                    # serves the default would make a narrow rule shadow
                    # every broader rule below it.
                    missed.append(f"{rule.label} ({rule.percentage:g}%)")
                    continue
                return Decision(
                    flag=self.key,
                    value=rule.value,
                    reason=(
                        f"rule {rule.label!r} matched, inside "
                        f"{rule.percentage:g}% rollout"
                    ),
                    rule=rule.name or None,
                    bucket=bucket,
                )
            return Decision(
                flag=self.key,
                value=rule.value,
                reason=f"rule {rule.label!r} matched",
                rule=rule.name or None,
            )

        reason = "no rule matched"
        if missed:
            reason = (
                "no rule matched; outside the rollout of "
                + ", ".join(missed)
                + f" at bucket {last_bucket} of {BUCKETS}"
            )
        return Decision(
            flag=self.key,
            value=self.default,
            reason=reason,
            bucket=last_bucket,
            default=True,
        )

    def describe(self) -> str:
        lines = [f"{self.key} (default {self.default!r})"]
        if self.description:
            lines.append(f"  {self.description}")
        if not self.enabled:
            lines.append("  OFF")
        for rule in self.rules:
            lines.append(f"  - {rule.describe()}")
        if not self.rules:
            lines.append("  - no rules; always the default")
        return "\n".join(lines)

    def with_rule(self, rule: Rule, *, at: int | None = None) -> "Flag":
        """A copy with one more rule, inserted at ``at`` or appended."""
        rules = list(self.rules)
        rules.insert(len(rules) if at is None else at, rule)
        return replace(self, rules=tuple(rules))

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "key": self.key,
            "default": self.default,
            "enabled": self.enabled,
            "rules": [rule.to_dict() for rule in self.rules],
        }
        if self.off_value is not None:
            data["off_value"] = self.off_value
        if self.description:
            data["description"] = self.description
        if self.subject_attribute != "user_id":
            data["subject_attribute"] = self.subject_attribute
        if self.salt:
            data["salt"] = self.salt
        return data


def _parse_variants(raw: Any, rule_name: str) -> tuple[Variant, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise FlagError(f"rule {rule_name!r}: 'variants' must be a list")
    variants = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise FlagError(f"rule {rule_name!r}: each variant must be a mapping")
        if "name" not in item:
            raise FlagError(f"rule {rule_name!r}: a variant needs a 'name'")
        try:
            weight = float(item.get("weight", 1))
        except (TypeError, ValueError):
            raise FlagError(
                f"rule {rule_name!r}: variant {item['name']!r} has a "
                f"non-numeric weight {item.get('weight')!r}"
            ) from None
        variants.append(
            Variant(name=str(item["name"]), weight=weight, value=item.get("value"))
        )
    return tuple(variants)


def _parse_rule(raw: Mapping[str, Any], index: int) -> Rule:
    name = str(raw.get("name", f"rule-{index + 1}"))
    unknown = set(raw) - {"name", "conditions", "value", "percentage", "variants"}
    if unknown:
        raise FlagError(
            f"rule {name!r} has unknown keys: {', '.join(sorted(unknown))}"
        )
    raw_conditions = raw.get("conditions", [])
    if isinstance(raw_conditions, Mapping):
        raw_conditions = [raw_conditions]
    conditions = []
    for item in raw_conditions:
        if not isinstance(item, Mapping):
            raise FlagError(f"rule {name!r}: each condition must be a mapping")
        try:
            conditions.append(parse_condition(item))
        except ConditionError as error:
            raise FlagError(f"rule {name!r}: {error}") from None
    percentage = raw.get("percentage")
    return Rule(
        conditions=tuple(conditions),
        value=raw.get("value", True),
        name=name,
        percentage=None if percentage is None else float(percentage),
        variants=_parse_variants(raw["variants"], name) if "variants" in raw else (),
    )


def parse_flag(key: str, raw: Mapping[str, Any]) -> Flag:
    """Build a flag from a plain mapping, as read from configuration."""
    if not isinstance(raw, Mapping):
        raise FlagError(f"flag {key!r} must be a mapping, got {type(raw).__name__}")
    unknown = set(raw) - {
        "key",
        "default",
        "enabled",
        "rules",
        "off_value",
        "description",
        "subject_attribute",
        "salt",
    }
    if unknown:
        raise FlagError(
            f"flag {key!r} has unknown keys: {', '.join(sorted(unknown))}"
        )
    raw_rules = raw.get("rules", [])
    if not isinstance(raw_rules, Sequence) or isinstance(raw_rules, (str, bytes)):
        raise FlagError(f"flag {key!r}: 'rules' must be a list")
    return Flag(
        key=key,
        default=raw.get("default", False),
        rules=tuple(_parse_rule(item, i) for i, item in enumerate(raw_rules)),
        enabled=bool(raw.get("enabled", True)),
        off_value=raw.get("off_value"),
        description=str(raw.get("description", "")),
        subject_attribute=str(raw.get("subject_attribute", "user_id")),
        salt=str(raw.get("salt", "")),
    )

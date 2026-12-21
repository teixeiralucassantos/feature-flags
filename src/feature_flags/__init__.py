"""Feature flags with targeting rules, deterministic rollout and overrides."""

from .conditions import Condition, ConditionError, OPERATORS, parse_condition
from .flag import Decision, Flag, FlagError, Rule, parse_flag
from .rollout import BUCKETS, Variant, bucket_of, in_rollout, pick_variant
from .store import FlagSet, FlagSetError, load_flag_file, load_flags
from .client import FlagClient, Override

__version__ = "0.1.0"

__all__ = [
    "BUCKETS",
    "Condition",
    "ConditionError",
    "Decision",
    "Flag",
    "FlagClient",
    "FlagError",
    "FlagSet",
    "FlagSetError",
    "OPERATORS",
    "Override",
    "Rule",
    "Variant",
    "bucket_of",
    "in_rollout",
    "load_flag_file",
    "load_flags",
    "parse_condition",
    "parse_flag",
    "pick_variant",
]

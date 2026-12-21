"""Deterministic bucketing: which side of a percentage a subject falls on.

A percentage rollout has to answer the same question the same way every time,
on every process, in every language, for months. That rules out ``random``
and it rules out ``hash()``, whose results differ between runs. Here the
bucket is a stable digest of the salt and the subject key.

Three properties this module exists to guarantee:

**Stability.** The same (salt, key) always lands in the same bucket, in this
process and the next one.

**Monotonicity.** Raising a rollout from 10% to 20% never turns the feature
off for anyone who had it at 10%. The bucket does not depend on the
percentage, so growing the threshold only ever adds subjects. Ramping down
does the reverse, and removes only the most recently added.

**Independence.** Two flags at 10% do not hit the same 10% of users. Each
flag's salt enters the digest, so their buckets are uncorrelated — otherwise
one unlucky cohort receives every experiment at once and their experience
bears no resemblance to anybody else's.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

__all__ = ["BUCKETS", "Variant", "bucket_of", "pick_variant", "in_rollout"]

#: The bucket space. Ten thousand rather than a hundred so a rollout can be
#: expressed to two decimal places; 0.01% of a large user base is still a
#: meaningful canary.
BUCKETS = 10_000


def bucket_of(salt: str, key: str) -> int:
    """The bucket in ``range(BUCKETS)`` for ``key`` under ``salt``.

    Uses SHA-256 rather than a faster non-cryptographic hash purely because
    it is specified identically everywhere, so a service in another language
    can reproduce these buckets exactly.
    """
    digest = hashlib.sha256(f"{salt}:{key}".encode("utf-8")).digest()
    # 8 bytes is far more entropy than 10,000 buckets need; the modulo bias
    # across a 64-bit space is around 1 part in 10^15 and not worth avoiding.
    return int.from_bytes(digest[:8], "big") % BUCKETS


def in_rollout(salt: str, key: str, percentage: float) -> bool:
    """Whether ``key`` is inside a ``percentage`` rollout.

    ``0`` is nobody and ``100`` is everybody, both exactly: a rollout left at
    zero must not leak to the one subject whose bucket is zero, and a rollout
    at a hundred must not exclude the one whose bucket is the last.
    """
    if percentage <= 0:
        return False
    if percentage >= 100:
        return True
    threshold = percentage / 100 * BUCKETS
    return bucket_of(salt, key) < threshold


@dataclass(frozen=True)
class Variant:
    """One arm of a multi-variant flag."""

    name: str
    weight: float
    value: Any = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("a variant needs a name")
        if self.weight < 0:
            raise ValueError(
                f"variant {self.name!r} has a negative weight {self.weight}"
            )


def pick_variant(
    salt: str, key: str, variants: Sequence[Variant]
) -> Variant | None:
    """Choose a variant for ``key``, weighted by ``weight``.

    Weights are relative, not required to total a hundred: a 1/1/2 split is
    expressed as it is meant, and nobody has to recompute every weight to add
    a fourth arm. Variants are walked in the order given, so the boundary
    between arms is stable as long as the earlier arms are unchanged — adding
    an arm at the end reshuffles only the subjects it takes.

    Returns ``None`` when every weight is zero, which is how a flag says "no
    variant" without a sentinel arm.
    """
    total = sum(variant.weight for variant in variants)
    if total <= 0:
        return None
    position = bucket_of(salt, key) / BUCKETS * total
    cumulative = 0.0
    for variant in variants:
        cumulative += variant.weight
        if position < cumulative:
            return variant
    # Only reachable through floating-point error at the very top of the
    # range; the last non-empty arm is the honest answer.
    for variant in reversed(variants):
        if variant.weight > 0:
            return variant
    return None

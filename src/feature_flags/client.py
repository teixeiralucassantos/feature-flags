"""The object application code holds: a flag set plus overrides and defaults.

Everything here exists so that a caller can ask one short question and get an
answer that never raises. A flag system that throws when a key is missing or
a context is odd makes every call site defensive, and the defensive version
is usually ``try: ... except: return False``, which is the same as having no
flag system at all but harder to read.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .flag import Decision, Flag
from .store import FlagSet, load_flags

__all__ = ["FlagClient", "Override"]


@dataclass(frozen=True)
class Override:
    """A forced value for a flag, optionally only for one subject."""

    value: Any
    subject: str | None = None
    note: str = ""


class FlagClient:
    """Evaluate flags, with overrides and a default for unknown keys.

    Overrides exist for the two cases that always come up: a support engineer
    pinning a flag for one account to reproduce a report, and a test that
    needs a flag on without writing a config file. They are kept out of the
    flag set itself so that reloading configuration does not silently discard
    them, and so a dump can show what is forced and what is configured.
    """

    def __init__(
        self,
        flags: FlagSet | Mapping[str, Any] | None = None,
        *,
        context: Mapping[str, Any] | None = None,
        unknown_default: Any = False,
    ) -> None:
        if flags is None:
            flags = FlagSet(flags={})
        elif not isinstance(flags, FlagSet):
            flags = load_flags(flags)
        self._flags = flags
        self._base_context = dict(context or {})
        self._unknown_default = unknown_default
        self._overrides: dict[str, Override] = {}
        self._lock = threading.RLock()

    # -- configuration -------------------------------------------------

    @property
    def flags(self) -> FlagSet:
        with self._lock:
            return self._flags

    def replace_flags(self, flags: FlagSet | Mapping[str, Any]) -> None:
        """Swap the whole flag set, keeping overrides and base context.

        Validation happens before the swap, so a bad reload leaves the old
        configuration serving traffic instead of emptying it.
        """
        if not isinstance(flags, FlagSet):
            flags = load_flags(flags)
        with self._lock:
            self._flags = flags

    def set_base_context(self, **attributes: Any) -> None:
        """Attributes merged into every evaluation, such as the environment."""
        with self._lock:
            self._base_context.update(attributes)

    # -- overrides -----------------------------------------------------

    def override(
        self, key: str, value: Any, *, subject: str | None = None, note: str = ""
    ) -> None:
        with self._lock:
            self._overrides[key] = Override(value=value, subject=subject, note=note)

    def clear_override(self, key: str) -> bool:
        with self._lock:
            return self._overrides.pop(key, None) is not None

    def clear_overrides(self) -> None:
        with self._lock:
            self._overrides.clear()

    def overrides(self) -> dict[str, Override]:
        with self._lock:
            return dict(self._overrides)

    # -- evaluation ----------------------------------------------------

    def _context_for(self, context: Mapping[str, Any] | None) -> dict[str, Any]:
        with self._lock:
            merged = dict(self._base_context)
        merged.update(context or {})
        return merged

    def evaluate(
        self, key: str, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> Decision:
        """Decide one flag. Never raises.

        Keyword attributes are merged over ``context``, so the common call is
        ``evaluate("new-checkout", user_id="u1", country="br")``.
        """
        merged = self._context_for(context)
        merged.update(attributes)
        with self._lock:
            flags, overrides = self._flags, dict(self._overrides)
        return self._decide(flags, overrides, key, merged)

    def _decide(
        self,
        flags: FlagSet,
        overrides: Mapping[str, Override],
        key: str,
        merged: Mapping[str, Any],
    ) -> Decision:
        """Decide one flag against one already-captured configuration.

        Taking the flag set and overrides as arguments is what lets
        :meth:`evaluate_all` answer every flag from a single version of the
        configuration. Re-reading them per key meant a reload between two
        flags produced a payload mixing both versions, which is exactly the
        inconsistency a bootstrap payload exists to avoid.
        """
        flag = flags.get(key)
        override = overrides.get(key)
        if override is not None:
            subject = None if flag is None else flag.subject_of(merged)
            if override.subject is None or override.subject == subject:
                reason = "overridden"
                if override.subject is not None:
                    reason = f"overridden for subject {override.subject!r}"
                if override.note:
                    reason = f"{reason}: {override.note}"
                return Decision(
                    flag=key, value=override.value, reason=reason, default=False
                )
        if flag is None:
            return Decision(
                flag=key,
                value=self._unknown_default,
                reason="no such flag",
                default=True,
            )
        return flag.evaluate(merged)

    def is_enabled(
        self, key: str, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> bool:
        """The boolean form, for the common ``if`` at a call site."""
        return bool(self.evaluate(key, context, **attributes))

    def value_of(
        self,
        key: str,
        context: Mapping[str, Any] | None = None,
        *,
        fallback: Any = None,
        **attributes: Any,
    ) -> Any:
        """The decided value, with a per-call fallback for an unknown flag."""
        decision = self.evaluate(key, context, **attributes)
        if decision.reason == "no such flag" and fallback is not None:
            return fallback
        return decision.value

    def variant_of(
        self, key: str, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> str | None:
        return self.evaluate(key, context, **attributes).variant

    def evaluate_all(
        self, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> dict[str, Decision]:
        """Every flag against one context, for a bootstrap payload or a dump."""
        merged = self._context_for(context)
        merged.update(attributes)
        with self._lock:
            flags, overrides = self._flags, dict(self._overrides)
        return {
            key: self._decide(flags, overrides, key, merged)
            for key in flags.keys()
        }

    def snapshot(
        self, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> dict[str, Any]:
        """Flag key to value, the shape a client application wants."""
        return {
            key: decision.value
            for key, decision in self.evaluate_all(context, **attributes).items()
        }

    def explain_all(
        self, context: Mapping[str, Any] | None = None, **attributes: Any
    ) -> str:
        decisions = self.evaluate_all(context, **attributes)
        if not decisions:
            return "no flags defined"
        width = max(len(key) for key in decisions)
        lines = []
        for key, decision in decisions.items():
            lines.append(f"{key:<{width}}  {decision.value!r:<10}  {decision.reason}")
        return "\n".join(lines)

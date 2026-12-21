"""Loading a set of flags, and saying everything wrong with it at once.

Configuration loaders that raise on the first problem turn a ten-mistake file
into ten edit-run cycles. This one collects every problem and reports them
together, because the person fixing a flag file wants the list, not the first
item of it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from .flag import Flag, FlagError, parse_flag

__all__ = ["FlagSet", "FlagSetError", "load_flags", "load_flag_file"]


class FlagSetError(ValueError):
    """One or more flags in a set could not be built."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        count = len(self.problems)
        noun = "problem" if count == 1 else "problems"
        body = "\n".join(f"  - {problem}" for problem in self.problems)
        super().__init__(f"{count} {noun} in the flag definitions:\n{body}")


@dataclass(frozen=True)
class FlagSet:
    """An immutable collection of flags, keyed by flag key."""

    flags: Mapping[str, Flag]

    def __getitem__(self, key: str) -> Flag:
        return self.flags[key]

    def __contains__(self, key: object) -> bool:
        return key in self.flags

    def __iter__(self) -> Iterator[Flag]:
        return iter(self.flags.values())

    def __len__(self) -> int:
        return len(self.flags)

    def get(self, key: str) -> Flag | None:
        return self.flags.get(key)

    def keys(self) -> list[str]:
        return sorted(self.flags)

    def describe(self) -> str:
        return "\n".join(flag.describe() for flag in self)

    def to_dict(self) -> dict[str, Any]:
        return {key: flag.to_dict() for key, flag in sorted(self.flags.items())}


def load_flags(raw: Mapping[str, Any]) -> FlagSet:
    """Build a flag set from a mapping of key to definition.

    Reports every malformed flag together rather than only the first.
    """
    if not isinstance(raw, Mapping):
        raise FlagSetError([f"the root must be a mapping of flag key to flag definition, got {type(raw).__name__}"])
    flags: dict[str, Flag] = {}
    problems: list[str] = []
    for key, definition in raw.items():
        try:
            flags[str(key)] = parse_flag(str(key), definition)
        except FlagError as error:
            problems.append(str(error))
    if problems:
        raise FlagSetError(problems)
    return FlagSet(flags=flags)


def load_flag_file(path: str | Path) -> FlagSet:
    """Read a JSON file of flag definitions.

    The ``flags`` key is unwrapped when present, so a file may carry other
    top-level metadata without every key being read as a flag.
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FlagSetError([f"no such flag file: {path}"]) from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise FlagSetError(
            [f"{path}: invalid JSON at line {error.lineno}: {error.msg}"]
        ) from None
    if isinstance(data, Mapping) and "flags" in data:
        data = data["flags"]
    try:
        return load_flags(data)
    except FlagSetError as error:
        raise FlagSetError([f"{path}: {problem}" for problem in error.problems]) from None

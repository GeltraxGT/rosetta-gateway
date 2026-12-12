"""Lossy-translation accounting.

Every adapter encode/decode returns a :class:`LossReport`. A field that does
not survive a translation must appear in the report — silent loss is a bug.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Set


class LossKind:
    """The four ways a field can fail to survive translation."""

    DROPPED = "dropped"      # field not carried by the wire form at all
    COERCED = "coerced"      # field carried but forced to another value
    TRUNCATED = "truncated"  # field carried partially
    DEFAULTED = "defaulted"  # wire form could not carry it; a default was used

    ALL = frozenset({DROPPED, COERCED, TRUNCATED, DEFAULTED})


@dataclass(frozen=True)
class LossEntry:
    field: str
    kind: str  # one of LossKind.*
    detail: str

    def __post_init__(self) -> None:
        if not isinstance(self.field, str) or not self.field:
            raise ValueError("field must be a non-empty str")
        if self.kind not in LossKind.ALL:
            raise ValueError(f"kind must be one of {sorted(LossKind.ALL)}, got {self.kind!r}")
        if not isinstance(self.detail, str):
            raise ValueError("detail must be str")

    def to_dict(self) -> Dict[str, str]:
        return {"field": self.field, "kind": self.kind, "detail": self.detail}


@dataclass(frozen=True)
class LossReport:
    entries: tuple[LossEntry, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        for entry in self.entries:
            if not isinstance(entry, LossEntry):
                raise ValueError("entries must be LossEntry instances")

    @property
    def lossless(self) -> bool:
        return not self.entries

    @property
    def fields(self) -> Set[str]:
        return {entry.field for entry in self.entries}

    def merge(self, other: "LossReport") -> "LossReport":
        """Combined report: this report's entries followed by ``other``'s."""
        if not isinstance(other, LossReport):
            raise ValueError("can only merge another LossReport")
        return LossReport(self.entries + other.entries)

    def to_dict(self) -> Dict[str, object]:
        return {
            "lossless": self.lossless,
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def of(cls, entries: Iterable[LossEntry]) -> "LossReport":
        return cls(tuple(entries))

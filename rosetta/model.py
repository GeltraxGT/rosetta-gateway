"""Canonical message model for Rosetta Gateway.

One frozen dataclass that every adapter translates to and from. Validation
runs in ``__post_init__`` so an invalid message cannot exist in-process;
adapters that receive invalid wire data raise ``AdapterError`` instead.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Iterable, Mapping, Optional, Tuple, Union

KINDS = frozenset({"request", "response", "event", "offer"})

HeaderPair = Tuple[str, str]
HeadersInput = Union[Iterable[HeaderPair], Mapping[str, str]]


def _check_no_crlf(value: str, what: str) -> None:
    if "\r" in value or "\n" in value:
        raise ValueError(f"{what} must not contain CR or LF: {value!r}")


def _check_optional_number(value, what: str, *, integer: bool = False) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{what} must be a number or None, got {type(value).__name__}")
    if integer and not isinstance(value, int):
        raise ValueError(f"{what} must be an int or None, got {type(value).__name__}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{what} must be finite, got {value!r}")
    if value < 0:
        raise ValueError(f"{what} must be >= 0, got {value!r}")


@dataclass(frozen=True)
class Message:
    """The canonical message every protocol form translates through."""

    id: str
    kind: str  # "request" | "response" | "event" | "offer"
    path: str  # resource path or topic
    headers: tuple[tuple[str, str], ...] = ()
    payload: bytes = b""
    priority: int = 5  # 0..9, higher = more urgent
    seq: int = 0
    deadline_ms: int | None = None
    max_staleness_s: float | None = None  # freshness budget (intent)
    min_change_pct: float | None = None  # freshness budget (intent)
    max_bytes: int | None = None  # negotiation budget (offer)
    quality_floor: float | None = None  # negotiation budget (offer)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise ValueError("id must be a non-empty str")
        _check_no_crlf(self.id, "id")
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}, got {self.kind!r}")
        if not isinstance(self.path, str) or not self.path:
            raise ValueError("path must be a non-empty str")
        _check_no_crlf(self.path, "path")
        if any(ch.isspace() for ch in self.path):
            raise ValueError(f"path must not contain whitespace: {self.path!r}")

        # Normalise headers to a tuple of (str, str) pairs. The dataclass is
        # frozen, so go through object.__setattr__.
        raw = self.headers
        if isinstance(raw, Mapping):
            raw = tuple(raw.items())
        try:
            pairs = tuple((name, value) for name, value in raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("headers must be an iterable of (name, value) pairs") from exc
        for name, value in pairs:
            if not isinstance(name, str) or not name:
                raise ValueError("header names must be non-empty str")
            if not isinstance(value, str):
                raise ValueError(f"header {name!r} value must be str")
            if any(ch.isspace() or ch == ":" for ch in name):
                raise ValueError(f"header name must not contain whitespace or ':': {name!r}")
            _check_no_crlf(name, "header name")
            _check_no_crlf(value, f"header {name!r} value")
        object.__setattr__(self, "headers", pairs)

        if not isinstance(self.payload, (bytes, bytearray)):
            raise ValueError(f"payload must be bytes, got {type(self.payload).__name__}")
        object.__setattr__(self, "payload", bytes(self.payload))

        if isinstance(self.priority, bool) or not isinstance(self.priority, int):
            raise ValueError("priority must be an int in 0..9")
        if not 0 <= self.priority <= 9:
            raise ValueError(f"priority must be in 0..9, got {self.priority}")
        if isinstance(self.seq, bool) or not isinstance(self.seq, int):
            raise ValueError("seq must be an int")
        if self.seq < 0:
            raise ValueError(f"seq must be >= 0, got {self.seq}")

        _check_optional_number(self.deadline_ms, "deadline_ms", integer=True)
        _check_optional_number(self.max_staleness_s, "max_staleness_s")
        _check_optional_number(self.min_change_pct, "min_change_pct")
        _check_optional_number(self.max_bytes, "max_bytes", integer=True)
        _check_optional_number(self.quality_floor, "quality_floor")

    def header(self, name: str) -> Optional[str]:
        """First header value matching ``name`` case-insensitively, or None."""
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None

    def with_headers(self, headers: HeadersInput) -> "Message":
        """A copy of this message with its headers replaced."""
        if isinstance(headers, Mapping):
            headers = tuple(headers.items())
        return replace(self, headers=tuple(headers))

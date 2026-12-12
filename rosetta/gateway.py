"""Gateway: translate between wire forms and measure fidelity."""

from __future__ import annotations

from typing import Tuple

from .adapters import get_adapter
from .loss import LossReport
from .model import Message

# Field weights for fidelity(). They sum to 1.0 and are a modelling choice,
# not a law: payload dominates, identity (id) is excluded because every
# adapter carries it.
WEIGHTS = {
    "payload": 0.30,
    "path": 0.15,
    "kind": 0.10,
    "headers": 0.15,
    "priority": 0.05,
    "seq": 0.05,
    "deadline_ms": 0.05,
    "max_staleness_s": 0.0375,  # freshness pair totals 0.075
    "min_change_pct": 0.0375,
    "max_bytes": 0.0375,        # budget pair totals 0.075
    "quality_floor": 0.0375,
}


def translate(data: bytes, src: str, dst: str) -> Tuple[bytes, LossReport]:
    """Decode ``data`` from the ``src`` form and encode it as ``dst``.

    The returned report merges decode-side and encode-side loss, so nothing
    either step dropped, coerced or defaulted is silent.
    """
    msg, decode_loss = get_adapter(src).decode(data)
    out, encode_loss = get_adapter(dst).encode(msg)
    return out, decode_loss.merge(encode_loss)


def round_trip(msg: Message, via: str) -> Tuple[Message, LossReport]:
    """Encode ``msg`` in the ``via`` form and decode it back, with loss."""
    adapter = get_adapter(via)
    data, encode_loss = adapter.encode(msg)
    recovered, decode_loss = adapter.decode(data)
    return recovered, encode_loss.merge(decode_loss)


def _headers_score(original: Message, recovered: Message) -> float:
    """1.0 on dict equality; otherwise proportional partial credit."""
    orig = dict(original.headers)
    rec = dict(recovered.headers)
    if orig == rec:
        return 1.0
    if not orig and not rec:
        return 1.0
    matched = sum(1 for key, value in orig.items() if rec.get(key) == value)
    return matched / max(len(orig), len(rec))


def fidelity(original: Message, recovered: Message) -> float:
    """Field-weighted similarity in [0, 1]; exact match per field.

    Headers earn proportional partial credit. ``id`` is excluded — identity
    is always carried, so it says nothing about translation quality.
    """
    score = 0.0
    for field, weight in WEIGHTS.items():
        if field == "headers":
            score += weight * _headers_score(original, recovered)
        elif getattr(original, field) == getattr(recovered, field):
            score += weight
    # Guard against float dust pushing an exact match a hair past 1.0.
    return min(1.0, max(0.0, score))

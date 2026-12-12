"""Rosetta Gateway: canonical message model + protocol adapters + loss accounting."""

from .adapters import (
    ADAPTERS,
    Adapter,
    AdapterError,
    BinaryAdapter,
    IntentAdapter,
    OfferAdapter,
    TextAdapter,
    get_adapter,
)
from .gateway import WEIGHTS, fidelity, round_trip, translate
from .loss import LossEntry, LossKind, LossReport
from .model import KINDS, Message

__all__ = [
    "ADAPTERS",
    "KINDS",
    "WEIGHTS",
    "Adapter",
    "AdapterError",
    "BinaryAdapter",
    "IntentAdapter",
    "LossEntry",
    "LossKind",
    "LossReport",
    "Message",
    "OfferAdapter",
    "TextAdapter",
    "fidelity",
    "get_adapter",
    "round_trip",
    "translate",
]

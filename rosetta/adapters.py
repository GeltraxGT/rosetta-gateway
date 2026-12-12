"""Protocol adapters: text, binary, intent and offer wire forms.

Each adapter implements ``encode(msg) -> (bytes, LossReport)`` and
``decode(data) -> (Message, LossReport)``.

Loss discipline (binding, see CONTRACT.md):

- Encode reports every set/non-default field the wire form cannot carry as
  ``dropped``, every forced value as ``coerced``, and every default the
  adapter fills in for an unset field as ``defaulted``.
- Decode reports every field the wire form cannot carry as ``defaulted``
  (the value the decoder had to invent), plus defaults for fields that were
  absent from the wire form.
- Binary carries everything and reports nothing; corrupt input raises
  :class:`AdapterError`.
"""

from __future__ import annotations

import json
import struct
from typing import Dict, List, Optional, Tuple

from .loss import LossEntry, LossKind, LossReport
from .model import Message


class AdapterError(Exception):
    """Wire data cannot be decoded, or a message cannot be encoded."""


# Defaults an adapter fills in when the canonical field is unset. These are
# a modelling choice, documented here and reported as ``defaulted`` loss.
DEFAULT_MAX_STALENESS_S = 60.0
DEFAULT_MIN_CHANGE_PCT = 1.0
DEFAULT_MAX_BYTES = 65536
DEFAULT_QUALITY_FLOOR = 0.5


def _dropped(entries: List[LossEntry], field: str, wire: str) -> None:
    entries.append(LossEntry(field, LossKind.DROPPED, f"{wire} form cannot carry {field}"))


def _defaulted(entries: List[LossEntry], field: str, value: object, wire: str) -> None:
    entries.append(
        LossEntry(field, LossKind.DEFAULTED, f"{wire} form cannot carry {field}; defaulted to {value!r}")
    )


class Adapter:
    """Base class documenting the adapter interface."""

    name: str = ""

    def encode(self, msg: Message) -> Tuple[bytes, LossReport]:  # pragma: no cover
        raise NotImplementedError

    def decode(self, data: bytes) -> Tuple[Message, LossReport]:  # pragma: no cover
        raise NotImplementedError


# --------------------------------------------------------------------------
# text: HTTP-like
# --------------------------------------------------------------------------

_RESERVED_TEXT_HEADERS = {"x-message-id", "x-seq"}


class TextAdapter(Adapter):
    """HTTP-like text form.

    Request/event/offer: ``GET SP path SP HTTP/1.1`` (event/offer coerced).
    Response: ``HTTP/1.1 200 OK SP path`` — the path rides after the reason
    phrase so it survives; a bare status line from elsewhere decodes with a
    defaulted path. ``X-Message-Id`` / ``X-Seq`` are the only extension
    headers. Priority, deadline and both budget pairs are dropped.
    """

    name = "text"

    def encode(self, msg: Message) -> Tuple[bytes, LossReport]:
        entries: List[LossEntry] = []
        if msg.kind == "response":
            first_line = f"HTTP/1.1 200 OK {msg.path}"
        else:
            first_line = f"GET {msg.path} HTTP/1.1"
            if msg.kind != "request":
                entries.append(
                    LossEntry("kind", LossKind.COERCED, f"text form coerces kind {msg.kind!r} to 'request'")
                )
        if msg.priority != 5:
            _dropped(entries, "priority", "text")
        for field in ("deadline_ms", "max_staleness_s", "min_change_pct", "max_bytes", "quality_floor"):
            if getattr(msg, field) is not None:
                _dropped(entries, field, "text")

        lines = [first_line]
        for name, value in msg.headers:
            if name.lower() in _RESERVED_TEXT_HEADERS:
                entries.append(
                    LossEntry(
                        "headers",
                        LossKind.TRUNCATED,
                        f"header {name!r} collides with a reserved text extension header and was omitted",
                    )
                )
                continue
            lines.append(f"{name}: {value}")
        lines.append(f"X-Message-Id: {msg.id}")
        lines.append(f"X-Seq: {msg.seq}")
        head = "\r\n".join(lines).encode("utf-8") + b"\r\n\r\n"
        return head + msg.payload, LossReport.of(entries)

    def decode(self, data: bytes) -> Tuple[Message, LossReport]:
        if not isinstance(data, (bytes, bytearray)):
            raise AdapterError("text decode expects bytes")
        data = bytes(data)
        sep = data.find(b"\r\n\r\n")
        sep_len = 4
        if sep < 0:
            sep = data.find(b"\n\n")
            sep_len = 2
        if sep < 0:
            raise AdapterError("text form has no header/body separator")
        head, payload = data[:sep], data[sep + sep_len:]
        try:
            head_text = head.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AdapterError(f"text head is not valid UTF-8: {exc}") from exc
        if "\r" in head_text.replace("\r\n", ""):
            raise AdapterError("text head contains a bare CR (possible header injection)")
        lines = head_text.replace("\r\n", "\n").split("\n")
        if not lines or not lines[0].strip():
            raise AdapterError("text form has no start line")

        entries: List[LossEntry] = []
        start = lines[0].strip()
        if start.startswith("HTTP/"):
            kind = "response"
            parts = start.split(" ")
            # HTTP/1.1 200 OK [path]
            if len(parts) < 3 or not parts[1].isdigit():
                raise AdapterError(f"malformed status line: {start!r}")
            if len(parts) >= 4:
                path = parts[-1]
            else:
                path = "/"
                _defaulted(entries, "path", path, "text status line")
        else:
            parts = start.split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/"):
                raise AdapterError(f"malformed request line: {start!r}")
            method, path = parts[0], parts[1]
            kind = "request"
            if method != "GET":
                entries.append(
                    LossEntry("kind", LossKind.COERCED, f"text method {method!r} has no canonical kind; coerced to 'request'")
                )

        headers: List[Tuple[str, str]] = []
        msg_id: Optional[str] = None
        seq: Optional[int] = None
        for line in lines[1:]:
            if line[:1] in (" ", "\t"):
                raise AdapterError("folded header lines are rejected (header injection guard)")
            if ":" not in line:
                raise AdapterError(f"malformed header line: {line!r}")
            name, _, value = line.partition(":")
            name, value = name.strip(), value.strip()
            if not name:
                raise AdapterError(f"malformed header line: {line!r}")
            lowered = name.lower()
            if lowered == "x-message-id":
                msg_id = value
            elif lowered == "x-seq":
                try:
                    seq = int(value)
                except ValueError as exc:
                    raise AdapterError(f"X-Seq is not an integer: {value!r}") from exc
            else:
                headers.append((name, value))

        if not msg_id:
            msg_id = "unknown"
            _defaulted(entries, "id", msg_id, "text (missing X-Message-Id)")
        if seq is None:
            seq = 0
            _defaulted(entries, "seq", seq, "text (missing X-Seq)")
        _defaulted(entries, "priority", 5, "text")
        for field in ("deadline_ms", "max_staleness_s", "min_change_pct", "max_bytes", "quality_floor"):
            _defaulted(entries, field, None, "text")
        try:
            msg = Message(
                id=msg_id, kind=kind, path=path, headers=tuple(headers),
                payload=payload, priority=5, seq=seq,
            )
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        return msg, LossReport.of(entries)


# --------------------------------------------------------------------------
# binary: TLV frames, lossless
# --------------------------------------------------------------------------

_MAGIC = b"RS"
_VERSION = 1
_MAX_FRAME_BYTES = 64 * 1024 * 1024

_TAG_ID = 1
_TAG_KIND = 2
_TAG_PATH = 3
_TAG_HEADER = 4  # repeatable: name UTF-8, NUL, value UTF-8
_TAG_PAYLOAD = 5
_TAG_PRIORITY = 6  # 1 byte
_TAG_SEQ = 7       # int64 BE
_TAG_DEADLINE = 8  # int64 BE
_TAG_MAX_STALENESS = 9   # float64 BE
_TAG_MIN_CHANGE = 10     # float64 BE
_TAG_MAX_BYTES = 11      # int64 BE
_TAG_QUALITY = 12        # float64 BE

_SINGLETON_TAGS = {
    _TAG_ID, _TAG_KIND, _TAG_PATH, _TAG_PAYLOAD, _TAG_PRIORITY, _TAG_SEQ,
    _TAG_DEADLINE, _TAG_MAX_STALENESS, _TAG_MIN_CHANGE, _TAG_MAX_BYTES, _TAG_QUALITY,
}
_REQUIRED_TAGS = {_TAG_ID, _TAG_KIND, _TAG_PATH, _TAG_PAYLOAD, _TAG_PRIORITY, _TAG_SEQ}


def _tlv(tag: int, value: bytes) -> bytes:
    return struct.pack(">BI", tag, len(value)) + value


class BinaryAdapter(Adapter):
    """TLV binary frame: magic ``RS``, version byte, length-prefixed fields.

    Carries every canonical field losslessly. Corrupt or truncated input —
    bad magic/version, unknown or duplicate tags, lengths running past the
    frame, missing required fields, trailing garbage — raises AdapterError.
    """

    name = "binary"

    def encode(self, msg: Message) -> Tuple[bytes, LossReport]:
        parts = [_MAGIC, bytes([_VERSION])]
        parts.append(_tlv(_TAG_ID, msg.id.encode("utf-8")))
        parts.append(_tlv(_TAG_KIND, msg.kind.encode("utf-8")))
        parts.append(_tlv(_TAG_PATH, msg.path.encode("utf-8")))
        for name, value in msg.headers:
            parts.append(_tlv(_TAG_HEADER, name.encode("utf-8") + b"\x00" + value.encode("utf-8")))
        parts.append(_tlv(_TAG_PAYLOAD, msg.payload))
        parts.append(_tlv(_TAG_PRIORITY, bytes([msg.priority])))
        parts.append(_tlv(_TAG_SEQ, struct.pack(">q", msg.seq)))
        if msg.deadline_ms is not None:
            parts.append(_tlv(_TAG_DEADLINE, struct.pack(">q", msg.deadline_ms)))
        if msg.max_staleness_s is not None:
            parts.append(_tlv(_TAG_MAX_STALENESS, struct.pack(">d", float(msg.max_staleness_s))))
        if msg.min_change_pct is not None:
            parts.append(_tlv(_TAG_MIN_CHANGE, struct.pack(">d", float(msg.min_change_pct))))
        if msg.max_bytes is not None:
            parts.append(_tlv(_TAG_MAX_BYTES, struct.pack(">q", msg.max_bytes)))
        if msg.quality_floor is not None:
            parts.append(_tlv(_TAG_QUALITY, struct.pack(">d", float(msg.quality_floor))))
        return b"".join(parts), LossReport()

    def decode(self, data: bytes) -> Tuple[Message, LossReport]:
        if not isinstance(data, (bytes, bytearray)):
            raise AdapterError("binary decode expects bytes")
        data = bytes(data)
        if len(data) > _MAX_FRAME_BYTES:
            raise AdapterError(f"binary frame too large: {len(data)} bytes")
        if len(data) < 3:
            raise AdapterError("binary frame truncated: shorter than magic + version")
        if data[:2] != _MAGIC:
            raise AdapterError("binary frame has bad magic")
        if data[2] != _VERSION:
            raise AdapterError(f"unsupported binary version: {data[2]}")

        fields: Dict[int, bytes] = {}
        headers: List[Tuple[str, str]] = []
        pos = 3
        while pos < len(data):
            if pos + 5 > len(data):
                raise AdapterError("binary frame truncated in field header")
            tag, length = struct.unpack_from(">BI", data, pos)
            pos += 5
            if pos + length > len(data):
                raise AdapterError(f"binary field tag {tag} length {length} runs past end of frame")
            value = data[pos:pos + length]
            pos += length
            if tag == _TAG_HEADER:
                name_b, sep, value_b = value.partition(b"\x00")
                if not sep:
                    raise AdapterError("binary header field has no name/value separator")
                try:
                    headers.append((name_b.decode("utf-8"), value_b.decode("utf-8")))
                except UnicodeDecodeError as exc:
                    raise AdapterError(f"binary header is not valid UTF-8: {exc}") from exc
            elif tag in _SINGLETON_TAGS:
                if tag in fields:
                    raise AdapterError(f"binary frame repeats singleton tag {tag}")
                fields[tag] = value
            else:
                raise AdapterError(f"binary frame has unknown tag {tag}")

        missing = _REQUIRED_TAGS - fields.keys()
        if missing:
            raise AdapterError(f"binary frame missing required tags: {sorted(missing)}")

        def text_field(tag: int) -> str:
            try:
                return fields[tag].decode("utf-8")
            except UnicodeDecodeError as exc:
                raise AdapterError(f"binary tag {tag} is not valid UTF-8: {exc}") from exc

        def int_field(tag: int) -> int:
            if len(fields[tag]) != 8:
                raise AdapterError(f"binary tag {tag} must be 8 bytes, got {len(fields[tag])}")
            return struct.unpack(">q", fields[tag])[0]

        def float_field(tag: int) -> Optional[float]:
            if tag not in fields:
                return None
            if len(fields[tag]) != 8:
                raise AdapterError(f"binary tag {tag} must be 8 bytes, got {len(fields[tag])}")
            return struct.unpack(">d", fields[tag])[0]

        if len(fields[_TAG_PRIORITY]) != 1:
            raise AdapterError("binary priority field must be 1 byte")
        try:
            msg = Message(
                id=text_field(_TAG_ID),
                kind=text_field(_TAG_KIND),
                path=text_field(_TAG_PATH),
                headers=tuple(headers),
                payload=fields[_TAG_PAYLOAD],
                priority=fields[_TAG_PRIORITY][0],
                seq=int_field(_TAG_SEQ),
                deadline_ms=int_field(_TAG_DEADLINE) if _TAG_DEADLINE in fields else None,
                max_staleness_s=float_field(_TAG_MAX_STALENESS),
                min_change_pct=float_field(_TAG_MIN_CHANGE),
                max_bytes=int_field(_TAG_MAX_BYTES) if _TAG_MAX_BYTES in fields else None,
                quality_floor=float_field(_TAG_QUALITY),
            )
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        return msg, LossReport()


# --------------------------------------------------------------------------
# intent / offer: JSON forms
# --------------------------------------------------------------------------

def _encode_json(obj: Dict[str, object]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _decode_json(data: bytes, wire: str) -> Dict[str, object]:
    if not isinstance(data, (bytes, bytearray)):
        raise AdapterError(f"{wire} decode expects bytes")
    try:
        obj = json.loads(bytes(data).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError(f"{wire} form is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise AdapterError(f"{wire} form must be a JSON object")
    return obj


def _json_str(obj: Dict[str, object], key: str, wire: str) -> Optional[str]:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise AdapterError(f"{wire} field {key!r} must be a string")
    return value


def _json_number(obj: Dict[str, object], key: str, wire: str) -> Optional[float]:
    value = obj.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterError(f"{wire} field {key!r} must be a number")
    return value


def _report_unknown_keys(obj: Dict[str, object], known: set, entries: List[LossEntry], wire: str) -> None:
    for key in sorted(obj):
        if key not in known:
            entries.append(LossEntry(key, LossKind.DROPPED, f"{wire} field {key!r} has no canonical field"))


class IntentAdapter(Adapter):
    """Pub/sub intent JSON: topic, freshness budget, priority, id.

    Kind is forced to ``event``. Payload, headers, seq, deadline and the
    negotiation budget are dropped. Unset freshness fields are filled with
    documented defaults and reported as ``defaulted``.
    """

    name = "intent"
    _KEYS = {"id", "topic", "priority", "max_staleness_s", "min_change_pct"}

    def encode(self, msg: Message) -> Tuple[bytes, LossReport]:
        entries: List[LossEntry] = []
        if msg.kind != "event":
            entries.append(LossEntry("kind", LossKind.COERCED, f"intent form coerces kind {msg.kind!r} to 'event'"))
        if msg.payload:
            _dropped(entries, "payload", "intent")
        if msg.headers:
            _dropped(entries, "headers", "intent")
        if msg.seq != 0:
            _dropped(entries, "seq", "intent")
        for field in ("deadline_ms", "max_bytes", "quality_floor"):
            if getattr(msg, field) is not None:
                _dropped(entries, field, "intent")
        max_staleness = msg.max_staleness_s
        if max_staleness is None:
            max_staleness = DEFAULT_MAX_STALENESS_S
            _defaulted(entries, "max_staleness_s", max_staleness, "intent (unset freshness)")
        min_change = msg.min_change_pct
        if min_change is None:
            min_change = DEFAULT_MIN_CHANGE_PCT
            _defaulted(entries, "min_change_pct", min_change, "intent (unset freshness)")
        obj = {
            "id": msg.id,
            "topic": msg.path,
            "priority": msg.priority,
            "max_staleness_s": max_staleness,
            "min_change_pct": min_change,
        }
        return _encode_json(obj), LossReport.of(entries)

    def decode(self, data: bytes) -> Tuple[Message, LossReport]:
        obj = _decode_json(data, "intent")
        entries: List[LossEntry] = []
        _report_unknown_keys(obj, self._KEYS, entries, "intent")
        topic = _json_str(obj, "topic", "intent")
        if not topic:
            raise AdapterError("intent form is missing required 'topic'")
        msg_id = _json_str(obj, "id", "intent")
        if not msg_id:
            msg_id = "unknown"
            _defaulted(entries, "id", msg_id, "intent (missing id)")
        priority = _json_number(obj, "priority", "intent")
        if priority is None:
            priority = 5
            _defaulted(entries, "priority", priority, "intent (missing priority)")
        max_staleness = _json_number(obj, "max_staleness_s", "intent")
        if max_staleness is None:
            max_staleness = DEFAULT_MAX_STALENESS_S
            _defaulted(entries, "max_staleness_s", max_staleness, "intent (missing freshness)")
        min_change = _json_number(obj, "min_change_pct", "intent")
        if min_change is None:
            min_change = DEFAULT_MIN_CHANGE_PCT
            _defaulted(entries, "min_change_pct", min_change, "intent (missing freshness)")
        _defaulted(entries, "payload", b"", "intent")
        _defaulted(entries, "headers", (), "intent")
        _defaulted(entries, "seq", 0, "intent")
        for field in ("deadline_ms", "max_bytes", "quality_floor"):
            _defaulted(entries, field, None, "intent")
        try:
            msg = Message(
                id=msg_id, kind="event", path=topic, priority=int(priority),
                max_staleness_s=float(max_staleness), min_change_pct=float(min_change),
            )
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        if int(priority) != priority:
            entries.append(LossEntry("priority", LossKind.TRUNCATED, f"intent priority {priority} truncated to {int(priority)}"))
        return msg, LossReport.of(entries)


class OfferAdapter(Adapter):
    """Negotiation offer JSON: path, budget, deadline, priority, id.

    Kind is forced to ``offer``. Payload, headers, seq and the freshness
    budget are dropped. Unset budget fields are filled with documented
    defaults and reported as ``defaulted``.
    """

    name = "offer"
    _KEYS = {"id", "path", "priority", "deadline_ms", "max_bytes", "quality_floor"}

    def encode(self, msg: Message) -> Tuple[bytes, LossReport]:
        entries: List[LossEntry] = []
        if msg.kind != "offer":
            entries.append(LossEntry("kind", LossKind.COERCED, f"offer form coerces kind {msg.kind!r} to 'offer'"))
        if msg.payload:
            _dropped(entries, "payload", "offer")
        if msg.headers:
            _dropped(entries, "headers", "offer")
        if msg.seq != 0:
            _dropped(entries, "seq", "offer")
        for field in ("max_staleness_s", "min_change_pct"):
            if getattr(msg, field) is not None:
                _dropped(entries, field, "offer")
        max_bytes = msg.max_bytes
        if max_bytes is None:
            max_bytes = DEFAULT_MAX_BYTES
            _defaulted(entries, "max_bytes", max_bytes, "offer (unset budget)")
        quality = msg.quality_floor
        if quality is None:
            quality = DEFAULT_QUALITY_FLOOR
            _defaulted(entries, "quality_floor", quality, "offer (unset budget)")
        obj: Dict[str, object] = {
            "id": msg.id,
            "path": msg.path,
            "priority": msg.priority,
            "max_bytes": max_bytes,
            "quality_floor": quality,
        }
        if msg.deadline_ms is not None:
            obj["deadline_ms"] = msg.deadline_ms
        return _encode_json(obj), LossReport.of(entries)

    def decode(self, data: bytes) -> Tuple[Message, LossReport]:
        obj = _decode_json(data, "offer")
        entries: List[LossEntry] = []
        _report_unknown_keys(obj, self._KEYS, entries, "offer")
        path = _json_str(obj, "path", "offer")
        if not path:
            raise AdapterError("offer form is missing required 'path'")
        msg_id = _json_str(obj, "id", "offer")
        if not msg_id:
            msg_id = "unknown"
            _defaulted(entries, "id", msg_id, "offer (missing id)")
        priority = _json_number(obj, "priority", "offer")
        if priority is None:
            priority = 5
            _defaulted(entries, "priority", priority, "offer (missing priority)")
        deadline = _json_number(obj, "deadline_ms", "offer")
        max_bytes = _json_number(obj, "max_bytes", "offer")
        if max_bytes is None:
            max_bytes = DEFAULT_MAX_BYTES
            _defaulted(entries, "max_bytes", max_bytes, "offer (missing budget)")
        quality = _json_number(obj, "quality_floor", "offer")
        if quality is None:
            quality = DEFAULT_QUALITY_FLOOR
            _defaulted(entries, "quality_floor", quality, "offer (missing budget)")
        _defaulted(entries, "payload", b"", "offer")
        _defaulted(entries, "headers", (), "offer")
        _defaulted(entries, "seq", 0, "offer")
        for field in ("max_staleness_s", "min_change_pct"):
            _defaulted(entries, field, None, "offer")
        try:
            msg = Message(
                id=msg_id, kind="offer", path=path, priority=int(priority),
                deadline_ms=int(deadline) if deadline is not None else None,
                max_bytes=int(max_bytes), quality_floor=float(quality),
            )
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        for field, value in (("priority", priority), ("deadline_ms", deadline), ("max_bytes", max_bytes)):
            if value is not None and int(value) != value:
                entries.append(LossEntry(field, LossKind.TRUNCATED, f"offer {field} {value} truncated to {int(value)}"))
        return msg, LossReport.of(entries)


ADAPTERS: Dict[str, Adapter] = {
    adapter.name: adapter
    for adapter in (TextAdapter(), BinaryAdapter(), IntentAdapter(), OfferAdapter())
}


def get_adapter(name: str) -> Adapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        raise AdapterError(f"unknown adapter {name!r}; known: {sorted(ADAPTERS)}") from None

# Rosetta Gateway Protocol Specification

```
Document:     rosetta-gateway SPEC.md
Status:       Informational — project specification
Version:      1
Date:         2026-12-12
Licence:      MIT (see LICENSE)
```

> **This is not an IETF document.** It is not an RFC, has not been reviewed
> by the IETF, IANA, or any standards body, and must not be cited as one.
> The RFC-style layout is used only because it is a familiar way to write
> down a wire format precisely. The key words **MUST**, **MUST NOT**,
> **SHOULD**, and **MAY** below are used in their ordinary English sense,
> with normative intent inside this project only.

## Abstract

Rosetta Gateway translates messages between four modelled protocol forms —
HTTP-like text (`text`), binary TLV frames (`binary`), pub/sub intents
(`intent`), and negotiation offers (`offer`) — through one canonical
message model. The forms do not carry the same fields, so translation is
often lossy. The central rule of this specification is that **loss is
accounted, never silent**: every encode and every decode returns a loss
report naming each field that was dropped, coerced, truncated, or
defaulted, and a field-weighted fidelity metric scores how much of the
original message survived a translation.

The modelled protocols are implemented fresh in this repository, inspired
by the GeltraxGT protocol family. They are not wire-compatible with HTTP,
with any pub/sub system, or with any negotiation protocol, and no
interoperability with real-world implementations is claimed.

## 1. Terminology

- **Canonical message** — a `rosetta.model.Message`, the single internal
  representation every adapter converts to and from.
- **Wire form** — the `bytes` an adapter produces (`encode`) or consumes
  (`decode`).
- **Adapter** — one protocol form's encoder/decoder pair, registered by
  name in `rosetta.adapters.ADAPTERS`.
- **Loss entry** — one recorded instance of information not surviving an
  encode or decode: `(field, kind, detail)`.
- **Loss report** — the tuple of loss entries for one operation.
- **Fidelity** — a score in `[0, 1]` comparing an original canonical
  message with a recovered one (Section 8).
- **Round trip** — `encode` then `decode` through one adapter.
- **Translation** — `decode` via a source adapter, then `encode` via a
  destination adapter (`rosetta.gateway.translate`).

## 2. Canonical model

The canonical model is `rosetta/model.py`:

```python
@dataclass(frozen=True)
class Message:
    id: str
    kind: str            # "request" | "response" | "event" | "offer"
    path: str            # resource path or topic
    headers: tuple[tuple[str, str], ...] = ()
    payload: bytes = b""
    priority: int = 5    # 0..9, higher = more urgent
    seq: int = 0
    deadline_ms: int | None = None
    max_staleness_s: float | None = None   # freshness budget (intent)
    min_change_pct: float | None = None    # freshness budget (intent)
    max_bytes: int | None = None           # negotiation budget (offer)
    quality_floor: float | None = None     # negotiation budget (offer)
```

Field semantics:

| Field | Meaning |
|---|---|
| `id` | Message identity. Every adapter carries it; fidelity excludes it (Section 8). |
| `kind` | One of `request`, `response`, `event`, `offer`. |
| `path` | Resource path, or topic for pub/sub forms. |
| `headers` | Ordered name/value pairs. Names and values are `str` without CR or LF. |
| `payload` | Opaque body bytes. |
| `priority` | Integer 0–9, higher is more urgent. Default `5`. |
| `seq` | Sequence number. Default `0`. |
| `deadline_ms` | Optional deadline budget in milliseconds. |
| `max_staleness_s`, `min_change_pct` | Optional freshness budget: how stale data may be, and the minimum change worth delivering. Native to `intent`. |
| `max_bytes`, `quality_floor` | Optional negotiation budget: size cap and minimum acceptable quality. Native to `offer`. |

Validation (in `__post_init__`): `kind` must be in the set above,
`priority` must be in `0..9`, `payload` must be `bytes`, and header
names/values must be strings containing no CR or LF. A message that fails
validation cannot be constructed, so adapters never have to encode one.
Helpers `header(name)` and `with_headers(...)` provide read/update access
without breaking immutability.

The optional budget/freshness fields use `None` for "not specified". This
matters for loss accounting: dropping a field that is `None` (or at its
default) loses nothing and is not reported; dropping a set, non-default
value is reported (Section 7).

## 3. Adapter contract

Each adapter exposes:

```python
name: str
encode(msg: Message) -> tuple[bytes, LossReport]
decode(data: bytes) -> tuple[Message, LossReport]
```

Adapters are registered in `rosetta.adapters.ADAPTERS: dict[str, Adapter]`
and retrieved with `rosetta.adapters.get_adapter(name)`. The four adapter
names are exactly `text`, `binary`, `intent`, and `offer`.

Normative rules:

1. Every `encode` and every `decode` **MUST** return a `LossReport`,
   including when nothing was lost (an empty report, `lossless == True`).
2. A field that does not survive **MUST** appear in the report. Silent
   loss is a bug; the test suite enforces this.
3. `decode` of malformed input **MUST** raise `AdapterError` rather than
   returning a guessed message. In particular, corrupt or truncated
   `binary` frames raise `AdapterError`.
4. Adapters are pure functions of their input: no I/O, no global state,
   no clock or randomness. The same message always encodes to the same
   bytes, which is what makes the benchmark corpus deterministic.
5. Python standard library only. No imports from sibling repositories.

## 4. Gateway

`rosetta/gateway.py` composes adapters:

```python
translate(data: bytes, src: str, dst: str) -> tuple[bytes, LossReport]
round_trip(msg: Message, via: str) -> tuple[Message, LossReport]
fidelity(original: Message, recovered: Message) -> float   # [0, 1]
```

`translate` decodes with the source adapter and encodes with the
destination adapter; the returned report is the merge of the decode-side
and encode-side reports, so a consumer sees the total loss of the hop in
one place. `round_trip` is `decode(encode(msg))` through one adapter,
with the merged report. Note that a translation `src -> dst` where
`src == dst` is still a decode+encode and can still lose information
(for example `text -> text` cannot resurrect a priority the text form
never carried).

## 5. Wire formats

### 5.1 `text` — HTTP-like

```
GET SP /path SP HTTP/1.1 CRLF
X-Message-Id: <id> CRLF
X-Seq: <seq> CRLF
<user headers, one "Name: value" per line, CRLF-terminated>
CRLF
<raw payload bytes>
```

- `kind == "request"` encodes with a `GET` request line;
  `kind == "response"` encodes with an `HTTP/1.1 200 OK` status line.
- `kind == "event"` and `kind == "offer"` have no text form; they are
  **coerced** to the request form and reported as `coerced`.
- Carried: `id` (as `X-Message-Id`), `path`, `headers`, `payload`,
  `seq` (as `X-Seq`), and `kind` for `request`/`response` only.
- Dropped (when set / non-default): `priority`, `deadline_ms`,
  `max_staleness_s`, `min_change_pct`, `max_bytes`, `quality_floor`.
- There are deliberately **no extension headers** beyond `X-Message-Id`
  and `X-Seq`. Smuggling the other fields through extra headers would
  make the form lossless and defeat the purpose of modelling a protocol
  that cannot express them. That constraint is the point of this adapter.
- On decode, fields the form cannot carry come back at their defaults
  (`priority` 5, budgets/freshness `None`, …) and are reported as
  `defaulted` (Section 7).

This form resembles HTTP/1.1 but is not HTTP: there is no method
semantics beyond the request/response distinction, no content-length or
transfer-encoding handling, and the payload is simply "the rest of the
bytes". Do not point a real HTTP client or server at it.

### 5.2 `binary` — TLV frames

A frame begins with the two magic bytes `RS`, followed by a version byte
and a sequence of length-prefixed type-length-value fields covering every
canonical field, including headers, payload, priority, sequence,
deadline, both freshness fields, and both budget fields.

- Carries **everything losslessly**: `round_trip(msg, "binary")` returns
  a message equal to `msg` with an empty loss report, for every valid
  message.
- Corrupt or truncated input — bad magic, unknown version, a length that
  overruns the buffer, trailing garbage that does not parse — **MUST**
  raise `AdapterError`. A decoder must never return a partial message.
- The exact tag assignments and integer encodings are defined by
  `rosetta/adapters.py` and are private to this project. The normative
  contract is the lossless round trip and the loud failure on corruption,
  not byte-level compatibility with any other implementation. If the tag
  layout ever needs to be interoperable, it will be pinned in a revision
  of this document and the version byte bumped.

`binary` is the reference form: it is the only adapter whose fidelity is
1.0 for every message, and the benchmark uses it as the control.

### 5.3 `intent` — pub/sub intent JSON

A JSON object expressing a subscription intent:

```json
{
  "id": "<id>",
  "topic": "<path>",
  "priority": 7,
  "max_staleness_s": 30.0,
  "min_change_pct": 2.5
}
```

- Carried: `id`, `path` (as `topic`), `priority`, `max_staleness_s`,
  `min_change_pct`.
- `kind` is forced to `event` on decode; encoding a message whose kind
  is not `event` is reported as `coerced`.
- Dropped (when set / non-default): `payload`, `headers`, `seq`,
  `deadline_ms`, `max_bytes`, `quality_floor`. An intent says *what
  freshness you want*, not the data itself — the payload loss is the
  semantics of the form, and it is still reported.
- When the freshness fields are unset (`None`) on encode, the adapter
  substitutes its defaults and reports them as `defaulted`, so a decoded
  intent always carries explicit freshness values. Consumers must not
  mistake a defaulted freshness budget for one the sender chose; the
  loss report is how they tell the difference.

### 5.4 `offer` — negotiation offer JSON

A JSON object expressing a negotiation offer:

```json
{
  "id": "<id>",
  "path": "/resource",
  "priority": 5,
  "deadline_ms": 250,
  "max_bytes": 65536,
  "quality_floor": 0.8
}
```

- Carried: `id`, `path`, `priority`, `deadline_ms`, `max_bytes`,
  `quality_floor`.
- `kind` is forced to `offer` on decode; encoding a message whose kind
  is not `offer` is reported as `coerced`.
- Dropped (when set / non-default): `payload`, `headers`, `seq`,
  `max_staleness_s`, `min_change_pct`. An offer states terms, not
  content.
- When the budget fields are unset (`None`) on encode, the adapter
  substitutes its defaults and reports them as `defaulted`, with the
  same consumer warning as in Section 5.3.

For both JSON forms, decoders **MUST** reject input that is not a JSON
object of the expected shape with `AdapterError`, rather than inventing
field values. Unknown extra keys are not part of the format; a decoder
may ignore them, but nothing in them is carried into the canonical
message, so senders must not rely on them surviving.

## 6. Field-carriage table

Legend: **●** carried · **○** dropped when set/non-default ·
**◐** coerced (value forced to the form's native value) ·
**◇** defaulted when unset.

| Field | `text` | `binary` | `intent` | `offer` |
|---|---|---|---|---|
| `id` | ● (`X-Message-Id`) | ● | ● | ● |
| `kind` | ● request/response, ◐ event/offer→request | ● | ◐ →`event` | ◐ →`offer` |
| `path` | ● | ● | ● (as `topic`) | ● |
| `headers` | ● | ● | ○ | ○ |
| `payload` | ● | ● | ○ | ○ |
| `priority` | ○ | ● | ● | ● |
| `seq` | ● (`X-Seq`) | ● | ○ | ○ |
| `deadline_ms` | ○ | ● | ○ | ● |
| `max_staleness_s` | ○ | ● | ● ◇ | ○ |
| `min_change_pct` | ○ | ● | ● ◇ | ○ |
| `max_bytes` | ○ | ● | ○ | ● ◇ |
| `quality_floor` | ○ | ● | ○ | ● ◇ |

Reading the table column-wise gives an adapter's expressive power;
reading it row-wise shows which forms a field can survive. A translation
`src -> dst` can only preserve fields carried by **both** forms (and, for
the first hop, fields the source wire data actually contained).

## 7. Loss taxonomy

`rosetta/loss.py`:

```python
LossKind = "dropped" | "coerced" | "truncated" | "defaulted"

@dataclass(frozen=True)
class LossEntry:
    field: str
    kind: str        # a LossKind
    detail: str      # human-readable explanation

@dataclass(frozen=True)
class LossReport:
    entries: tuple[LossEntry, ...] = ()
    # .lossless -> bool
    # .fields   -> set[str]
    # .merge(other) -> LossReport
    # .to_dict() -> dict
```

The four kinds:

- **`dropped`** — the wire form cannot express the field and a set /
  non-default value was discarded on encode. Example: `priority=9`
  encoded to `text`.
- **`coerced`** — the field exists in the form but only with a forced
  value, and the message's value differed. Example: an `event` encoded
  to `text` becomes a request; a `request` encoded to `intent` decodes
  back as an `event`.
- **`truncated`** — the value was carried but shortened or reduced in
  precision to fit the form. Reserved for adapters with size or
  precision limits; none of the four current forms truncate under normal
  operation, but the kind exists so a future form that does (for example
  a fixed-size frame) reports it honestly instead of as a drop.
- **`defaulted`** — a value was invented because the form requires one
  the message did not supply, or because decode had to fill a field the
  form cannot carry. Examples: freshness defaults on `intent` encode;
  `priority` returning as `5` on `text` decode.

Rules:

1. Loss is reported for **set / non-default values only** on the drop
   side: encoding a message with `deadline_ms=None` to `text` loses
   nothing and reports nothing for that field. (Otherwise every report
   would be noise and consumers would stop reading them.)
2. Decode-side defaults **are** reported for fields the form cannot
   carry, because the recovered message now contains values nobody
   chose. A consumer comparing reports across a hop can therefore see
   both "the sender's priority was dropped" and "the receiver got the
   default priority".
3. Reports merge by concatenation (`merge`); `translate` and
   `round_trip` return merged reports. Duplicate fields across the two
   sides are kept — they describe different events.
4. `detail` is for humans; programmatic consumers **SHOULD** key on
   `(field, kind)` only. Detail strings may change between versions.
5. A loss report describes what the *adapter* did. It is not evidence
   about what the original sender intended (see Section 9.3).

## 8. Fidelity metric

`fidelity(original, recovered)` returns a field-weighted score in
`[0, 1]`:

| Component | Weight | Comparison |
|---|---|---|
| `payload` | 0.30 | exact bytes |
| `path` | 0.15 | exact |
| `headers` | 0.15 | dict equality; partial credit proportional to matching entries |
| `kind` | 0.10 | exact |
| `priority` | 0.05 | exact |
| `seq` | 0.05 | exact |
| `deadline_ms` | 0.05 | exact (including `None == None`) |
| freshness pair (`max_staleness_s`, `min_change_pct`) | 0.075 | exact, as a pair |
| budget pair (`max_bytes`, `quality_floor`) | 0.075 | exact, as a pair |
| **Total** | **1.00** | |

- `id` is excluded: identity is carried by every form, so including it
  would inflate every score without discriminating between translations.
- Comparison is exact-match per field (headers excepted, above). A
  priority of 9 recovered as 5 scores the same for that component as 9
  recovered as 0 — the metric measures *survival*, not *closeness*.
- The weights are a **choice, not a law**. They encode a judgement that
  payload and addressing matter most and scheduling metadata least.
  A deployment that cares about deadlines more than payloads should
  re-weight; scores from different weightings are not comparable.
- Fidelity is defined against a known original. In production you
  usually do not have the original — that is what the loss report is
  for. Fidelity's home is the benchmark and tests, where originals are
  known by construction.

Expected shape of results (verified by `bench/benchmark.py`, not
asserted here): `binary -> binary` is 1.0; translations into `intent`
or `offer` lose the payload's 0.30 and headers' 0.15 immediately;
`text` preserves content but loses scheduling and budget metadata.

## 9. Security considerations

### 9.1 Header injection

The `text` form is line-oriented, so a header value containing CR/LF
could inject extra headers or a fake body boundary — the classic HTTP
request-smuggling shape. The canonical model rejects CR/LF in header
names and values at construction, so no valid `Message` can encode to an
injected text form. Decoders must apply the same validation to what
they parse (constructing a `Message` does this) and raise
`AdapterError` on violation rather than sanitising silently.

### 9.2 Oversized and malformed frames

All four decoders consume untrusted bytes in any realistic deployment.

- `binary`: length prefixes must be checked against the actual buffer
  before slicing; a declared length that overruns the input is
  `AdapterError`, never a short read padded with invented bytes.
  Deployments should additionally cap frame size before decode — this
  specification sets no cap, because the right cap is
  deployment-specific, but an uncapped decoder fed by a network socket
  is a memory-exhaustion invitation.
- `text`: the payload is "the rest of the bytes", so there is no
  length to lie about; the risk is an unbounded read upstream of the
  decoder. Cap input size at the transport.
- `intent` / `offer`: JSON parsing of untrusted input should be
  size-capped for the same reason, and field types validated before
  use — a `priority` of `"high"` or `10**9` must be rejected
  (`AdapterError` via model validation), not clamped silently.
- No decoder may allocate proportional to a declared length before
  verifying that many bytes are actually present.

### 9.3 Loss-report trust

A loss report is generated by the translating party. A malicious or
buggy translator can under-report loss — claim `lossless` while dropping
fields — and a receiver holding only the destination wire form cannot
detect it, because the dropped information is exactly what is missing.
Therefore:

- Treat loss reports as **diagnostics, not proofs**. They are
  trustworthy to the extent the translator is.
- If a receiver must verify fidelity, it needs the original (or a hash
  of it) over a channel it trusts, and should compute fidelity itself.
- Conversely, a report can be used to *detect* a translator that
  over-reports or behaves inconsistently with the carriage table in
  Section 6: a `text` encode that claims to have carried `priority`
  is non-conformant on its face.

### 9.4 What this specification does not provide

No authentication, no confidentiality, no integrity protection, no
replay protection (`seq` is carried by some forms but nothing here
checks it), and no authorisation semantics for `path`/`topic`. The
`priority`, deadline, freshness, and budget fields are advisory metadata
— a receiver that lets untrusted senders set `priority=9` or an
unbounded `max_bytes` has made a policy decision, not followed this
specification. Wrap the forms in a real secure transport if any of that
matters.

## 10. Command-line interface

`bin/rosetta` provides three subcommands:

```
rosetta demo
rosetta bench [--output PATH]
rosetta translate --from SRC --to DST < input > output
```

- `demo` prints a worked translation of a fully-populated message,
  showing the wire forms, the losses at each hop, and the fidelity
  score.
- `bench` runs `bench/benchmark.py` and writes `bench/results.json`.
- `translate` reads wire bytes from **stdin**, writes translated wire
  bytes to **stdout**, and prints the loss report to **stderr** as JSON
  lines — one object per entry, `{"field": ..., "kind": ...,
  "detail": ...}` — so stdout stays byte-exact for piping. A lossless
  translation prints a single `{"lossless": true}` line.

Exit codes: `0` success; `2` usage error (unknown subcommand, missing or
invalid arguments, unknown adapter name); `1` runtime failure (core
adapters unavailable, malformed input bytes, I/O error). Diagnostics go
to stderr; stdout carries only the requested output.

## 11. Benchmark

`bench/benchmark.py` measures the adapters against a deterministic corpus
of canonical messages spanning all four kinds, empty/small/large/binary
payloads, headers, priorities, sequence numbers, deadlines, freshness
budgets, and negotiation budgets. For every ordered pair of adapters
(4 × 4 = 16, including same-form pairs) it:

1. encodes each corpus message into the source form,
2. translates source → destination via the gateway,
3. decodes the destination form back to a canonical message,
4. scores `fidelity(original, recovered)`,

and records mean/min fidelity per pair, mean wire bytes per form, and
median encode+decode time per adapter in microseconds. Results are
written to `bench/results.json`.

The benchmark **MUST** run against the real adapters. If the core
(`rosetta.adapters`, `rosetta.gateway`, `rosetta.model`) is unavailable,
it exits non-zero with an explanatory message and writes nothing —
fabricated or placeholder numbers are worse than no numbers, because
they get quoted. Timing figures are machine-dependent and are reported
as medians over repeated runs to damp noise; fidelity and wire-byte
figures are exact for the corpus.

## 12. Honest limits

- **Modelled protocols.** The four forms are fresh, simplified models
  inspired by real protocol families. Conclusions drawn here ("text
  forms lose scheduling metadata") are about these models; real HTTP
  has extension headers, real pub/sub systems carry payloads, and so
  on. The value is in the accounting method, not in claims about the
  real protocols.
- **Semantic loss is bounded by the field model.** The loss report can
  only name fields the canonical model knows about. Meaning that lives
  outside the model — header ordering subtleties, payload-internal
  structure, timing — is invisible to both the report and the fidelity
  metric.
- **Fidelity weights are a choice.** See Section 8. A score of 0.85
  means "0.85 under these weights", nothing more.
- **Exact-match scoring.** Near-misses (priority 9 → 8, deadline
  rounded) score as full loss for that component. A closeness-aware
  metric would be a different, also-defensible choice.
- **No streaming.** Messages are whole `bytes` in memory. Large payloads
  are bounded by RAM and by whatever cap the deployment imposes
  (Section 9.2).
- **Single-hop accounting.** `translate` reports one hop. Chained
  translations merge reports hop by hop; nothing here composes fidelity
  across a chain except measuring end to end against the original.
- **`truncated` is rare** in the four forms: reserved-header collisions
  in `text` (`X-Seq`/`X-Message-Id` among user headers), unknown JSON
  keys and non-integer numeric fields in `intent`/`offer`. It exists
  mainly for future forms with real limits.

## 12.1 Pinned implementation details (reference implementation)

- `text` response line is `HTTP/1.1 200 OK <path>` — the path rides
  after the reason phrase so it survives without an extension header.
  A bare external status line decodes with path `/`, reported
  `defaulted`. Non-GET methods decode as `request`, kind `coerced`.
- `binary` frame: magic `RS`, version byte `1`, then TLV fields
  (1-byte tag, 4-byte big-endian length, value). Tags: 1 id, 2 kind,
  3 path, 4 header (repeatable; name UTF-8, NUL, value UTF-8),
  5 payload, 6 priority (1 byte), 7 seq (int64 BE), 8 deadline_ms
  (int64 BE), 9 max_staleness_s (float64 BE), 10 min_change_pct
  (float64 BE), 11 max_bytes (int64 BE), 12 quality_floor
  (float64 BE). Optional fields omitted when `None`. Frame cap
  64 MiB. Unknown/duplicate singleton tags raise `AdapterError`.
- Defaults: intent freshness `max_staleness_s=60.0`,
  `min_change_pct=1.0`; offer budget `max_bytes=65536`,
  `quality_floor=0.5`. Missing id on decode becomes `"unknown"`,
  reported `defaulted`.

## 13. References

- `CONTRACT.md` — the binding build contract for this repository;
  where this document and the contract disagree, the contract wins and
  this document is the bug.
- `rosetta/model.py`, `rosetta/loss.py`, `rosetta/adapters.py`,
  `rosetta/gateway.py` — the reference implementation.
- `bench/benchmark.py`, `bench/results.json` — measured fidelity, wire
  size, and timing for the deterministic corpus.
- `README.md` — project overview and honest limits summary.

*End of specification.*

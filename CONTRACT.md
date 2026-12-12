# Rosetta Gateway — CONTRACT (binding for all slices)

Universal translator between protocols: one canonical message model, adapters
translating between modelled protocol forms, and **lossy-translation
accounting** — what each translation drops, coerces, truncates or defaults,
measured and reported, never silent.

Modelled protocols are implemented fresh in this repo (inspired by the
GeltraxGT protocol family: HTTP-like text, binary frames, pub/sub intents,
negotiation offers). **No imports from sibling repos.** Python stdlib only.

## Canonical model (`rosetta/model.py`, Slice A)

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

Validation in `__post_init__`: kind in set, priority 0..9, payload bytes,
header names/values str without CR/LF. Helpers: `header(name)`, `with_headers`.

## Loss accounting (`rosetta/loss.py`, Slice A)

```python
LossKind = "dropped" | "coerced" | "truncated" | "defaulted"
@dataclass(frozen=True)
class LossEntry: field: str; kind: str; detail: str
@dataclass(frozen=True)
class LossReport:
    entries: tuple[LossEntry, ...] = ()
    # .lossless -> bool, .fields -> set[str], .merge(other), .to_dict()
```

Every adapter returns a LossReport for encode and decode. A field that does
not survive must appear. Silent loss is a bug; tests enforce it.

## Adapters (`rosetta/adapters.py`, Slice A)

Interface: `encode(msg) -> tuple[bytes, LossReport]`,
`decode(data) -> tuple[Message, LossReport]`, `name: str`.
Registry: `ADAPTERS: dict[str, Adapter]`, `get_adapter(name)`.

1. **text** — HTTP-like: `METHOD SP path SP HTTP/1.1 CRLF`, headers,
   blank line, raw payload. Kind maps request→GET-ish method line
   (request: `GET`, response: `HTTP/1.1 200 OK` status line, event/offer
   coerced to request form). Carries: id (X-Message-Id header), path,
   headers, payload, seq (X-Seq). Drops: priority, deadline_ms,
   max_staleness_s, min_change_pct, max_bytes, quality_floor (when set /
   non-default). No extension headers beyond id/seq — that is the point.
2. **binary** — TLV frames: magic `RS`, version, length-prefixed fields.
   Carries **everything losslessly**. Corrupt/truncated input raises
   `AdapterError`.
3. **intent** — pub/sub intent JSON: topic (=path), max_staleness_s,
   min_change_pct, priority, id. Kind forced to `event` on decode
   (coerced if it wasn't). Drops: payload, headers, seq, deadline_ms,
   max_bytes, quality_floor. Defaults freshness when unset (defaulted).
4. **offer** — negotiation offer JSON: path, max_bytes, quality_floor,
   deadline_ms, priority, id. Kind forced to `offer` on decode. Drops:
   payload, headers, seq, max_staleness_s, min_change_pct. Defaults
   budget when unset (defaulted).

Decode-side defaults (e.g. priority back to 5, seq 0) are reported as
`defaulted` when the wire form cannot carry the field.

## Gateway + fidelity (`rosetta/gateway.py`, Slice A)

- `translate(data: bytes, src: str, dst: str) -> tuple[bytes, LossReport]`
  decode via src, encode via dst, merged loss report.
- `round_trip(msg, via: str) -> tuple[Message, LossReport]`
- `fidelity(original, recovered) -> float` in [0,1]: field-weighted —
  payload 0.30, path 0.15, kind 0.10, headers 0.15, priority 0.05,
  seq 0.05, deadline_ms 0.05, freshness pair 0.075, budget pair 0.075.
  Exact match per field (headers as dict equality; partial credit
  proportional for headers). id excluded (identity, always carried).

## Slice B — SPEC + benchmark + CLI

- `SPEC.md`: RFC-style (explicitly not IETF): canonical model, adapter
  contract, per-adapter wire formats + field-carriage table, loss
  taxonomy, fidelity metric, security (header injection, oversized
  frames, loss-report trust), honest limits.
- `bench/benchmark.py`: deterministic corpus of messages (varied kinds,
  payloads, budgets, freshness), every ordered adapter pair (4×4):
  round-trip fidelity mean/min, wire bytes, encode+decode µs median.
  Writes `bench/results.json`. Must run against real Slice A core at
  integration; if core absent, fail loudly — no fabricated numbers.
- `bin/rosetta` CLI: `demo|bench|translate` subcommands, exit 0/2/1.
  `translate --from text --to binary` reads stdin, writes stdout bytes,
  prints loss report to stderr as JSON lines.
- Tests in `tests/test_bench_cli.py` (skip cleanly if core missing).

## Slice C — web demo

- `web/index.html` + `web/rosetta.js` + `web/style.css`, zero external
  resources, loading state first, reduced-motion + keyboard support,
  status in words not colour alone. Honest label: in-browser simulation
  mirroring the adapter rules; benchmark table from `bench/results.json`
  (fetch with embedded fallback aligned to real results at integration).
- Demo: pick a message, choose source → target form, watch it translate
  across forms with dropped/coerced/defaulted fields highlighted and a
  fidelity score. Root `index.html` redirects to `web/`.
- Tests in `tests/test_web.py`: files exist, no external URLs, labels
  present, adapter names match contract.

## Rules for everyone

- Stdlib only. No credentials read/printed/committed. No backdating.
- PRs merged only after green CI (Python 3.10 + 3.12, unittest discover).
- Exec bit on `bin/rosetta` must survive (API push may drop it — check
  remote tree mode, mode-only fix if needed).
- Honest limits in README/SPEC: modelled protocols, semantic loss is
  bounded by the field model, fidelity weights are a choice not a law.

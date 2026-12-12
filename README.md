# Rosetta Gateway

**Translation is lossy. Here, the loss is itemised.**

Universal translator between protocols: one canonical message model, four
adapters — HTTP-like **text**, **binary** TLV frames, pub/sub **intent**
JSON, negotiation **offer** JSON — and lossy-translation accounting. What
each translation drops, coerces, truncates or defaults is measured and
reported, never silent.

**Live demo:** https://geltraxgt.github.io/rosetta-gateway/ ·
**Spec:** [SPEC.md](SPEC.md) · **Contract:** [CONTRACT.md](CONTRACT.md)

![Demo](docs/screenshots/demo.png)
![Translating across forms](docs/screenshots/translate.gif)

## The idea

Every gateway that translates between protocols loses something: a priority
here, a deadline there, a freshness budget nobody wrote down. Usually the
loss is silent and discovered in production. Rosetta makes it a first-class
output: every `encode`/`decode`/`translate` returns a `LossReport` naming
each field that did not survive, and a fidelity score in [0, 1] says how
much of the original message made it through.

The four forms are modelled on the GeltraxGT protocol family and implemented
fresh in this repo (no imports from sibling repos). `binary` is the
reference form: it carries everything, losslessly. The others each express
a subset — deliberately, with no extension-header smuggling. That
constraint is the point: it models protocols that genuinely cannot say
certain things.

| Field | text | binary | intent | offer |
|---|---|---|---|---|
| id, path | ● | ● | ● | ● |
| kind | request/response only | ● | forced `event` | forced `offer` |
| headers, payload, seq | ● | ● | dropped | dropped |
| priority | dropped | ● | ● | ● |
| deadline_ms | dropped | ● | dropped | ● |
| freshness (staleness, min-change) | dropped | ● | ● | dropped |
| budget (max-bytes, quality floor) | dropped | ● | dropped | ● |

## Quickstart

```bash
git clone https://github.com/GeltraxGT/rosetta-gateway.git
cd rosetta-gateway
./bin/rosetta demo        # one message, four forms, losses itemised
./bin/rosetta bench       # 16-pair fidelity benchmark -> bench/results.json
printf 'GET /sensors/temperature HTTP/1.1\r\nX-Message-Id: m1\r\nX-Seq: 1\r\n\r\n{}' \
  | ./bin/rosetta translate --from text --to intent   # loss JSON lines on stderr
python3 -m unittest discover -s tests
```

```python
from rosetta import Message, translate, fidelity, get_adapter

msg = Message(id="m1", kind="request", path="/sensors/temperature",
              payload=b'{"unit":"celsius"}', priority=9, deadline_ms=250,
              max_staleness_s=30.0, min_change_pct=2.5)
wire, loss = get_adapter("text").encode(msg)   # loss names priority, deadline, freshness
intent_wire, total = translate(wire, "text", "intent")
```

## Benchmark (real run, `bench/results.json`)

Deterministic 12-message corpus (all four kinds, empty/binary/large/unicode
payloads, headers, priorities, deadlines, freshness, budgets). Each ordered
pair: encode canonical → src, translate src → dst, decode dst, fidelity vs
original. Mean / min fidelity:

| src \ dst | text | binary | intent | offer |
|---|---|---|---|---|
| text | 0.854/0.650 | 0.854/0.650 | 0.446/0.150 | 0.444/0.188 |
| binary | 0.854/0.650 | **1.000/1.000** | 0.504/0.200 | 0.517/0.325 |
| intent | 0.504/0.200 | 0.504/0.200 | 0.504/0.200 | 0.477/0.238 |
| offer | 0.504/0.200 | 0.517/0.325 | 0.479/0.200 | 0.517/0.325 |

Wire bytes (mean): text 967 B, binary 995 B, intent 100 B, offer 100 B —
the JSON forms are small precisely because they throw most of the message
away. Encode+decode median: text 26 µs, binary 31 µs, intent 33 µs,
offer 134 µs (pure Python, this machine; reproduce with `./bin/rosetta bench`).

Honest readings:

- **Loss is asymmetric and irreversible.** binary→text→binary scores the
  same 0.854 as text alone; routing through the lossless form cannot
  resurrect what an earlier hop dropped. The gateway's job is to *say so*,
  with field names.
- **intent/offer are not message transports.** At ~0.50 mean fidelity they
  are declarations (a subscription, a negotiation), and treating them as
  envelopes for payloads is a category error the loss report makes visible.
- Fidelity weights (payload 0.30, path 0.15, headers 0.15, kind 0.10, …)
  are a stated choice, not a law — SPEC.md documents them so they can be
  argued with.

## Honest limits

- Modelled protocols, not wire-compatible with HTTP, any pub/sub broker, or
  any negotiation protocol. Do not point a real HTTP client at the text form.
- Semantic loss is bounded by the field model: anything not a canonical
  field (streaming, ordering guarantees, delivery semantics) is invisible
  to the accounting.
- Single-hop accounting; chained fidelity is measured end-to-end against
  the original, not composed.
- Pure-Python reference implementation; timings are indicative, not a
  performance claim. No auth/encryption; loss reports are only as
  trustworthy as the gateway emitting them (SPEC §security).

## Layout

- `rosetta/` — canonical model, loss accounting, four adapters, gateway
- `SPEC.md` — RFC-style specification (explicitly not an IETF document)
- `bench/` — deterministic benchmark + `results.json`
- `bin/rosetta` — CLI (`demo|bench|translate`, exit 0/2/1)
- `web/` — demo (honest label: in-browser simulation mirroring adapter rules)
- `tests/` — unittest suite, Python 3.10 + 3.12 in CI

MIT. Part of the GeltraxGT crazy-concepts protocol series.

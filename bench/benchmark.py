#!/usr/bin/env python3
"""Rosetta Gateway benchmark.

Deterministic corpus of canonical messages; for every ordered adapter pair
(4x4 = 16): encode canonical -> source wire, translate source -> destination,
decode destination, score fidelity against the original. Also records wire
bytes per form and median encode+decode microseconds per adapter.

Writes bench/results.json (or --output PATH).

If the Slice A core (rosetta.adapters / rosetta.gateway / rosetta.model) is
missing, this exits loudly with status 1 and writes nothing. There are no
placeholder numbers: results.json only ever contains measurements taken
against the real adapters.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from rosetta.adapters import ADAPTERS, get_adapter
    from rosetta.gateway import fidelity, translate
    from rosetta.model import Message

    CORE_AVAILABLE = True
    CORE_IMPORT_ERROR = None
except Exception as exc:  # ImportError or a broken core: either way, no numbers.
    CORE_AVAILABLE = False
    CORE_IMPORT_ERROR = exc

ADAPTER_NAMES = ("text", "binary", "intent", "offer")


def corpus() -> list:
    """Deterministic corpus: varied kinds, payloads, budgets, freshness.

    No randomness, no clock: the same messages on every run, so fidelity and
    wire-byte figures are exact and comparable across runs and machines.
    """
    return [
        # Fully populated request: every field set, so every form loses
        # something except binary.
        Message(
            id="bench-001",
            kind="request",
            path="/sensors/temperature",
            headers=(("Content-Type", "application/json"), ("X-Trace", "t-1")),
            payload=b'{"unit":"celsius"}',
            priority=9,
            seq=41,
            deadline_ms=250,
            max_staleness_s=30.0,
            min_change_pct=2.5,
            max_bytes=65536,
            quality_floor=0.8,
        ),
        # Plain response, defaults everywhere else.
        Message(
            id="bench-002",
            kind="response",
            path="/sensors/temperature",
            headers=(("Content-Type", "application/json"),),
            payload=b'{"value":21.5}',
        ),
        # Event with freshness budget (intent-native).
        Message(
            id="bench-003",
            kind="event",
            path="telemetry/temperature",
            payload=b"21.5",
            priority=3,
            seq=1007,
            max_staleness_s=5.0,
            min_change_pct=0.5,
        ),
        # Offer with negotiation budget (offer-native).
        Message(
            id="bench-004",
            kind="offer",
            path="/media/video",
            priority=7,
            deadline_ms=1000,
            max_bytes=1048576,
            quality_floor=0.95,
        ),
        # Empty payload, no headers, all defaults.
        Message(id="bench-005", kind="request", path="/ping"),
        # Binary payload with NULs and high bytes (text form must not care).
        Message(
            id="bench-006",
            kind="request",
            path="/blob",
            headers=(("Content-Type", "application/octet-stream"),),
            payload=bytes(range(256)),
            priority=0,
            seq=2**31 - 1,
        ),
        # Large-ish payload.
        Message(
            id="bench-007",
            kind="response",
            path="/report/daily",
            headers=(("Content-Type", "text/plain"), ("X-Region", "eu-west")),
            payload=(b"line of report data\n" * 512),
            priority=5,
            seq=12,
            deadline_ms=5000,
        ),
        # Event with no freshness set: intent must default it (reported).
        Message(
            id="bench-008",
            kind="event",
            path="alerts/cpu",
            payload=b"cpu>90%",
            priority=8,
            seq=99,
        ),
        # Offer with no budget set: offer must default it (reported).
        Message(id="bench-009", kind="offer", path="/media/audio", priority=2),
        # Request with deadline + budget but no freshness.
        Message(
            id="bench-010",
            kind="request",
            path="/checkout",
            headers=(("Authorization", "Bearer example"),),
            payload=b'{"cart":[1,2,3]}',
            priority=6,
            seq=7,
            deadline_ms=150,
            max_bytes=4096,
            quality_floor=0.5,
        ),
        # Response carrying freshness (unusual combination on purpose).
        Message(
            id="bench-011",
            kind="response",
            path="/feed/news",
            payload=b"headline",
            max_staleness_s=3600.0,
            min_change_pct=10.0,
        ),
        # Unicode path/headers, small payload, extreme priority/seq.
        Message(
            id="bench-012",
            kind="event",
            path="/capteurs/température",
            headers=(("X-Note", "déjà vu"),),
            payload="température: 21,5 °C".encode("utf-8"),
            priority=9,
            seq=0,
            deadline_ms=50,
            max_staleness_s=1.5,
            min_change_pct=0.1,
            max_bytes=128,
            quality_floor=0.1,
        ),
    ]


def _loss_entry_count(report) -> int:
    entries = getattr(report, "entries", None)
    if entries is not None:
        return len(entries)
    data = report.to_dict()
    if isinstance(data, dict) and isinstance(data.get("entries"), list):
        return len(data["entries"])
    return 0


def _median_encode_decode_us(adapter, messages, batches: int, inner: int) -> float:
    """Median microseconds for one encode+decode, batch-timed.

    Each batch runs encode+decode over the whole corpus `inner` times;
    per-operation time is batch_time / (inner * len(messages)). The median
    of batch estimates damps scheduler noise better than timing single
    microsecond-scale operations.
    """
    # Warm-up so first-call costs do not land in the first batch.
    for msg in messages:
        wire, _ = adapter.encode(msg)
        adapter.decode(wire)

    estimates = []
    for _ in range(batches):
        start = time.perf_counter_ns()
        for _ in range(inner):
            for msg in messages:
                wire, _ = adapter.encode(msg)
                adapter.decode(wire)
        elapsed_ns = time.perf_counter_ns() - start
        estimates.append(elapsed_ns / (inner * len(messages)) / 1000.0)
    return statistics.median(estimates)


def run_benchmark(batches: int = 15, inner: int = 20) -> dict:
    """Run the full benchmark against the real core. Returns results dict."""
    if not CORE_AVAILABLE:
        raise RuntimeError(
            "rosetta core adapters are unavailable "
            f"({type(CORE_IMPORT_ERROR).__name__}: {CORE_IMPORT_ERROR}); "
            "refusing to fabricate benchmark results"
        )
    missing = [name for name in ADAPTER_NAMES if name not in ADAPTERS]
    if missing:
        raise RuntimeError(
            f"rosetta core is present but adapters are missing: {missing}; "
            "refusing to fabricate benchmark results"
        )

    messages = corpus()

    # Wire bytes per form: encode the canonical corpus into each form.
    wire_bytes = {}
    encoded = {}  # (adapter_name, msg_index) -> bytes
    for name in ADAPTER_NAMES:
        adapter = get_adapter(name)
        sizes = []
        for i, msg in enumerate(messages):
            wire, _report = adapter.encode(msg)
            encoded[(name, i)] = wire
            sizes.append(len(wire))
        wire_bytes[name] = {
            "mean": statistics.fmean(sizes),
            "min": min(sizes),
            "max": max(sizes),
            "total": sum(sizes),
        }

    # Every ordered pair: canonical -> src wire -> translate -> dst wire ->
    # decode -> fidelity vs original.
    pairs = []
    for src in ADAPTER_NAMES:
        for dst in ADAPTER_NAMES:
            dst_adapter = get_adapter(dst)
            scores = []
            loss_counts = []
            dst_sizes = []
            for i, msg in enumerate(messages):
                src_wire = encoded[(src, i)]
                dst_wire, report = translate(src_wire, src, dst)
                recovered, decode_report = dst_adapter.decode(dst_wire)
                scores.append(fidelity(msg, recovered))
                loss_counts.append(
                    _loss_entry_count(report) + _loss_entry_count(decode_report)
                )
                dst_sizes.append(len(dst_wire))
            pairs.append(
                {
                    "src": src,
                    "dst": dst,
                    "fidelity_mean": statistics.fmean(scores),
                    "fidelity_min": min(scores),
                    "src_wire_bytes_mean": wire_bytes[src]["mean"],
                    "dst_wire_bytes_mean": statistics.fmean(dst_sizes),
                    "loss_entries_mean": statistics.fmean(loss_counts),
                }
            )

    timing = {}
    for name in ADAPTER_NAMES:
        adapter = get_adapter(name)
        timing[name] = {
            "encode_decode_median_us": _median_encode_decode_us(
                adapter, messages, batches=batches, inner=inner
            ),
            "batches": batches,
            "inner_repeats": inner,
            "corpus_size": len(messages),
        }

    return {
        "benchmark": "rosetta-gateway",
        "corpus_size": len(messages),
        "adapters": list(ADAPTER_NAMES),
        "python_version": sys.version.split()[0],
        "wire_bytes": wire_bytes,
        "timing_us": timing,
        "pairs": pairs,
    }


def format_summary(results: dict) -> str:
    lines = [
        f"Rosetta Gateway benchmark — corpus {results['corpus_size']} messages, "
        f"python {results['python_version']}",
        "",
        "Wire bytes per form (mean over corpus) / encode+decode median:",
    ]
    for name in results["adapters"]:
        wb = results["wire_bytes"][name]
        us = results["timing_us"][name]["encode_decode_median_us"]
        lines.append(
            f"  {name:<7} {wb['mean']:9.1f} B mean "
            f"(min {wb['min']}, max {wb['max']})   {us:8.2f} us median"
        )
    lines += ["", "Fidelity by ordered pair (mean / min over corpus):"]
    header = "  src\\dst " + "".join(f"{name:>16}" for name in results["adapters"])
    lines.append(header)
    by_pair = {(p["src"], p["dst"]): p for p in results["pairs"]}
    for src in results["adapters"]:
        row = f"  {src:<8}"
        for dst in results["adapters"]:
            p = by_pair[(src, dst)]
            row += f"  {p['fidelity_mean']:.3f}/{p['fidelity_min']:.3f}   "
        lines.append(row.rstrip())
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="benchmark.py",
        description="Rosetta Gateway benchmark (real adapters only; "
        "fails loudly if the core is missing).",
    )
    parser.add_argument(
        "--output",
        default=str(REPO_ROOT / "bench" / "results.json"),
        help="where to write results JSON (default: bench/results.json)",
    )
    parser.add_argument("--batches", type=int, default=15,
                        help="timing batches per adapter (default: 15)")
    parser.add_argument("--inner", type=int, default=20,
                        help="corpus repeats per timing batch (default: 20)")
    args = parser.parse_args(argv)

    if args.batches < 1 or args.inner < 1:
        parser.error("--batches and --inner must be >= 1")

    try:
        results = run_benchmark(batches=args.batches, inner=args.inner)
    except RuntimeError as exc:
        print(f"benchmark: error: {exc}", file=sys.stderr)
        print("benchmark: no results written.", file=sys.stderr)
        return 1

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(format_summary(results))
    print(f"\nWrote {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

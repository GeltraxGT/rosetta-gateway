"""Slice B tests: SPEC.md, bench/benchmark.py, bin/rosetta CLI.

Core-dependent tests skip cleanly when the Slice A core
(rosetta.adapters / rosetta.gateway / rosetta.model) is not present yet.
When the core is absent, the benchmark and CLI must fail loudly instead of
fabricating numbers — that behaviour is tested too.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "bin" / "rosetta"
BENCH = REPO_ROOT / "bench" / "benchmark.py"
SPEC = REPO_ROOT / "SPEC.md"

sys.path.insert(0, str(REPO_ROOT))

try:
    from rosetta.adapters import ADAPTERS, get_adapter
    from rosetta.gateway import fidelity, translate  # noqa: F401
    from rosetta.model import Message

    CORE_AVAILABLE = all(
        name in ADAPTERS for name in ("text", "binary", "intent", "offer")
    )
except Exception:
    CORE_AVAILABLE = False


def load_benchmark():
    spec = importlib.util.spec_from_file_location("rosetta_benchmark", BENCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_cli(*argv, stdin=b""):
    return subprocess.run(
        [sys.executable, str(CLI), *argv],
        input=stdin,
        capture_output=True,
        timeout=120,
    )


class TestSpecAndCliSurface(unittest.TestCase):
    """Checks that must hold with or without the core."""

    def test_spec_exists_and_is_not_ietf(self):
        text = SPEC.read_text(encoding="utf-8")
        self.assertIn("not an IETF", text)
        self.assertIn("Field-carriage", text)
        for name in ("text", "binary", "intent", "offer"):
            self.assertIn(f"`{name}`", text)
        for kind in ("dropped", "coerced", "truncated", "defaulted"):
            self.assertIn(kind, text)
        # Fidelity weights from the contract.
        for weight in ("0.30", "0.15", "0.10", "0.05", "0.075"):
            self.assertIn(weight, text)
        self.assertIn("Honest limits", text)
        self.assertIn("header injection", text.lower())

    def test_cli_is_executable(self):
        self.assertTrue(os.access(CLI, os.X_OK), "bin/rosetta lacks exec bit")

    def test_cli_help_exit_0(self):
        result = run_cli("--help")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"translate", result.stdout)

    def test_cli_no_args_is_usage_error(self):
        self.assertEqual(run_cli().returncode, 2)

    def test_cli_unknown_subcommand_is_usage_error(self):
        self.assertEqual(run_cli("frobnicate").returncode, 2)

    def test_cli_translate_unknown_adapter_is_usage_error(self):
        result = run_cli("translate", "--from", "smoke-signals", "--to", "text")
        self.assertEqual(result.returncode, 2)

    def test_cli_translate_missing_args_is_usage_error(self):
        self.assertEqual(run_cli("translate", "--from", "text").returncode, 2)


@unittest.skipIf(CORE_AVAILABLE, "core present: loud-failure path not taken")
class TestMissingCoreFailsLoudly(unittest.TestCase):
    def test_benchmark_exits_nonzero_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "results.json"
            result = subprocess.run(
                [sys.executable, str(BENCH), "--output", str(output)],
                capture_output=True,
                timeout=60,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn(b"unavailable", result.stderr)
            self.assertFalse(output.exists(), "fabricated results.json written")

    def test_cli_demo_and_translate_exit_1(self):
        self.assertEqual(run_cli("demo").returncode, 1)
        result = run_cli(
            "translate", "--from", "text", "--to", "binary", stdin=b"GET / HTTP/1.1\r\n\r\n"
        )
        self.assertEqual(result.returncode, 1)


@unittest.skipUnless(CORE_AVAILABLE, "Slice A core not present yet")
class TestBenchmark(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.benchmark = load_benchmark()

    def test_corpus_is_deterministic_and_varied(self):
        first = self.benchmark.corpus()
        second = self.benchmark.corpus()
        self.assertEqual(first, second)
        self.assertGreaterEqual(len(first), 8)
        self.assertEqual(
            {m.kind for m in first},
            {"request", "response", "event", "offer"},
        )
        self.assertEqual(len({m.id for m in first}), len(first))
        self.assertTrue(any(m.payload == b"" for m in first))
        self.assertTrue(any(len(m.payload) > 1000 for m in first))
        self.assertTrue(any(m.max_staleness_s is not None for m in first))
        self.assertTrue(any(m.max_bytes is not None for m in first))

    def test_run_benchmark_covers_all_16_pairs(self):
        results = self.benchmark.run_benchmark(batches=3, inner=2)
        self.assertEqual(len(results["pairs"]), 16)
        combos = {(p["src"], p["dst"]) for p in results["pairs"]}
        self.assertEqual(
            combos,
            {
                (src, dst)
                for src in ("text", "binary", "intent", "offer")
                for dst in ("text", "binary", "intent", "offer")
            },
        )
        for pair in results["pairs"]:
            self.assertGreaterEqual(pair["fidelity_mean"], 0.0)
            self.assertLessEqual(pair["fidelity_mean"], 1.0)
            self.assertLessEqual(pair["fidelity_min"], pair["fidelity_mean"])
            self.assertGreater(pair["src_wire_bytes_mean"], 0)
            self.assertGreater(pair["dst_wire_bytes_mean"], 0)

    def test_binary_to_binary_is_lossless(self):
        results = self.benchmark.run_benchmark(batches=2, inner=1)
        pair = next(
            p for p in results["pairs"]
            if p["src"] == "binary" and p["dst"] == "binary"
        )
        self.assertAlmostEqual(pair["fidelity_mean"], 1.0)
        self.assertAlmostEqual(pair["fidelity_min"], 1.0)

    def test_wire_bytes_and_timing_present(self):
        results = self.benchmark.run_benchmark(batches=2, inner=1)
        for name in ("text", "binary", "intent", "offer"):
            self.assertGreater(results["wire_bytes"][name]["mean"], 0)
            self.assertGreater(
                results["timing_us"][name]["encode_decode_median_us"], 0
            )

    def test_benchmark_main_writes_results_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "results.json"
            rc = self.benchmark.main(
                ["--output", str(output), "--batches", "2", "--inner", "1"]
            )
            self.assertEqual(rc, 0)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(data["pairs"]), 16)
            self.assertEqual(data["corpus_size"], len(self.benchmark.corpus()))


@unittest.skipUnless(CORE_AVAILABLE, "Slice A core not present yet")
class TestCliWithCore(unittest.TestCase):
    def sample_message(self):
        return Message(
            id="cli-1",
            kind="request",
            path="/sensors/temperature",
            headers=(("Content-Type", "application/json"),),
            payload=b'{"unit":"celsius"}',
            priority=9,
            seq=41,
            deadline_ms=250,
        )

    def test_demo_exit_0_and_shows_losses_and_fidelity(self):
        result = run_cli("demo")
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        out = result.stdout.decode()
        self.assertIn("fidelity", out)
        self.assertIn("binary", out)
        self.assertIn("dropped", out)

    def test_translate_text_to_binary_stdout_bytes_stderr_json_lines(self):
        msg = self.sample_message()
        text_wire, _ = get_adapter("text").encode(msg)
        result = run_cli(
            "translate", "--from", "text", "--to", "binary", stdin=text_wire
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        recovered, _ = get_adapter("binary").decode(result.stdout)
        self.assertEqual(recovered.id, msg.id)
        self.assertEqual(recovered.path, msg.path)
        self.assertEqual(recovered.payload, msg.payload)
        # Every stderr line is a JSON object; priority was dropped by the
        # text form, so the loss must be named, never silent.
        lines = [json.loads(line) for line in result.stderr.decode().splitlines() if line.strip()]
        self.assertTrue(lines)
        fields = {line.get("field") for line in lines}
        self.assertIn("priority", fields)

    def test_translate_binary_to_binary_is_lossless(self):
        msg = self.sample_message()
        wire, _ = get_adapter("binary").encode(msg)
        result = run_cli(
            "translate", "--from", "binary", "--to", "binary", stdin=wire
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        recovered, _ = get_adapter("binary").decode(result.stdout)
        self.assertEqual(recovered, msg)
        lines = [json.loads(line) for line in result.stderr.decode().splitlines() if line.strip()]
        self.assertEqual(lines, [{"lossless": True}])

    def test_translate_malformed_input_exit_1(self):
        result = run_cli(
            "translate", "--from", "binary", "--to", "text",
            stdin=b"this is not a binary frame",
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")

    def test_bench_subcommand_writes_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "results.json"
            result = run_cli("bench", "--output", str(output))
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(len(data["pairs"]), 16)


if __name__ == "__main__":
    unittest.main()

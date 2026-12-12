import unittest

from rosetta import (
    ADAPTERS,
    AdapterError,
    LossEntry,
    LossKind,
    LossReport,
    Message,
    fidelity,
    get_adapter,
    round_trip,
    translate,
)
from rosetta.gateway import WEIGHTS


def full_message(**overrides):
    """A message with every canonical field set to a non-default value."""
    fields = dict(
        id="msg-1",
        kind="request",
        path="/sensors/temp",
        headers=(("Content-Type", "application/json"), ("X-Trace", "abc")),
        payload=b'{"c":21.5}\x00\xff',
        priority=8,
        seq=42,
        deadline_ms=1500,
        max_staleness_s=30.0,
        min_change_pct=2.5,
        max_bytes=4096,
        quality_floor=0.8,
    )
    fields.update(overrides)
    return Message(**fields)


class TestModel(unittest.TestCase):
    def test_validation_rejects_bad_kind_priority_payload(self):
        with self.assertRaises(ValueError):
            full_message(kind="teleport")
        with self.assertRaises(ValueError):
            full_message(priority=10)
        with self.assertRaises(ValueError):
            full_message(priority=-1)
        with self.assertRaises(ValueError):
            full_message(payload="not bytes")
        with self.assertRaises(ValueError):
            full_message(seq=-1)

    def test_header_injection_rejected(self):
        with self.assertRaises(ValueError):
            full_message(headers=(("X-Test", "ok\r\nInjected: yes"),))
        with self.assertRaises(ValueError):
            full_message(headers=(("X-Test\nInjected", "yes"),))
        with self.assertRaises(ValueError):
            full_message(path="/x\r\nInjected: yes")

    def test_header_helpers(self):
        msg = full_message()
        self.assertEqual(msg.header("content-type"), "application/json")
        self.assertIsNone(msg.header("missing"))
        changed = msg.with_headers({"A": "1"})
        self.assertEqual(changed.headers, (("A", "1"),))
        self.assertEqual(msg.headers[0], ("Content-Type", "application/json"))


class TestLoss(unittest.TestCase):
    def test_report_basics(self):
        empty = LossReport()
        self.assertTrue(empty.lossless)
        self.assertEqual(empty.fields, set())
        entry = LossEntry("payload", LossKind.DROPPED, "gone")
        report = LossReport((entry,))
        self.assertFalse(report.lossless)
        self.assertEqual(report.fields, {"payload"})
        merged = empty.merge(report)
        self.assertEqual(merged.entries, (entry,))
        self.assertEqual(
            report.to_dict(),
            {"lossless": False,
             "entries": [{"field": "payload", "kind": "dropped", "detail": "gone"}]},
        )
        with self.assertRaises(ValueError):
            LossEntry("payload", "vanished", "nope")


class TestBinary(unittest.TestCase):
    def test_lossless_round_trip_all_fields(self):
        for kind in ("request", "response", "event", "offer"):
            msg = full_message(kind=kind)
            recovered, report = round_trip(msg, "binary")
            self.assertEqual(recovered, msg)
            self.assertTrue(report.lossless)
            self.assertEqual(fidelity(msg, recovered), 1.0)

    def test_lossless_round_trip_defaults_and_empty(self):
        msg = Message(id="m", kind="event", path="topic/x")
        recovered, report = round_trip(msg, "binary")
        self.assertEqual(recovered, msg)
        self.assertTrue(report.lossless)

    def test_corrupt_and_truncated_raise(self):
        adapter = get_adapter("binary")
        data, _ = adapter.encode(full_message())
        for bad in (b"", b"RS", b"XX" + data[2:], data[:2] + b"\x09" + data[3:],
                    data[:-1], data[:10], data + b"\x63\x00\x00\x00\x00"):
            with self.assertRaises(AdapterError, msg=repr(bad[:20])):
                adapter.decode(bad)

    def test_unknown_and_duplicate_tags_raise(self):
        adapter = get_adapter("binary")
        data, _ = adapter.encode(full_message())
        # Append a second id field (tag 1, len 1, "x").
        with self.assertRaises(AdapterError):
            adapter.decode(data + b"\x01\x00\x00\x00\x01x")


class TestText(unittest.TestCase):
    def test_silent_loss_enforcement(self):
        msg = full_message()
        _, report = get_adapter("text").encode(msg)
        for field in ("priority", "deadline_ms", "max_staleness_s",
                      "min_change_pct", "max_bytes", "quality_floor"):
            self.assertIn(field, report.fields)
        dropped = {e.field for e in report.entries if e.kind == LossKind.DROPPED}
        self.assertEqual(dropped, {"priority", "deadline_ms", "max_staleness_s",
                                   "min_change_pct", "max_bytes", "quality_floor"})

    def test_round_trip_carried_fields(self):
        msg = full_message()
        recovered, _ = round_trip(msg, "text")
        self.assertEqual(recovered.id, msg.id)
        self.assertEqual(recovered.kind, "request")
        self.assertEqual(recovered.path, msg.path)
        self.assertEqual(recovered.headers, msg.headers)
        self.assertEqual(recovered.payload, msg.payload)
        self.assertEqual(recovered.seq, msg.seq)
        self.assertEqual(recovered.priority, 5)

    def test_response_round_trip(self):
        msg = full_message(kind="response")
        data, _ = get_adapter("text").encode(msg)
        self.assertTrue(data.startswith(b"HTTP/1.1 200 OK"))
        recovered, _ = round_trip(msg, "text")
        self.assertEqual(recovered.kind, "response")
        self.assertEqual(recovered.path, msg.path)

    def test_kind_coercion_reported(self):
        for kind in ("event", "offer"):
            _, report = get_adapter("text").encode(full_message(kind=kind))
            coerced = {e.field for e in report.entries if e.kind == LossKind.COERCED}
            self.assertIn("kind", coerced)
            recovered, _ = round_trip(full_message(kind=kind), "text")
            self.assertEqual(recovered.kind, "request")

    def test_decode_defaults_reported(self):
        data = b"GET /plain HTTP/1.1\r\nHost: example\r\n\r\nbody"
        msg, report = get_adapter("text").decode(data)
        self.assertEqual(msg.payload, b"body")
        self.assertEqual(msg.priority, 5)
        self.assertEqual(msg.seq, 0)
        for field in ("id", "seq", "priority", "deadline_ms"):
            self.assertIn(field, report.fields)

    def test_header_injection_on_wire_rejected(self):
        adapter = get_adapter("text")
        with self.assertRaises(AdapterError):
            adapter.decode(b"GET /x HTTP/1.1\r\n folded\r\n\r\n")
        with self.assertRaises(AdapterError):
            adapter.decode(b"GET /x HTTP/1.1\r\nBadLineWithoutColon\r\n\r\n")
        with self.assertRaises(AdapterError):
            adapter.decode(b"no separator at all")

    def test_reserved_header_collision_reported(self):
        msg = full_message(headers=(("X-Seq", "999"),))
        recovered, report = round_trip(msg, "text")
        self.assertEqual(recovered.seq, msg.seq)
        self.assertIn("headers", report.fields)


class TestIntent(unittest.TestCase):
    def test_silent_loss_enforcement(self):
        msg = full_message(kind="event")
        _, report = get_adapter("intent").encode(msg)
        dropped = {e.field for e in report.entries if e.kind == LossKind.DROPPED}
        self.assertEqual(dropped, {"payload", "headers", "seq", "deadline_ms",
                                   "max_bytes", "quality_floor"})

    def test_round_trip_carried_fields_and_kind_forced(self):
        recovered, report = round_trip(full_message(kind="request"), "intent")
        self.assertEqual(recovered.kind, "event")
        self.assertEqual(recovered.path, "/sensors/temp")
        self.assertEqual(recovered.priority, 8)
        self.assertEqual(recovered.max_staleness_s, 30.0)
        self.assertEqual(recovered.min_change_pct, 2.5)
        self.assertEqual(recovered.payload, b"")
        coerced = {e.field for e in report.entries if e.kind == LossKind.COERCED}
        self.assertIn("kind", coerced)

    def test_unset_freshness_defaults_reported(self):
        msg = Message(id="m", kind="event", path="topic/x")
        recovered, report = round_trip(msg, "intent")
        defaulted = {e.field for e in report.entries if e.kind == LossKind.DEFAULTED}
        self.assertIn("max_staleness_s", defaulted)
        self.assertIn("min_change_pct", defaulted)
        self.assertIsNotNone(recovered.max_staleness_s)
        self.assertIsNotNone(recovered.min_change_pct)

    def test_bad_json_raises(self):
        adapter = get_adapter("intent")
        for bad in (b"not json", b"[1,2]", b'{"priority": 3}'):
            with self.assertRaises(AdapterError):
                adapter.decode(bad)


class TestOffer(unittest.TestCase):
    def test_silent_loss_enforcement(self):
        msg = full_message(kind="offer")
        _, report = get_adapter("offer").encode(msg)
        dropped = {e.field for e in report.entries if e.kind == LossKind.DROPPED}
        self.assertEqual(dropped, {"payload", "headers", "seq",
                                   "max_staleness_s", "min_change_pct"})

    def test_round_trip_carried_fields_and_kind_forced(self):
        recovered, report = round_trip(full_message(kind="request"), "offer")
        self.assertEqual(recovered.kind, "offer")
        self.assertEqual(recovered.path, "/sensors/temp")
        self.assertEqual(recovered.priority, 8)
        self.assertEqual(recovered.deadline_ms, 1500)
        self.assertEqual(recovered.max_bytes, 4096)
        self.assertEqual(recovered.quality_floor, 0.8)
        coerced = {e.field for e in report.entries if e.kind == LossKind.COERCED}
        self.assertIn("kind", coerced)

    def test_unset_budget_defaults_reported(self):
        msg = Message(id="m", kind="offer", path="/thing")
        recovered, report = round_trip(msg, "offer")
        defaulted = {e.field for e in report.entries if e.kind == LossKind.DEFAULTED}
        self.assertIn("max_bytes", defaulted)
        self.assertIn("quality_floor", defaulted)
        self.assertIsNotNone(recovered.max_bytes)
        self.assertIsNotNone(recovered.quality_floor)

    def test_bad_json_raises(self):
        adapter = get_adapter("offer")
        for bad in (b"not json", b'"str"', b'{"priority": 3}'):
            with self.assertRaises(AdapterError):
                adapter.decode(bad)


class TestGateway(unittest.TestCase):
    def test_registry(self):
        self.assertEqual(set(ADAPTERS), {"text", "binary", "intent", "offer"})
        for name, adapter in ADAPTERS.items():
            self.assertEqual(adapter.name, name)
            self.assertIs(get_adapter(name), adapter)
        with self.assertRaises(AdapterError):
            get_adapter("smoke-signal")

    def test_weights_sum_to_one(self):
        self.assertAlmostEqual(sum(WEIGHTS.values()), 1.0, places=9)
        self.assertEqual(WEIGHTS["payload"], 0.30)
        self.assertEqual(WEIGHTS["path"], 0.15)
        self.assertEqual(WEIGHTS["kind"], 0.10)
        self.assertEqual(WEIGHTS["headers"], 0.15)
        self.assertAlmostEqual(WEIGHTS["max_staleness_s"] + WEIGHTS["min_change_pct"], 0.075)
        self.assertAlmostEqual(WEIGHTS["max_bytes"] + WEIGHTS["quality_floor"], 0.075)

    def test_fidelity_lossy_below_one(self):
        msg = full_message()
        for via in ("text", "intent", "offer"):
            recovered, _ = round_trip(msg, via)
            score = fidelity(msg, recovered)
            self.assertLess(score, 1.0, via)
            self.assertGreaterEqual(score, 0.0, via)
        self.assertEqual(fidelity(msg, msg), 1.0)

    def test_fidelity_headers_partial_credit(self):
        msg = full_message()
        half = full_message(headers=(("Content-Type", "application/json"), ("X-Trace", "other")))
        score = fidelity(msg, half)
        self.assertAlmostEqual(score, 1.0 - WEIGHTS["headers"] / 2, places=9)

    def test_fidelity_id_excluded(self):
        self.assertEqual(fidelity(full_message(), full_message(id="other")), 1.0)

    def test_translate_text_binary_intent_merged_losses(self):
        msg = full_message(kind="event")
        text_data, _ = get_adapter("text").encode(msg)
        binary_data, report1 = translate(text_data, "text", "binary")
        # Binary encode is lossless; losses come from the text decode side.
        self.assertIn("priority", report1.fields)
        intent_data, report2 = translate(binary_data, "binary", "intent")
        for field in ("payload", "headers", "seq"):
            self.assertIn(field, report2.fields)
        recovered, _ = get_adapter("intent").decode(intent_data)
        self.assertEqual(recovered.kind, "event")
        self.assertEqual(recovered.path, msg.path)

    def test_translate_same_form_and_unknown(self):
        msg = full_message()
        data, _ = get_adapter("binary").encode(msg)
        out, report = translate(data, "binary", "binary")
        self.assertEqual(out, data)
        self.assertTrue(report.lossless)
        with self.assertRaises(AdapterError):
            translate(data, "binary", "nope")


if __name__ == "__main__":
    unittest.main()

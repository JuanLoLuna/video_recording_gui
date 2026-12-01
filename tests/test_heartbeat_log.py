"""HeartbeatLogReader with synthetic jsonl files (no Qt)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from backend.heartbeat_log import HeartbeatLogReader


def line(**rec):
    return json.dumps(rec) + "\n"


def pulse(seq, wall_s):
    return line(rec="pulse", seq=seq, segment=0, wall_ns=int(wall_s * 1e9), late_ns=10, interval_ns=1)


class Reader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = Path(self.tmp.name) / "heartbeat_a.jsonl"
        self.b = Path(self.tmp.name) / "heartbeat_b.jsonl"

    def test_counts_and_last_pulse(self):
        self.a.write_text(line(rec="header") + pulse(0, 1000) + pulse(1, 1010))
        r = HeartbeatLogReader()
        s = r.poll(self.a, now_s=1013)
        self.assertEqual(s.pulses, 2)
        self.assertEqual(s.last_pulse_wall_s, 1010)
        self.assertAlmostEqual(s.seconds_since_last_pulse, 3)
        self.assertEqual((s.errors, s.timeline_breaks, s.line3_state), (0, 0, ""))

    def test_incremental_reads_only_new_bytes(self):
        self.a.write_text(pulse(0, 1000))
        r = HeartbeatLogReader()
        r.poll(self.a)
        off = r._offset
        self.assertEqual(off, self.a.stat().st_size)
        with open(self.a, "a") as f:
            f.write(pulse(1, 1010))
        s = r.poll(self.a)
        self.assertEqual(s.pulses, 2)
        self.assertEqual(r._offset, self.a.stat().st_size)
        self.assertEqual(r.poll(self.a).pulses, 2)         # nothing new: not double counted

    def test_partial_last_line_waits(self):
        full = pulse(1, 1010)
        self.a.write_text(pulse(0, 1000) + full[:20])
        r = HeartbeatLogReader()
        self.assertEqual(r.poll(self.a).pulses, 1)
        with open(self.a, "a") as f:
            f.write(full[20:])
        self.assertEqual(r.poll(self.a).pulses, 2)

    def test_errors_breaks_health(self):
        self.a.write_text(
            line(rec="error", line=2, detail="OSError('x')") + line(rec="error", segment=0, detail="boom")
            + line(rec="timeline_break", segment=1) + line(rec="health", line=3, state="up")
            + line(rec="health", line=3, state="down") + "not json\n" + "\n")
        s = HeartbeatLogReader().poll(self.a)
        self.assertEqual(s.errors, 2)
        self.assertIn("boom", s.last_error)
        self.assertEqual(s.timeline_breaks, 1)
        self.assertEqual(s.line3_state, "down")

    def test_rollover_keeps_totals(self):
        self.a.write_text(pulse(0, 1000) + pulse(1, 1010) + line(rec="error", detail="e1"))
        self.b.write_text(line(rec="header") + pulse(2, 1100))
        r = HeartbeatLogReader()
        r.poll(self.a)
        s = r.poll(self.b)
        self.assertEqual((s.pulses, s.errors, s.last_pulse_wall_s), (3, 1, 1100))
        with open(self.b, "a") as f:
            f.write(pulse(3, 1110))
        self.assertEqual(r.poll(self.b).pulses, 4)

    def test_missing_file_none_and_reset(self):
        r = HeartbeatLogReader()
        self.assertEqual(r.poll(Path(self.tmp.name) / "nope.jsonl").pulses, 0)
        self.assertEqual(r.poll(None).pulses, 0)
        self.a.write_text(pulse(0, 1))
        self.assertEqual(r.poll(self.a).pulses, 1)
        r.reset()
        self.assertEqual(r.summary().pulses, 0)

    def test_truncated_file_restarts(self):
        self.a.write_text(pulse(0, 1) + pulse(1, 2))
        r = HeartbeatLogReader()
        r.poll(self.a)
        self.a.write_text(pulse(5, 9))
        self.assertEqual(r.poll(self.a).pulses, 3)


if __name__ == "__main__":
    unittest.main()

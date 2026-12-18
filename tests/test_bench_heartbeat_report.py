"""scripts/bench_heartbeat_report.py: no-gap check, offset-two-ways check, CLI."""
import contextlib
import csv
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
spec = importlib.util.spec_from_file_location("bench_heartbeat_report", SCRIPTS / "bench_heartbeat_report.py")
bhr = importlib.util.module_from_spec(spec)
sys.modules["bench_heartbeat_report"] = bhr
spec.loader.exec_module(bhr)

WALL0 = 1_795_122_642_000_000_000  # 2026-11-19T21:10:42Z
MONO0 = 571_000_000_000_000


def make_log(intervals_s, max_interval=4.0, stop=True, extra=(), segments=None, header_count=1):
    """List of heartbeat records: header, pulses with the given intervals (first pulse at t=0)."""
    recs = []
    for i in range(header_count):
        recs.append({"rec": "header", "instance": f"inst{i}", "version": "0.1.0", "segment": 0,
                     "config": {"min_interval_s": 2.0, "max_interval_s": max_interval}})
    t = 0.0
    for i in range(len(intervals_s) + 1):
        if i:
            t += intervals_s[i - 1]
        recs.append({"rec": "pulse", "seq": i + 1,
                     "segment": segments[i] if segments else 0,
                     "w0_mono_ns": MONO0 + int(t * 1e9), "wall_ns": WALL0 + int(t * 1e9)})
    recs.extend(extra)
    if stop:
        recs.append({"rec": "stop", "reason": "interrupted"})
    for r in recs:
        r["_file"] = "x.jsonl"
    return recs


def write_log(path, recs):
    with open(path, "w") as f:
        for r in recs:
            f.write(json.dumps({k: v for k, v in r.items() if k != "_file"}) + "\n")


def clean_intervals(n=40):
    rng = np.random.default_rng(1)
    return list(rng.uniform(2.0, 4.0, n))


class GapCheckTests(unittest.TestCase):
    def test_clean_passes(self):
        s, rows, _ = bhr.gap_check(make_log(clean_intervals()))
        self.assertEqual(s["verdict"], "PASS", s["reasons"])
        self.assertEqual(len(rows), 40)
        self.assertLessEqual(s["largest_interval_s"], 4.0)
        self.assertTrue(s["stop_record"])

    def test_five_second_gap_fails(self):
        iv = clean_intervals()
        iv[10] = 5.0
        s, _, _ = bhr.gap_check(make_log(iv))
        self.assertEqual(s["verdict"], "FAIL")
        self.assertAlmostEqual(s["largest_interval_s"], 5.0, places=3)
        self.assertTrue(any("above max_interval_s" in r for r in s["reasons"]))

    def test_within_tolerance_passes(self):
        iv = clean_intervals()
        iv[3] = 4.09
        s, _, _ = bhr.gap_check(make_log(iv))
        self.assertEqual(s["verdict"], "PASS", s["reasons"])

    def test_timeline_break_fails(self):
        s, _, _ = bhr.gap_check(make_log(clean_intervals(), extra=[{"rec": "timeline_break"}]))
        self.assertEqual(s["verdict"], "FAIL")
        self.assertTrue(any("timeline_break" in r for r in s["reasons"]))

    def test_missing_stop_fails_and_is_reported(self):
        s, _, _ = bhr.gap_check(make_log(clean_intervals(), stop=False))
        self.assertEqual(s["verdict"], "FAIL")
        self.assertFalse(s["stop_record"])
        self.assertTrue(any("stop record" in r for r in s["reasons"]))

    def test_two_segments_fail(self):
        n = 41
        segs = [0] * 20 + [1] * (n - 20)
        s, _, _ = bhr.gap_check(make_log(clean_intervals(40), segments=segs))
        self.assertEqual(s["verdict"], "FAIL")
        self.assertTrue(any("segments" in r for r in s["reasons"]))

    def test_two_headers_fail(self):
        s, _, _ = bhr.gap_check(make_log(clean_intervals(), header_count=2))
        self.assertEqual(s["verdict"], "FAIL")

    def test_kill_spanning_interval(self):
        iv = [3.0] * 10
        kill = WALL0 + int(4.5e9)  # inside interval seq 2 -> 3 (t = 3..6 s)
        s, _, _ = bhr.gap_check(make_log(iv), [kill])
        k = s["kills"][0]["spanning_interval"]
        self.assertEqual((k["seq_from"], k["seq_to"]), (2, 3))
        self.assertEqual(s["verdict"], "PASS", s["reasons"])

    def test_kill_outside_log_fails(self):
        s, _, _ = bhr.gap_check(make_log([3.0] * 5), [WALL0 + int(1e12)])
        self.assertEqual(s["verdict"], "FAIL")


def video_rows(seqs, bias_ms=0.0, noise=None, fps=30.0, believed_offset_ms=0.0):
    rows = []
    for s in seqs:
        hb = MONO0 + s * 3_000_000_000
        true = hb + 10_000_000
        n = 0.0 if noise is None else noise[s % len(noise)]
        believed = true + int((bias_ms + n + believed_offset_ms) * 1e6)
        rows.append({"seq": s, "segment": 0, "heartbeat_mono_ns": hb, "true_mono_ns": true,
                     "believed_mono_ns": believed, "error_ms": bias_ms, "frame_index": s * 90})
    return rows


def adc_rows(seqs, app_err_ms=0.0):
    rows = []
    for s in seqs:
        hb = MONO0 + s * 3_000_000_000
        rows.append({"seq": s, "segment": 0, "heartbeat_mono_ns": hb, "true_mono_ns": hb + 2_000_000,
                     "app_mono_ns": hb + 2_000_000 + int(app_err_ms * 1e6),
                     "error_ms": app_err_ms, "sample_index": s * 1000})
    return rows


class OffsetCheckTests(unittest.TestCase):
    def test_agreeing_within_half_frame_passes(self):
        seqs = range(1, 61)
        # ADC app-vs-true error within +/- 16.7 ms at 30 fps
        noise = [-8.0, -3.0, 0.0, 4.0, 9.0, 12.0]
        adc = adc_rows(seqs)
        for r in adc:
            r["app_mono_ns"] += int(noise[r["seq"] % len(noise)] * 1e6)
        s, rows = bhr.offset_check("cam0", video_rows(seqs), adc, 30.0)
        self.assertEqual(s["verdict"], "PASS", s["reasons"])
        self.assertEqual(s["n_matched"], 60)
        self.assertEqual(len(rows), 60)
        self.assertEqual(s["n_video_only"], 0)

    def test_adc_app_40ms_off_fails(self):
        seqs = range(1, 61)
        s, _ = bhr.offset_check("cam0", video_rows(seqs), adc_rows(seqs, app_err_ms=40.0), 30.0)
        self.assertEqual(s["verdict"], "FAIL")
        self.assertAlmostEqual(abs(s["diff_ms"]["median"]), 40.0, places=3)
        self.assertEqual(s["frac_within_one_frame"], 0.0)

    def test_video_believed_offset_does_not_affect_verdict(self):
        seqs = range(1, 61)
        s, rows = bhr.offset_check("cam0", video_rows(seqs, believed_offset_ms=-98.0),
                                   adc_rows(seqs), 30.0)
        self.assertEqual(s["verdict"], "PASS", s["reasons"])
        self.assertAlmostEqual(s["diff_ms"]["median"], 0.0, places=6)
        g = s["gui_frame_time_offset_ms"]
        self.assertAlmostEqual(g["median"], -98.0, places=6)
        self.assertAlmostEqual(g["p5"], -98.0, places=6)
        self.assertAlmostEqual(g["p95"], -98.0, places=6)
        self.assertAlmostEqual(g["std"], 0.0, places=6)
        self.assertAlmostEqual(rows[0]["gui_frame_time_offset_ms"], -98.0, places=6)

    def test_diff_sign_and_quantities(self):
        s, rows = bhr.offset_check("c", video_rows([1], believed_offset_ms=5.0),
                                   adc_rows([1], app_err_ms=3.0), 30.0)
        r = rows[0]
        # video true = hb + 10 ms; adc true = hb + 2 ms; adc app = hb + 5 ms
        self.assertAlmostEqual(r["via_server_exe_ms"], -5.0)
        self.assertAlmostEqual(r["via_led_adc_ms"], -8.0)
        self.assertAlmostEqual(r["diff_ms"], 3.0)
        self.assertAlmostEqual(r["gui_frame_time_offset_ms"], 5.0)

    def test_reject_rows_dropped_either_side(self):
        seqs = range(1, 11)
        v, a = video_rows(seqs), adc_rows(seqs)
        for r in v:
            r["block_verdict"] = "reject" if r["seq"] in (1, 2) else "nominal"
        for r in a:
            r["block_verdict"] = "reject" if r["seq"] in (2, 3, 4) else "degraded"
        s, rows = bhr.offset_check("c", v, a, 30.0)
        self.assertEqual(s["n_matched"], 6)  # 5..10
        self.assertEqual(sorted(r["seq"] for r in rows), list(range(5, 11)))
        f = s["block_verdict_filter"]
        self.assertEqual(f["video"], {"column_present": True, "n_rejected": 2})
        self.assertEqual(f["adc"], {"column_present": True, "n_rejected": 3})

    def test_missing_block_verdict_keeps_all_and_says_so(self):
        seqs = range(1, 11)
        s, _ = bhr.offset_check("c", video_rows(seqs), adc_rows(seqs), 30.0)
        self.assertEqual(s["n_matched"], 10)
        f = s["block_verdict_filter"]
        self.assertFalse(f["video"]["column_present"])
        self.assertFalse(f["adc"]["column_present"])
        self.assertIn("no block_verdict column", f["video"]["note"])

    def test_unmatched_counted_each_side(self):
        s, _ = bhr.offset_check("c", video_rows(range(1, 11)), adc_rows(range(4, 14)), 30.0)
        self.assertEqual(s["n_matched"], 7)
        self.assertEqual(s["n_video_only"], 3)
        self.assertEqual(s["n_adc_only"], 3)

    def test_empty_value_row_is_unusable(self):
        v = video_rows(range(1, 6))
        v[0]["true_mono_ns"] = ""
        s, _ = bhr.offset_check("c", v, adc_rows(range(1, 6)), 30.0)
        self.assertEqual(s["n_matched"], 4)
        self.assertEqual(s["n_video_rows_unusable"], 1)

    def test_no_match_fails(self):
        s, _ = bhr.offset_check("c", video_rows([1, 2]), adc_rows([8, 9]), 30.0)
        self.assertEqual(s["verdict"], "FAIL")


def write_csv(path, rows, cols):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return bhr.main(argv)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.log = self.d / "hb.jsonl"
        write_log(self.log, make_log(clean_intervals()))

    def test_gap_only(self):
        out = self.d / "out"
        rc = self.run_cli(["--log", str(self.log), "--out", str(out)])
        self.assertEqual(rc, 0)
        self.assertTrue((out / "results" / "gap_check.csv").exists())
        self.assertTrue((out / "figures" / "intervals.png").exists())
        self.assertTrue((out / "README.md").exists())
        s = json.loads((out / "results" / "summary.json").read_text())
        self.assertEqual(s["gap_check"]["verdict"], "PASS")
        self.assertEqual(s["overall"], "PASS")

    def test_gap_fail_exit_1(self):
        iv = clean_intervals()
        iv[5] = 6.0
        write_log(self.log, make_log(iv))
        rc = self.run_cli(["--log", str(self.log), "--out", str(self.d / "out")])
        self.assertEqual(rc, 1)

    def _csvs(self, bias):
        seqs = range(1, 61)
        v = self.d / "v.csv"
        a = self.d / "a.csv"
        write_csv(v, video_rows(seqs, believed_offset_ms=-98.0), bbhr_cols(bhr.VIDEO_COLS))
        write_csv(a, adc_rows(seqs, app_err_ms=bias), bbhr_cols(bhr.ADC_COLS))
        return v, a

    def test_end_to_end_pass(self):
        v, a = self._csvs(0.0)
        out = self.d / "out"
        kill = "2026-11-19T21:10:50+00:00"
        rc = self.run_cli(["--log", str(self.log), "--video-csv", f"before_cam0={v}",
                           "--adc-csv", str(a), "--fps", "30", "--kill-time", kill,
                           "--out", str(out)])
        self.assertEqual(rc, 0)
        for f in ("results/gap_check.csv", "results/offsets_before_cam0.csv", "results/summary.json",
                  "figures/intervals.png", "figures/offsets_before_cam0.png",
                  "figures/diff_hist_before_cam0.png", "README.md"):
            self.assertTrue((out / f).exists(), f)
        s = json.loads((out / "results" / "summary.json").read_text())
        self.assertEqual(s["offset_check"]["before_cam0"]["verdict"], "PASS")
        self.assertEqual(s["offset_check"]["before_cam0"]["n_matched"], 60)
        self.assertAlmostEqual(
            s["offset_check"]["before_cam0"]["gui_frame_time_offset_ms"]["median"], -98.0, places=3)
        with open(out / "results" / "offsets_before_cam0.csv") as f:
            self.assertIn("gui_frame_time_offset_ms", f.readline())

    def test_end_to_end_bias_fails(self):
        v, a = self._csvs(40.0)
        out = self.d / "out"
        rc = self.run_cli(["--log", str(self.log), "--video-csv", f"cam0={v}", "--adc-csv", str(a),
                           "--fps", "30", "--out", str(out)])
        self.assertEqual(rc, 1)
        s = json.loads((out / "results" / "summary.json").read_text())
        self.assertEqual(s["gap_check"]["verdict"], "PASS")
        self.assertEqual(s["offset_check"]["cam0"]["verdict"], "FAIL")
        self.assertEqual(s["overall"], "FAIL")

    def test_fps_from_metadata(self):
        v, a = self._csvs(0.0)
        meta = self.d / "m.csv"
        write_csv(meta, [{"system_time": i / 30.0} for i in range(100)], ["system_time"])
        out = self.d / "out"
        rc = self.run_cli(["--log", str(self.log), "--video-csv", f"cam0={v}", "--adc-csv", str(a),
                           "--video-metadata", f"cam0={meta}", "--out", str(out)])
        self.assertEqual(rc, 0)
        s = json.loads((out / "results" / "summary.json").read_text())
        self.assertAlmostEqual(s["offset_check"]["cam0"]["fps"], 30.0, places=3)

    def test_bad_input_exit_2(self):
        out = str(self.d / "out")
        self.assertEqual(self.run_cli(["--log", str(self.d / "nope*.jsonl"), "--out", out]), 2)
        v, a = self._csvs(0.0)
        # no fps
        self.assertEqual(self.run_cli(["--log", str(self.log), "--video-csv", f"c={v}",
                                       "--adc-csv", str(a), "--out", out]), 2)
        # missing column
        bad = self.d / "bad.csv"
        write_csv(bad, [{"seq": 1}], ["seq"])
        self.assertEqual(self.run_cli(["--log", str(self.log), "--video-csv", f"c={bad}",
                                       "--adc-csv", str(a), "--fps", "30", "--out", out]), 2)
        # video csv without adc csv
        self.assertEqual(self.run_cli(["--log", str(self.log), "--video-csv", f"c={v}",
                                       "--fps", "30", "--out", out]), 2)


def bbhr_cols(cols):
    return list(cols)


if __name__ == "__main__":
    unittest.main()

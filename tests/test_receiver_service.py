"""satellite/receiver_service.py with a fake Thalamus control (real Thalamus is not needed)."""
import json
import subprocess
import sys
import tempfile
import unittest
from collections import namedtuple
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "satellite"))
sys.path.insert(0, str(ROOT / "tests"))
import receiver_service as rs  # noqa: E402
from test_satellite_stream_check import _record  # noqa: E402
from test_clock_sync import synth_clock_log  # noqa: E402

Usage = namedtuple("Usage", "total used free")
T0 = datetime(2026, 11, 24, 10, 30, 12)



def _frames(n, start=0):
    return b"".join(_record("sat_cam1", int((start + i) * 1e9 / 15), int(5e9 + (start + i) * 1e9 / 15),
                            w=1280, h=1024, fmt=12) for i in range(n))


class FakeControl(rs.ThalamusControlBase):
    def __init__(self, camera_running=True):
        self.is_connected = False
        self.nodes = {"storage": {"name": "storage", "Running": False, "Output File": "C:/x/sat_test"},
                      "sat_cam1": {"name": "sat_cam1", "Running": camera_running}}
        self.calls = []
        self.on_set = None

    @property
    def connected(self):
        return self.is_connected

    def connect(self):
        self.is_connected = True

    def get_node(self, name):
        n = self.nodes.get(name)
        return dict(n) if n else None

    def set_node_property(self, name, key, value):
        self.calls.append((name, key, value))
        self.nodes[name][key] = value
        if self.on_set:
            self.on_set(name, key, value)


def ok_runner(cmd, **kw):
    Path(cmd[3]).write_bytes(b"mp4data")  # cmd = [python, h264_to_mp4.py, RAW, OUT, --node, NODE]
    assert cmd[1].endswith("h264_to_mp4.py") and cmd[-2:] == ["--node", "sat_cam1"], cmd
    return subprocess.CompletedProcess(cmd, 0, json.dumps({"frames_written": 3}), "")


def fail_runner(cmd, **kw):
    return subprocess.CompletedProcess(cmd, 1, json.dumps({"errors": ["no such node"]}), "")


def make_service(control, runner=ok_runner, free=10**12, sleep=lambda s: None, **kw):
    t = [0.0]

    def clock():
        t[0] += 0.25
        return t[0]
    return rs.ReceiverService(
        control, camera_serial="4103305000", runner=runner, sleep=sleep, clock=clock,
        disk_usage=lambda p: Usage(free * 2, free, free), log=lambda m: None,
        **{"verify_start_s": 0, **kw})


class StreamCheckVerdictTests(unittest.TestCase):
    """ReceiverService._stream_check: lost frames (satellite times) decide, late arrivals do not."""

    def check(self, frames):
        """frames: [(arrival_s, satellite_s or 0)] at 30 fps."""
        with tempfile.TemporaryDirectory() as d:
            raw = Path(d) / "rec.20260101.1"
            raw.write_bytes(b"".join(_record("sat_cam1", int(a * 1e9), int(s * 1e9)) for a, s in frames))
            return make_service(FakeControl())._stream_check(raw, Path(d) / "chk", "sat_cam1", 30.0)

    def test_late_arrival_only_is_ok(self):
        frames = [(5 + i / 30 + (0.3 if i >= 30 else 0), 9 + i / 30) for i in range(60)]
        res = self.check(frames)
        self.assertEqual((res["verdict"], res["dropped_frames"], res["lost_frames_source"], res["late_arrivals"]),
                         ("ok", 0, "satellite", 1))
        self.assertEqual(res["reasons"], [])

    def test_lost_frame_is_a_problem(self):
        frames = [(5 + i / 30, 9 + i / 30) for i in range(60) if i != 30]
        res = self.check(frames)
        self.assertEqual((res["verdict"], res["dropped_frames"], res["reasons"]), ("problems", 1, ["lost frames: 1"]))

    def test_fallback_wording(self):
        frames = [(5 + i / 30, 0) for i in range(60) if i != 30]
        res = self.check(frames)
        self.assertEqual((res["lost_frames_source"], res["late_arrivals"]), ("receiver", None))
        self.assertEqual(res["reasons"], ["estimated dropped frames: 1 (from arrival times)"])


class StartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "rec"
        self.addCleanup(self.tmp.cleanup)

    def test_naming_and_staging(self):
        c = FakeControl()
        res = make_service(c).start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        stem = "recording_20261124_103012_sat4103305000"
        staging = self.out / ".incomplete" / "sat4103305000"
        self.assertEqual(res["stem"], stem)
        self.assertTrue(staging.is_dir())
        self.assertEqual(c.calls[0], ("storage", "Output File", (staging / stem).as_posix()))
        self.assertEqual(c.calls[1], ("storage", "Running", True))
        self.assertTrue((self.out / (stem + "_receiver_result.json")).is_file())      # named like the recording
        self.assertEqual(res["result_file"], str(self.out / (stem + "_receiver_result.json")))
        self.assertFalse((self.out / "receiver_service_last.json").exists())
        self.assertTrue((staging / rs.STATE_FILE).is_file())

    def test_disk_guard_refuses_critical(self):
        c = FakeControl()
        res = make_service(c, free=5 * 1024**3).start(self.out, started_at=T0)
        self.assertFalse(res["ok"])
        self.assertIn("disk check refused", res["error"])
        self.assertEqual(c.calls, [])
        self.assertFalse((self.out / ".incomplete" / "sat4103305000" / rs.STATE_FILE).exists())
        self.assertEqual(json.loads((self.out / "recording_20261124_103012_sat4103305000_receiver_result.json").read_text())["ok"], False)

    def test_disk_warning_still_starts(self):
        # 7.2e9 B/h, 50 GB free -> ~7 h: warning, not danger
        res = make_service(FakeControl(), free=50 * 10**9).start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        self.assertTrue(any(w.startswith("disk:") for w in res["warnings"]))

    def test_camera_not_running_warns(self):
        res = make_service(FakeControl(camera_running=False)).start(self.out, started_at=T0)
        self.assertTrue(res["ok"])
        self.assertTrue(any("not Running" in w for w in res["warnings"]))

    def test_refuses_second_session_and_running_storage(self):
        c = FakeControl()
        svc = make_service(c)
        self.assertTrue(svc.start(self.out, started_at=T0)["ok"])
        res = svc.start(self.out, started_at=T0)  # storage is Running now
        self.assertFalse(res["ok"])
        c.nodes["storage"]["Running"] = False
        res = svc.start(self.out, started_at=T0)  # state file still there
        self.assertIn("already active", res["error"])

    def test_bad_serial_rejected(self):
        with self.assertRaises(ValueError):
            rs.ReceiverService(FakeControl(), camera_serial="41_03")

    def test_state_file_round_trip_across_processes(self):
        c = FakeControl()
        self.assertTrue(make_service(c).start(self.out, started_at=T0)["ok"])
        code = ("import sys, json; sys.path.insert(0, %r); import receiver_service as rs; "
                "from pathlib import Path; "
                "svc = rs.ReceiverService(None); sf, st = svc.locate_state(Path(%r)); "
                "print(json.dumps(st))" % (str(ROOT / "satellite"), str(self.out)))
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        st = json.loads(proc.stdout)
        self.assertEqual(st["stem"], "recording_20261124_103012_sat4103305000")
        self.assertEqual(st["started_at"], "2026-11-24T10:30:12")

    def test_locate_state_from_storage_output_file(self):
        c = FakeControl()
        make_service(c).start(self.out, started_at=T0)
        sf, st = make_service(c).locate_state(None)
        self.assertEqual(st["output_dir"], str(self.out))


class StopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "rec"
        self.addCleanup(self.tmp.cleanup)
        self.c = FakeControl()
        self.staging = self.out / ".incomplete" / "sat4103305000"
        self.stem = "recording_20261124_103012_sat4103305000"
        self.raw = self.staging / (self.stem + ".20261124.1")

    def begin(self, svc):
        self.assertTrue(svc.start(self.out, started_at=T0)["ok"])
        self.raw.write_bytes(_frames(30))
        (self.staging / (self.stem + ".20261124.1.json")).write_text("{}")

    def test_stop_with_growing_file_and_manifest(self):
        grow = {"n": 3}

        def sleep(_):
            if grow["n"] > 0:  # STORAGE2 still flushing after Running went false
                grow["n"] -= 1
                with open(self.raw, "ab") as f:
                    f.write(_frames(10, start=100 + grow["n"] * 10))

        svc = make_service(self.c, sleep=sleep)
        self.begin(svc)
        res = svc.stop(self.out, stable_s=1.0, poll_s=0.1, timeout_s=60)
        self.assertTrue(res["ok"], res)
        self.assertIn(("storage", "Running", False), self.c.calls)
        result_files = sorted(p.name for p in self.out.glob("*receiver*.json"))
        self.assertEqual(result_files, [self.stem + "_receiver_result.json"])    # stop replaced what start wrote
        self.assertEqual(json.loads((self.out / result_files[0]).read_text())["command"], "stop")
        m = json.loads((self.out / (self.stem + "_satellite_manifest.json")).read_text())
        self.assertEqual(m["frames"], 60)  # 30 + 3 * 10: waited for the growth to end
        self.assertEqual(m["stem"], self.stem)
        self.assertTrue(m["mp4"]["ok"])
        for key in ("mp4", "raw", "raw_json", "stream_check_txt", "stream_check_json"):
            self.assertIn(key, m["files"])
            self.assertTrue(Path(m["files"][key]["path"]).is_file())
        self.assertEqual(Path(m["files"]["raw"]["path"]).name, self.stem + ".thalamus")
        self.assertEqual(Path(m["files"]["mp4"]["path"]).name, self.stem + "-0000.mp4")
        self.assertEqual(Path(m["files"]["raw_json"]["path"]).name, self.stem + ".thalamus.json")
        self.assertEqual(m["started_at"], "2026-11-24T10:30:12")
        self.assertIn("thalamus", m["versions"] if m["versions"] else {"thalamus": None})
        self.assertIn(m["stream_check"]["verdict"], ("ok", "problems"))
        # staging holds nothing, state file gone, only final names in output_dir
        self.assertFalse((self.staging / rs.STATE_FILE).exists())
        self.assertFalse(any(self.staging.glob("*")) if self.staging.exists() else False)
        self.assertFalse(any(p.suffix in (".part", ".tmp") for p in self.out.iterdir()))

    def test_still_growing_times_out(self):
        def grow(_):
            with open(self.raw, "ab") as f:
                f.write(b"x")
        svc = make_service(self.c, sleep=grow)
        self.begin(svc)
        res = svc.stop(self.out, stable_s=5.0, poll_s=0.1, timeout_s=3)
        self.assertFalse(res["ok"])
        self.assertIn("still growing", res["error"])
        self.assertTrue(self.raw.exists())
        self.assertTrue((self.staging / rs.STATE_FILE).exists())  # can retry stop

    def test_mp4_failure_keeps_raw_and_records_error(self):
        svc = make_service(self.c, runner=fail_runner)
        self.begin(svc)
        res = svc.stop(self.out, stable_s=0.5, poll_s=0.1)
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["mp4_ok"])
        self.assertTrue((self.out / (self.stem + ".thalamus")).is_file())
        self.assertFalse((self.out / (self.stem + "-0000.mp4")).exists())
        m = json.loads((self.out / (self.stem + "_satellite_manifest.json")).read_text())
        self.assertFalse(m["mp4"]["ok"])
        self.assertIn("exit", m["mp4"]["error"])
        self.assertIn("no such node", m["mp4"]["error"])
        self.assertNotIn("mp4", m["files"])
        self.assertTrue(any("mp4 conversion failed" in w for w in m["warnings"]))

    def test_manifest_numbers_from_stream_check(self):
        svc = make_service(self.c)
        self.begin(svc)
        svc.stop(self.out, stable_s=0.5, poll_s=0.1)
        m = json.loads((self.out / (self.stem + "_satellite_manifest.json")).read_text())
        self.assertEqual(m["frames"], 30)
        self.assertAlmostEqual(m["fps"], 15.0, places=3)
        self.assertEqual(m["stream_check"]["verdict"], "ok")
        self.assertEqual(m["stream_check"]["dropped_frames"], 0)
        for sc_dict in (m["stream_check"], m["cameras"][0]["stream_check"]):
            self.assertEqual(sc_dict["lost_frames_source"], "satellite")
            self.assertEqual(sc_dict["late_arrivals"], 0)
        self.assertEqual(m["expected_fps"], 15.0)

    def test_no_recording_file_is_an_error(self):
        svc = make_service(self.c)
        self.assertTrue(svc.start(self.out, started_at=T0)["ok"])
        res = svc.stop(self.out, stable_s=0.5, poll_s=0.1)
        self.assertFalse(res["ok"])
        self.assertIn("no", res["error"])

    def test_stop_without_session(self):
        res = make_service(self.c).stop(self.out)
        self.assertFalse(res["ok"])
        self.assertIn("no active session", res["error"])

    def test_status(self):
        svc = make_service(self.c)
        self.begin(svc)
        res = svc.status(self.out)
        self.assertTrue(res["ok"] and res["connected"])
        self.assertTrue(res["storage"]["running"])
        self.assertEqual(res["session"]["stem"], self.stem)
        self.assertEqual(res["current_file"]["size_bytes"], self.raw.stat().st_size)
        self.assertIn("free_bytes", res)

    def test_cli_main_with_fake(self):
        rc = rs.main(["--serial", "4103305000", "--verify-start-s", "0", "start", "--output-dir", str(self.out)], control=self.c)
        self.assertEqual(rc, 0)
        self.assertEqual(len(list(self.out.glob("recording_*_sat4103305000_receiver_result.json"))), 1)



def _write_sync(path, n):
    import csv
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(rs.SYNC_COLS[:5])
        for i in range(n):
            w.writerow([i, 1000 + i, 2000 + i, 3000 + i, 4000 + i])


def _read_sync(path):
    import csv
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


class AlignSyncCsvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "x_satellite_sync.csv"

    def mux(self, written, skipped):
        return {"ok": True, "conversion": {"frames_written": written, "frames_skipped_leading": skipped}}

    def test_skipped_rows_dropped_and_mp4_frame_filled(self):
        _write_sync(self.path, 10)
        out = rs.align_sync_csv(self.path, self.mux(7, 3))
        self.assertEqual(out, {"rows_dropped": 3, "mp4_frame_filled": True, "warning": None})
        rows = _read_sync(self.path)
        self.assertEqual(len(rows), 7)
        self.assertEqual([r["mp4_frame"] for r in rows], [str(i) for i in range(7)])
        self.assertEqual(rows[0]["frame_index"], "3")
        self.assertEqual(rows[0]["arrival_laptop_steady_ns"], "4003")
        self.assertFalse(self.path.with_name(self.path.name + ".tmp").exists())

    def test_nothing_skipped(self):
        _write_sync(self.path, 5)
        out = rs.align_sync_csv(self.path, self.mux(5, 0))
        self.assertEqual((out["rows_dropped"], out["mp4_frame_filled"]), (0, True))
        rows = _read_sync(self.path)
        self.assertEqual([r["frame_index"] for r in rows], ["0", "1", "2", "3", "4"])
        self.assertEqual([r["mp4_frame"] for r in rows], ["0", "1", "2", "3", "4"])

    def test_count_mismatch_leaves_rows_and_warns(self):
        _write_sync(self.path, 10)
        out = rs.align_sync_csv(self.path, self.mux(8, 3))
        self.assertEqual((out["rows_dropped"], out["mp4_frame_filled"]), (0, False))
        self.assertIn("10 rows", out["warning"])
        self.assertIn("8 frames", out["warning"])
        rows = _read_sync(self.path)
        self.assertEqual(len(rows), 10)
        self.assertEqual({r["mp4_frame"] for r in rows}, {""})

    def test_mux_failed(self):
        _write_sync(self.path, 6)
        for info in ({"ok": False, "error": "boom"}, None):
            out = rs.align_sync_csv(self.path, info)
            self.assertEqual((out["rows_dropped"], out["mp4_frame_filled"], out["warning"]), (0, False, None))
            rows = _read_sync(self.path)
            self.assertEqual(len(rows), 6)
            self.assertEqual({r["mp4_frame"] for r in rows}, {""})


class SyncStopTests(unittest.TestCase):
    """stop with a clock log: the fetch is replaced by a function returning synthetic rows."""
    N = 30

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "rec"
        self.addCleanup(self.tmp.cleanup)
        self.c = FakeControl()
        self.staging = self.out / ".incomplete" / "sat4103305000"
        self.stem = "recording_20261124_103012_sat4103305000"
        self.raw = self.staging / (self.stem + ".20261124.1")
        self.analog, self.ping, self.base, self.off = synth_clock_log(trailer=False)

    def frames(self):
        """Satellite steady c, laptop arrival = true laptop steady + 3 ms + a little delay."""
        out = []
        for i in range(self.N):
            c = self.base + 100_000_000_000 + i * 66_666_667
            out.append(_record("sat_cam1", int(c + self.off(c) + 3_000_000 + (i % 5) * 400_000), int(c),
                               w=1280, h=1024, fmt=12))
        return b"".join(out)

    def run_stop(self, **kw):
        svc = make_service(self.c, **kw)
        self.assertTrue(svc.start(self.out, started_at=T0)["ok"])
        self.raw.write_bytes(self.frames())
        (self.staging / (self.stem + ".20261124.1.json")).write_text("{}")
        res = svc.stop(self.out, stable_s=0.5, poll_s=0.1)
        self.assertTrue(res["ok"], res)
        m = json.loads((self.out / (self.stem + "_satellite_manifest.json")).read_text())
        return res, m

    def read_sync(self):
        import csv
        with open(self.out / (self.stem + "_satellite_sync.csv"), newline="") as f:
            return list(csv.DictReader(f))

    def test_synced_csv_and_manifest(self):
        calls = []

        def fetch(url, label, timeout):
            calls.append((url, label))
            return "laptop", self.analog, self.ping
        def runner(cmd, **kw):  # the mp4 skipped the first 2 records and holds the other N - 2
            Path(cmd[3]).write_bytes(b"mp4data")
            return subprocess.CompletedProcess(
                cmd, 0, json.dumps({"frames_written": self.N - 2, "frames_skipped_leading": 2}), "")
        res, m = self.run_stop(clock_log_url="http://x:50061/", fetch_clock=fetch, runner=runner)
        self.assertEqual(calls, [("http://x:50061/", None)])
        rows = self.read_sync()
        self.assertEqual(len(rows), self.N - 2)
        self.assertEqual(list(rows[0]), rs.SYNC_COLS)
        self.assertEqual(rows[0]["frame_index"], "2")
        self.assertEqual(rows[0]["mp4_frame"], "0")
        self.assertEqual(rows[-1]["mp4_frame"], str(self.N - 3))
        self.assertEqual(m["cameras"][0]["sync_csv_rows_dropped"], 2)
        sy = m["sync"]
        self.assertTrue(sy["synced"], sy)
        self.assertEqual(sy["method"], "analog+half-rtt")
        self.assertEqual(sy["csv"], self.stem + "_satellite_sync.csv")
        self.assertAlmostEqual(sy["drift_ppm"], 12.0, delta=1.0)
        self.assertEqual(sy["clock_label"], "laptop")
        for k in ("offset_at_start_ns", "uncertainty_ms", "samples", "span_s", "clock_instance_ids",
                  "transfer_delay_min_ms"):
            self.assertIn(k, sy)
        self.assertAlmostEqual(sy["offset_at_start_ns"], self.off(self.base + 100e9), delta=1e6)
        # arrival minus mapped time is about the 3 ms built into the frames
        self.assertAlmostEqual(sy["transfer_delay_min_ms"], 3.0, delta=1.0)
        self.assertEqual(sy["warnings"], [])
        r = rows[0]
        c0 = self.base + 100_000_000_000 + 2 * 66_666_667  # the first 2 records are not in the mp4
        self.assertEqual(int(r["satellite_steady_ns"]), c0)
        self.assertAlmostEqual(int(r["laptop_steady_ns"]) - c0, self.off(c0), delta=1e6)
        self.assertEqual(int(r["laptop_wall_ns"]) - int(r["laptop_steady_ns"]), int(1.8e18))
        self.assertIn("sync_csv", m["files"])

    def test_no_clock_url_falls_back(self):
        res, m = self.run_stop()
        sy = m["sync"]
        self.assertFalse(sy["synced"])
        self.assertEqual(sy["method"], "arrival-min (no clock service)")
        self.assertIn("no --clock-log-url", sy["reason"])
        rows = self.read_sync()
        self.assertEqual(len(rows), self.N)
        self.assertEqual(rows[0]["laptop_wall_ns"], "")
        # fallback line contains the smallest transfer delay, so arrival - mapped is about 0
        self.assertLess(abs(sy["transfer_delay_min_ms"]), 1.0)
        self.assertTrue(any("not synced" in w for w in res["warnings"]))

    def test_fetch_failure_does_not_break_stop(self):
        def fetch(url, label, timeout):
            raise OSError("connection refused")
        res, m = self.run_stop(clock_log_url="http://x:50061/", fetch_clock=fetch)
        self.assertTrue(m["mp4"]["ok"])
        self.assertTrue((self.out / (self.stem + ".thalamus")).is_file())
        self.assertFalse(m["sync"]["synced"])
        self.assertIn("connection refused", m["sync"]["reason"])
        self.assertEqual(len(self.read_sync()), self.N)

    def test_clock_log_too_short_falls_back(self):
        res, m = self.run_stop(clock_log_url="u", fetch_clock=lambda *a: ("l", self.analog[:1], []))
        self.assertFalse(m["sync"]["synced"])
        self.assertIn("not enough clock samples", m["sync"]["reason"])

    def test_wrong_clock_warns(self):
        # clock log 500 ms ahead of the true offset: frames seem to arrive before they were sent
        def shifted(d):
            return [dict(r, server_steady_ns=int(r["server_steady_ns"]) + d) for r in self.analog]
        res, m = self.run_stop(clock_log_url="u", fetch_clock=lambda *a: ("l", shifted(500_000_000), self.ping))
        self.assertTrue(m["sync"]["synced"])
        self.assertLess(m["sync"]["transfer_delay_min_ms"], -400)
        self.assertTrue(any("negative beyond" in w for w in m["sync"]["warnings"]), m["sync"])

    def test_negative_delay_check_skipped_when_not_synced(self):
        # fallback line is fitted to the fastest arrivals, so a negative minimum delay is no evidence
        orig = rs.fallback_fit

        def shifted_fit(frames):
            fit = orig(frames)
            fit["offset_at_x0_ns"] += 2_000_000  # mapped time 2 ms late -> delays about -2 ms
            return fit
        rs.fallback_fit = shifted_fit
        try:
            res, m = self.run_stop(clock_log_url="u", fetch_clock=lambda *a: ("l", self.analog[:1], []))
        finally:
            rs.fallback_fit = orig
        self.assertFalse(m["sync"]["synced"])
        self.assertLess(m["sync"]["transfer_delay_min_ms"], -1.5)
        self.assertFalse(any("negative beyond" in w for w in res["warnings"] + m["sync"]["warnings"]), m["sync"])

    def test_large_transfer_delay_warns(self):
        def shifted(d):
            return [dict(r, server_steady_ns=int(r["server_steady_ns"]) + d) for r in self.analog]
        res, m = self.run_stop(clock_log_url="u", fetch_clock=lambda *a: ("l", shifted(-500_000_000), self.ping))
        self.assertGreater(m["sync"]["transfer_delay_min_ms"], 400)
        self.assertTrue(any("over 200 ms" in w for w in m["sync"]["warnings"]), m["sync"])

    def test_cli_args(self):
        a = rs.build_parser().parse_args(["--clock-log-url", "http://h:50061/", "--clock-label", "laptop", "stop"])
        self.assertEqual((a.clock_log_url, a.clock_label), ("http://h:50061/", "laptop"))

    def test_fetch_clock_log_against_local_http_server(self):
        import threading
        from http.server import ThreadingHTTPServer
        import clock_logger as cl
        d = Path(self.tmp.name) / "log"
        d.mkdir()
        (d / "laptop_analog.csv").write_text(",".join(cl.ANALOG_COLS) + "\n1,2,3,4\n")
        (d / "laptop_ping.csv").write_text(",".join(cl.PING_COLS) + "\n1,2,,,5,,,\n")
        (d / "secret.txt").write_text("no")
        srv = ThreadingHTTPServer(("127.0.0.1", 0), cl.make_handler(d))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        url = "http://127.0.0.1:%d/" % srv.server_address[1]
        label, a, p = rs.fetch_clock_log(url, None, 5)
        self.assertEqual(label, "laptop")
        self.assertEqual(a[0]["server_steady_ns"], "4")
        self.assertEqual(p[0]["t2"], "")
        with self.assertRaises(Exception):
            rs._http_get(url + "secret.txt", 5)


class TwoCameraTests(unittest.TestCase):
    """ONE recording with two cameras: the raw file holds image records of sat_cam1 and sat_cam2."""
    N = 30
    SERIALS = ("4103305000", "4103305001")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "rec"
        self.addCleanup(self.tmp.cleanup)
        self.c = FakeControl()
        self.c.nodes["sat_cam2"] = {"name": "sat_cam2", "Running": True}
        self.staging = self.out / ".incomplete" / "satellite"
        self.stem = "recording_20261124_103012_satellite"
        self.raw = self.staging / (self.stem + ".20261124.1")
        self.analog, self.ping, self.base, self.off = synth_clock_log(trailer=False)
        self.nodes_seen = []

    def runner(self, cmd, **kw):
        self.nodes_seen.append(cmd[-1])
        Path(cmd[3]).write_bytes(b"mp4:" + cmd[-1].encode())
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"frames_written": 3}), "")

    def svc(self, runner=None, **kw):
        t = [0.0]

        def clock():
            t[0] += 0.25
            return t[0]
        return rs.ReceiverService(
            self.c, cameras=list(self.SERIALS), runner=runner or self.runner, sleep=lambda s: None, clock=clock,
            disk_usage=lambda p: Usage(10**12 * 2, 10**12, 10**12), log=lambda m: None,
            **{"verify_start_s": 0, **kw})

    def frames(self, n2=None):
        out = []
        for node, shift in (("sat_cam1", 0), ("sat_cam2", 10_000_000)):
            for i in range(self.N if node == "sat_cam1" or n2 is None else n2):
                c = self.base + 100_000_000_000 + shift + i * 66_666_667
                out.append((c, _record(node, int(c + self.off(c) + 3_000_000), int(c), w=1280, h=1024, fmt=12)))
        return b"".join(r for _c, r in sorted(out))  # interleaved like a real recording

    def run_stop(self, n2=None, **kw):
        svc = self.svc(**kw)
        res = svc.start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        self.raw.write_bytes(self.frames(n2))
        (self.staging / (self.stem + ".20261124.1.json")).write_text("{}")
        res = svc.stop(self.out, stable_s=0.5, poll_s=0.1)
        self.assertTrue(res["ok"], res)
        return res, json.loads((self.out / (self.stem + "_satellite_manifest.json")).read_text())

    def test_start_names_and_warnings_per_camera(self):
        self.c.nodes["sat_cam2"]["Running"] = False
        res = self.svc().start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["stem"], self.stem)
        self.assertTrue(self.staging.is_dir())
        self.assertEqual([w for w in res["warnings"] if "not Running" in w],
                         ["'sat_cam2' is not Running; storage will record nothing until it is"])
        self.c.nodes["sat_cam2"]["Running"] = True
        self.c.nodes["storage"]["Running"] = False
        (self.staging / rs.STATE_FILE).unlink()
        del self.c.nodes["sat_cam2"]
        res = self.svc().start(self.out, started_at=T0)
        self.assertIn("no node 'sat_cam2' found; storage will record nothing", res["warnings"])

    def test_file_names_and_manifest_cameras_array(self):
        res, m = self.run_stop()
        want = {"mp4_sat%s" % s: "%s_sat%s-0000.mp4" % (self.stem, s) for s in self.SERIALS}
        want.update({"stream_check_txt_sat%s" % s: "%s_sat%s_stream_check.txt" % (self.stem, s) for s in self.SERIALS})
        want.update({"stream_check_json_sat%s" % s: "%s_sat%s_stream_check.json" % (self.stem, s) for s in self.SERIALS})
        want.update({"sync_csv_sat%s" % s: "%s_sat%s_satellite_sync.csv" % (self.stem, s) for s in self.SERIALS})
        want.update({"raw": self.stem + ".thalamus", "raw_json": self.stem + ".thalamus.json"})
        self.assertEqual({k: Path(v["path"]).name for k, v in m["files"].items()}, want)
        on_disk = sorted(p.name for p in self.out.iterdir() if not p.name.startswith(".incomplete")
                         and not p.name.endswith("_receiver_result.json"))
        self.assertEqual(on_disk, sorted(list(want.values()) + [self.stem + "_satellite_manifest.json"]))
        self.assertEqual(self.nodes_seen, ["sat_cam1", "sat_cam2"])
        self.assertEqual([(c["serial"], c["node"], c["frames"], c["verdict"]) for c in m["cameras"]],
                         [(self.SERIALS[0], "sat_cam1", 30, "ok"), (self.SERIALS[1], "sat_cam2", 30, "ok")])
        for c, s in zip(m["cameras"], self.SERIALS):
            self.assertAlmostEqual(c["fps"], 15.0, places=3)
            self.assertTrue(c["mp4"]["ok"])
            self.assertEqual(Path(c["mp4"]["path"]).name, "%s_sat%s-0000.mp4" % (self.stem, s))
            self.assertEqual(Path(c["sync_csv"]).name, "%s_sat%s_satellite_sync.csv" % (self.stem, s))
            self.assertEqual((Path(c["mp4"]["path"]).read_bytes()), b"mp4:" + c["node"].encode())
        self.assertTrue(m["ok"])
        self.assertEqual((m["frames"], m["stream_node"], m["camera_tag"]), (30, "sat_cam1", "satellite"))
        self.assertEqual([c["serial"] for c in res["cameras"]], list(self.SERIALS))
        self.assertEqual((res["frames"], res["cameras_ok"]), (30, True))
        self.assertFalse((self.staging.exists() and any(self.staging.glob("*"))))

    def test_one_fit_and_a_sync_csv_per_camera(self):
        import csv
        calls = []

        def fetch(url, label, timeout):
            calls.append(url)
            return "laptop", self.analog, self.ping
        res, m = self.run_stop(n2=20, clock_log_url="http://x:50061/", fetch_clock=fetch)
        self.assertEqual(len(calls), 1)                      # one clock fit for both cameras
        self.assertTrue(m["sync"]["synced"], m["sync"])
        rows = {}
        for c in m["cameras"]:
            with open(c["sync_csv"], newline="") as f:
                rows[c["serial"]] = list(csv.DictReader(f))
        self.assertEqual([len(rows[s]) for s in self.SERIALS], [30, 20])
        for s, shift in zip(self.SERIALS, (0, 10_000_000)):
            c0 = self.base + 100_000_000_000 + shift
            r = rows[s][0]
            self.assertEqual(int(r["satellite_steady_ns"]), c0)
            self.assertAlmostEqual(int(r["laptop_steady_ns"]) - c0, self.off(c0), delta=1e6)
        self.assertAlmostEqual(m["sync"]["transfer_delay_min_ms"], 3.0, delta=1.0)
        self.assertEqual(m["sync"]["csv"], Path(m["cameras"][0]["sync_csv"]).name)
        self.assertEqual([c["frames"] for c in m["cameras"]], [30, 20])

    def test_one_camera_failing_marks_only_that_camera(self):
        def runner(cmd, **kw):
            if cmd[-1] == "sat_cam2":
                return fail_runner(cmd)
            return self.runner(cmd)
        res, m = self.run_stop(n2=20, runner=runner)
        self.assertFalse(m["ok"])
        self.assertTrue(m["cameras"][0]["mp4"]["ok"])
        self.assertFalse(m["cameras"][1]["mp4"]["ok"])
        self.assertIsNone(m["cameras"][1]["mp4"]["path"])
        self.assertFalse(res["cameras_ok"])
        self.assertTrue(any("mp4 conversion failed (sat%s)" % self.SERIALS[1] in w for w in m["warnings"]))
        self.assertTrue((self.out / (self.stem + ".thalamus")).is_file())
        self.assertNotIn("mp4_sat%s" % self.SERIALS[1], m["files"])

    def test_missing_camera_frames_is_reported_per_camera(self):
        res, m = self.run_stop(n2=0)
        self.assertEqual(m["cameras"][1]["frames"], 0)
        self.assertEqual(m["cameras"][1]["verdict"], "problems")
        self.assertFalse(m["ok"])
        self.assertEqual(m["cameras"][0]["verdict"], "ok")

    def test_constructor_rules_and_cli(self):
        with self.assertRaises(ValueError):
            rs.ReceiverService(FakeControl(), cameras=["1", "1"])
        with self.assertRaises(ValueError):
            rs.ReceiverService(FakeControl(), cameras=["1", "4_1"])
        a = rs.build_parser().parse_args(["--camera", "1", "--camera", "2", "stop"])
        self.assertEqual(a.camera, ["1", "2"])
        self.assertIsNone(rs.build_parser().parse_args(["stop"]).camera)
        rc = rs.main(["--camera", "1", "--camera", "2", "--verify-start-s", "0", "start", "--output-dir",
                      str(self.out)], control=self.c)
        self.assertEqual(rc, 0)
        self.assertTrue((self.out / ".incomplete" / "satellite" / rs.STATE_FILE).is_file())

    def test_single_camera_via_cameras_list_keeps_old_names(self):
        svc = rs.ReceiverService(FakeControl(), cameras=["4103305000"])
        self.assertEqual((svc.camera_tag, svc.camera_node, svc.stream_node), ("sat4103305000", "sat_cam1", "sat_cam1"))
        svc = rs.ReceiverService(FakeControl())
        self.assertEqual((svc.camera_tag, svc.camera_node), ("sat", "sat_cam1"))


class HelperTests(unittest.TestCase):
    def test_replace_with_retry(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d) / "a", Path(d) / "b"
            a.write_text("x")
            calls = []
            import os
            real = os.replace

            def flaky(s, t):
                calls.append(1)
                if len(calls) < 3:
                    raise PermissionError("busy")
                real(s, t)
            rs.os.replace = flaky
            try:
                rs.replace_with_retry(a, b, sleep=lambda s: None)
            finally:
                rs.os.replace = real
            self.assertTrue(b.exists() and len(calls) == 3)



class StartVerifyTests(unittest.TestCase):
    """start() confirms STORAGE2 actually opened its file (Thalamus 1.0.66 once did not)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "rec"
        self.addCleanup(self.tmp.cleanup)
        self.t = [0.0]

    def _svc(self, control):
        return make_service(control, verify_start_s=2.0)

    def _writes_on_running(self, control, after_n_starts):
        orig = control.set_node_property
        starts = {"n": 0}

        def set_prop(name, key, value):
            orig(name, key, value)
            if name == "storage" and key == "Running" and value is True:
                starts["n"] += 1
                if starts["n"] >= after_n_starts:
                    stem = Path(control.nodes["storage"]["Output File"])
                    Path(str(stem) + ".20261124.1").write_bytes(b"")
        control.set_node_property = set_prop

    def test_file_appears(self):
        c = FakeControl()
        self._writes_on_running(c, 1)
        res = self._svc(c).start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        self.assertFalse(any("restart" in w for w in res["warnings"]))

    def test_file_appears_after_one_restart(self):
        c = FakeControl()
        self._writes_on_running(c, 2)
        res = self._svc(c).start(self.out, started_at=T0)
        self.assertTrue(res["ok"], res)
        self.assertTrue(any("restart" in w for w in res["warnings"]))

    def test_no_file_is_an_error_and_storage_off(self):
        c = FakeControl()
        res = self._svc(c).start(self.out, started_at=T0)
        self.assertFalse(res["ok"])
        self.assertIn("NOT started", res["error"])
        self.assertFalse(c.nodes["storage"]["Running"])


if __name__ == "__main__":
    unittest.main()

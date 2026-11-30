"""satellite/window_logic.py: settings, status colour, label choice, clock tail fit, result lines."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import window_logic as wl  # noqa: E402
from test_clock_sync import synth_clock_log  # noqa: E402

OK_CLOCK = {"ok": True, "reachable": True, "label": "router", "uncertainty_ms": 1.3, "age_s": 1.0}


def status(**kw):
    base = {"busy": None, "receiver_connected": True, "recording": False, "clock": OK_CLOCK}
    base.update(kw)
    return wl.decide_status(base)


class ColourTests(unittest.TestCase):
    def test_green_idle_and_recording(self):
        lvl, txt = status()
        self.assertEqual(lvl, "green")
        self.assertIn("Synced ±1.3 ms (router)", txt)
        self.assertIn("receiver connected", txt)
        self.assertIn("idle", txt)
        lvl, txt = status(recording=True, elapsed_s=155, rate_bps=1.7e6, stalled_s=0.5)
        self.assertEqual(lvl, "green")
        self.assertIn("recording 00:02:35 · 1.7 MB/s", txt)

    def test_red_cases(self):
        self.assertEqual(status(receiver_connected=False)[0], "red")
        self.assertIn("receiver not reachable", status(receiver_connected=False)[1])
        lvl, txt = status(clock={"ok": False, "reachable": False, "error": "x"})
        self.assertEqual((lvl, "clock log unreachable" in txt), ("red", True))
        lvl, txt = status(clock={"ok": False, "reachable": True, "error": "not enough"})
        self.assertEqual((lvl, "NOT synced" in txt), ("red", True))

    def test_orange_cases(self):
        self.assertEqual(status(clock=None)[0], "orange")
        self.assertEqual(status(clock={**OK_CLOCK, "age_s": 10.5})[0], "orange")
        self.assertEqual(status(clock={**OK_CLOCK, "age_s": 9.9})[0], "green")
        lvl, txt = status(recording=True, elapsed_s=5, rate_bps=0, stalled_s=3.5)
        self.assertEqual(lvl, "orange")
        self.assertIn("file not growing", txt)
        self.assertEqual(status(recording=True, stalled_s=3.0)[0], "green")

    def test_busy_text_and_red_wins(self):
        lvl, txt = status(busy="starting")
        self.assertEqual((lvl, "starting…" in txt), ("orange", True))
        lvl, txt = status(busy="stopping", recording=True)
        self.assertEqual((lvl, "stopping… (converting video)" in txt), ("orange", True))
        self.assertEqual(status(busy="stopping", receiver_connected=False)[0], "red")

    def test_rate_and_elapsed_format(self):
        self.assertEqual(wl.fmt_rate(None), "– MB/s")
        self.assertEqual(wl.fmt_rate(250_000), "250 kB/s")
        self.assertEqual(wl.fmt_elapsed(3725), "01:02:05")


class GrowthTests(unittest.TestCase):
    def test_rate_and_stall(self):
        g = wl.GrowthTracker()
        for t in range(0, 6):
            g.update(t * 2_000_000, float(t))
        self.assertAlmostEqual(g.rate_bps, 2e6)
        self.assertLess(g.stalled_s(5.0), 0.1)
        for t in (6, 7, 8, 9, 10):
            g.update(10_000_000, float(t))
        self.assertEqual(g.stalled_s(10.0), 5.0)
        self.assertEqual(g.rate_bps, 0.0)

    def test_missing_file_counts_as_stalled_from_first_poll(self):
        g = wl.GrowthTracker()
        g.update(None, 100.0)
        g.update(None, 104.0)
        self.assertEqual(g.stalled_s(104.0), 4.0)
        self.assertIsNone(g.rate_bps)


class SettingsTests(unittest.TestCase):
    def test_created_with_defaults_then_merged(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "configs" / "window.local.json"
            s, warn = wl.load_settings(p)
            self.assertIsNone(warn)
            self.assertEqual(s, wl.DEFAULTS)
            self.assertEqual(json.loads(p.read_text()), wl.DEFAULTS)
            p.write_text(json.dumps({"serial": "123", "extra": 1}))
            s, warn = wl.load_settings(p)
            self.assertEqual(s["serial"], "123")
            self.assertEqual(s["extra"], 1)
            self.assertEqual(s["clock_log_port"], 50061)  # missing key -> default

    def test_broken_file_gives_defaults_and_warning_and_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "w.json"
            p.write_text("{nope")
            s, warn = wl.load_settings(p)
            self.assertEqual(s, wl.DEFAULTS)
            self.assertIn("unusable", warn)
            self.assertEqual(p.read_text(), "{nope")

    def test_default_values_and_helpers(self):
        d = wl.DEFAULTS
        self.assertEqual((d["satellite_address"], d["serial"], d["expected_fps"], d["clock_log_port"]),
                         ("192.168.50.10", "4103305000", 15, 50061))
        self.assertEqual(d["receiver_address"], "localhost:50070")
        self.assertEqual(wl.clock_log_url(d), "http://192.168.50.10:50061/")
        self.assertEqual(wl.certs_dir(d), wl.DEFAULT_CERTS)
        self.assertEqual(wl.certs_dir({**d, "certs_dir": "/x"}), Path("/x"))


class LabelTests(unittest.TestCase):
    def test_choice(self):
        self.assertEqual(wl.choose_label(["a_b"]), "a_b")
        self.assertEqual(wl.choose_label(["cable", "router"]), "router")
        self.assertEqual(wl.choose_label(["wifi", "cable"]), "cable")      # no router: first (sorted)
        self.assertEqual(wl.choose_label(["cable", "router"], "cable"), "cable")
        with self.assertRaises(ValueError):
            wl.choose_label([])

    def test_listing(self):
        self.assertEqual(wl.labels_from_listing("router_analog.csv\nrouter_ping.csv\nevents.log\ncable_analog.csv\n"),
                         ["cable", "router"])


def to_csv_lines(rows, cols):
    return [",".join(cols) + "\n"] + [",".join(str(r[c]) for c in cols) + "\n" for r in rows]


def fake_server(analog, ping, labels=("router",)):
    files = {"": "".join("%s_%s.csv\n" % (l, k) for l in labels for k in ("analog", "ping")) + "events.log\n"}
    for l in labels:
        files[l + "_analog.csv"] = "".join(to_csv_lines(analog, wl.clock_logger.ANALOG_COLS))
        files[l + "_ping.csv"] = "".join(to_csv_lines(ping, wl.clock_logger.PING_COLS))
    asked = []

    def get_lines(url):
        asked.append(url)
        name = url.split("/", 3)[-1].split("?")[0]
        if name not in files:
            raise OSError("404 " + name)
        return files[name].splitlines(keepends=True)
    return get_lines, asked


class ClockMonitorTests(unittest.TestCase):
    def test_fit_on_synthetic_tail(self):
        analog, ping, base, off = synth_clock_log(True, n_s=300)
        get_lines, asked = fake_server(analog, ping, labels=("cable", "router"))
        newest = max(int(analog[-1]["client_mono_ns"]), int(ping[-1]["t4"]))  # newest sample of either file
        now_ns = newest + int(off(newest)) + 4_000_000_000     # laptop steady "now" = 4 s after newest sample
        m = wl.ClockMonitor("http://x:1/", "", get_lines=get_lines, now_ns=lambda: now_ns)
        r = m.poll()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["label"], "router")
        self.assertEqual(r["method"], "pings")
        self.assertLess(r["uncertainty_ms"], 2.0)
        self.assertAlmostEqual(r["age_s"], 4.0, delta=0.05)
        self.assertTrue(any("router_analog.csv" in u for u in asked))
        self.assertLessEqual(r["n_rows"], 5 * 125)               # only ~120 s of pings were used

    def test_requests_tail_urls(self):
        analog, ping, *_ = synth_clock_log(True, n_s=300)
        get_lines, asked = fake_server(analog, ping)
        orig = get_lines
        urls = []

        def strip(url):  # the fake server knows plain names; record the full URL first
            urls.append(url)
            return orig(url.split("?")[0])
        wl.ClockMonitor("http://x:1/", "router", get_lines=strip).poll()
        self.assertIn("http://x:1/router_analog.csv?tail=%d" % wl.ANALOG_TAIL_LINES, urls)
        self.assertIn("http://x:1/router_ping.csv?tail=%d" % wl.PING_TAIL_LINES, urls)

    def test_tail_keeps_only_last_lines(self):
        analog, ping, *_ = synth_clock_log(True, n_s=40)
        get_lines, _ = fake_server(analog, ping)
        rows = wl.fetch_tail(get_lines, "http://x/router_analog.csv", 10)
        self.assertEqual(len(rows), 10)
        self.assertEqual(int(rows[-1]["seq"]), 39)

    def test_unreachable_and_too_little_data(self):
        def boom(url):
            raise OSError("timed out")
        r = wl.ClockMonitor("http://x/", "router", get_lines=boom).poll()
        self.assertFalse(r["ok"])
        self.assertFalse(r["reachable"])
        self.assertIn("unreachable", r["error"])
        analog, ping, *_ = synth_clock_log(True, n_s=5)
        get_lines, _ = fake_server(analog[:1], [])
        r = wl.ClockMonitor("http://x/", "", get_lines=get_lines).poll()
        self.assertFalse(r["ok"])
        self.assertTrue(r["reachable"])
        self.assertEqual(wl.decide_status({"receiver_connected": True, "clock": r})[0], "red")

    def test_analog_only_server_exe_log(self):
        analog, ping, base, off = synth_clock_log(False, n_s=200)
        get_lines, _ = fake_server(analog, ping)
        r = wl.ClockMonitor("http://x/", "router", get_lines=get_lines).poll()
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["method"], "analog+half-rtt")


class ResultLineTests(unittest.TestCase):
    def manifest(self, sync):
        return lambda path: {"sync": sync}

    def test_synced(self):
        res = {"ok": True, "frames": 4510, "mp4_ok": True, "verdict": "ok", "output_dir": "D:/rec", "manifest": "m.json"}
        lvl, txt = wl.stop_result_line(res, self.manifest({"synced": True, "uncertainty_ms": 0.84}))
        self.assertEqual(lvl, "green")
        self.assertEqual(txt, "Saved: 4510 frames · synced ±0.8 ms · D:/rec")

    def test_not_synced_reason(self):
        res = {"ok": True, "frames": 10, "mp4_ok": True, "verdict": "ok", "output_dir": "D:/rec", "manifest": "m.json"}
        lvl, txt = wl.stop_result_line(res, self.manifest({"synced": False, "reason": "clock log unusable: x"}))
        self.assertEqual(lvl, "orange")
        self.assertIn("NOT synced: clock log unusable: x", txt)

    def test_manifest_unreadable_and_mp4_failed(self):
        def bad(path):
            raise OSError("gone")
        res = {"ok": True, "frames": 10, "mp4_ok": False, "mp4_error": "av missing", "output_dir": "D:/r", "manifest": "m"}
        lvl, txt = wl.stop_result_line(res, bad)
        self.assertEqual(lvl, "orange")
        self.assertIn("NOT synced: manifest unreadable", txt)
        self.assertIn("mp4 failed: av missing", txt)

    def test_failures(self):
        lvl, txt = wl.stop_result_line({"ok": False, "error": "no active session"})
        self.assertEqual((lvl, txt), ("red", "Stop failed: no active session"))
        self.assertEqual(wl.start_result_line({"ok": False, "error": "disk"})[0], "red")
        self.assertEqual(wl.start_result_line({"ok": True, "stem": "s", "warnings": []}), ("green", "Started: s"))
        self.assertEqual(wl.start_result_line({"ok": True, "warnings": ["w"]})[0], "orange")


class MultiCameraStatusAndResultTests(unittest.TestCase):
    base = {"receiver_connected": True, "clock": {"ok": True, "uncertainty_ms": 1.0, "age_s": 1}}

    def status(self, a1, a2, running=True):
        import preview_logic as pl
        st = pl.streams_status(running, [{"index": 1, "serial": "4103305000", "fps": 15.0, "age_s": a1},
                                         {"index": 2, "serial": "4103513944", "fps": 14.6, "age_s": a2}])
        return wl.decide_status(dict(self.base, stream=st))

    def test_green_when_both_arrive(self):
        lvl, txt = self.status(0.1, 0.2)
        self.assertEqual(lvl, "green")
        self.assertIn("frames 15/15/s", txt)

    def test_names_the_stalled_camera(self):
        lvl, txt = self.status(0.1, 5.0)
        self.assertEqual(lvl, "orange")
        self.assertIn("camera 2 (sat4103513944): no frames for 5 s", txt)
        self.assertNotIn("camera 1 (", txt)
        self.assertIn("camera 1 (sat4103305000): no frames", self.status(None, 0.1)[1])

    def test_preview_off_uses_file_growth(self):
        lvl, txt = wl.decide_status(dict(self.base, recording=True, elapsed_s=5, stalled_s=1.0, rate_bps=2e6))
        self.assertEqual(lvl, "green")
        lvl, txt = wl.decide_status(dict(self.base, recording=True, elapsed_s=5, stalled_s=4.0, rate_bps=0))
        self.assertEqual(lvl, "orange")
        self.assertIn("file not growing", txt)

    def test_result_line_two_cameras(self):
        cams = [{"serial": "1", "frames": 952, "fps": 15.0, "verdict": "ok", "mp4_ok": True},
                {"serial": "2", "frames": 950, "fps": 15.0, "verdict": "ok", "mp4_ok": True}]
        res = {"ok": True, "frames": 952, "mp4_ok": True, "verdict": "ok", "output_dir": "D:/rec",
               "manifest": "m.json", "cameras": cams}
        lvl, txt = wl.stop_result_line(res, lambda p: {"sync": {"synced": True, "uncertainty_ms": 1.0}})
        self.assertEqual(lvl, "green")
        self.assertEqual(txt, "Saved: cam1 952 frames 15.00 fps ok · cam2 950 frames 15.00 fps ok · synced ±1.0 ms · D:/rec")

    def test_result_line_two_cameras_one_bad(self):
        cams = [{"frames": 952, "fps": 15.0, "verdict": "ok", "mp4_ok": True},
                {"frames": 400, "fps": 7.5, "verdict": "fps_low", "mp4_ok": False, "mp4_error": "av"}]
        res = {"ok": True, "output_dir": "D:/r", "cameras": cams}
        lvl, txt = wl.stop_result_line(res)
        self.assertEqual(lvl, "orange")
        self.assertIn("cam2 400 frames 7.50 fps stream check: fps_low · mp4 FAILED: av", txt)

    def test_result_line_one_camera_list_unchanged(self):
        res = {"ok": True, "frames": 10, "mp4_ok": True, "verdict": "ok", "output_dir": "D:/r",
               "cameras": [{"frames": 10, "fps": 15.0, "verdict": "ok", "mp4_ok": True}]}
        self.assertEqual(wl.stop_result_line(res)[1], "Saved: 10 frames · NOT synced: no sync information · D:/r")


SVC_OK = {"receiver": {"state": "found", "text": "receiver: found running", "error": None},
          "clock": {"state": "started", "text": "clock server: started here", "error": None}}


def cam(i, serial, fps=15.0, age=0.2, error=None, measured=True):
    return {"index": i, "serial": serial, "fps": fps, "age_s": age, "error": error, "measured": measured}


def panel(**kw):
    base = {"busy": None, "receiver_connected": True, "recording": False, "clock": OK_CLOCK, "network": "cable",
            "satellite_address": "192.168.50.10", "service_states": SVC_OK, "camera_on": True,
            "cameras": [cam(1, "4103305000"), cam(2, "4103513944", 14.9)]}
    base.update(kw)
    return base


class StatusRowsTests(unittest.TestCase):
    def rows(self, **kw):
        return wl.status_rows(panel(**kw))

    def by(self, rows):
        return {r[0]: r[1:] for r in rows}

    def test_all_good_rows_and_texts(self):
        rows = self.rows()
        self.assertEqual([r[0] for r in rows], ["Sync", "Network", "Receiver", "Clock server", "Camera 1",
                                                 "Camera 2", "Recording"])
        d = self.by(rows)
        self.assertEqual(d["Sync"], ("green", "±1.3 ms (router)"))
        self.assertEqual(d["Network"], ("green", "Cable · 192.168.50.10"))
        self.assertEqual(d["Receiver"], ("green", "connected"))
        self.assertEqual(d["Clock server"], ("green", "started by this window"))
        self.assertEqual(d["Camera 1"], ("green", "sat4103305000 · 15.0 frames/s"))
        self.assertEqual(d["Camera 2"], ("green", "sat4103513944 · 14.9 frames/s"))
        self.assertEqual(d["Recording"], ("grey", "not recording"))
        self.assertEqual(wl.overall_status(rows, False), ("green", "All good — ready to record"))

    def test_sync_rules(self):
        d = self.by(self.rows(clock=None))
        self.assertEqual(d["Sync"][0], "orange")
        self.assertEqual(d["Network"][0], "grey")
        d = self.by(self.rows(clock={"ok": False, "reachable": True, "error": "x"}))
        self.assertEqual(d["Sync"], ("red", "NOT synced"))
        self.assertEqual(d["Network"][0], "green")                  # the satellite answered
        d = self.by(self.rows(clock={"ok": False, "reachable": False, "error": "x"}))
        self.assertEqual(d["Sync"], ("red", "clock log unreachable"))
        self.assertEqual(d["Network"], ("red", "Cable · 192.168.50.10 · satellite not answering"))
        d = self.by(self.rows(clock={**OK_CLOCK, "age_s": 15.4}))
        self.assertEqual(d["Sync"], ("orange", "±1.3 ms (router) · clock log 15 s old"))

    def test_receiver_and_clock_server_rules(self):
        d = self.by(self.rows(receiver_connected=False))
        self.assertEqual(d["Receiver"], ("red", "not reachable"))
        self.assertEqual(self.by(self.rows(receiver_connected=False, step="starting receiver…"))["Receiver"],
                         ("orange", "starting receiver…"))
        err = {"receiver": {"state": "error", "text": "receiver: stopped", "error": "exit 1"}, "clock": SVC_OK["clock"]}
        self.assertEqual(self.by(self.rows(receiver_connected=False, service_states=err))["Receiver"],
                         ("red", "stopped"))
        started = {"receiver": {"state": "started", "text": "", "error": None}, "clock": SVC_OK["clock"]}
        self.assertEqual(self.by(self.rows(service_states=started))["Receiver"],
                         ("green", "connected · started by this window"))
        bad = {"receiver": SVC_OK["receiver"], "clock": {"state": "error", "text": "clock server: not answering",
                                                         "error": "..."}}
        self.assertEqual(self.by(self.rows(service_states=bad))["Clock server"], ("red", "not answering"))
        found = {"receiver": SVC_OK["receiver"], "clock": {"state": "found", "text": "", "error": None}}
        self.assertEqual(self.by(self.rows(service_states=found))["Clock server"], ("green", "already running"))
        self.assertEqual(self.by(self.rows(service_states={}))["Clock server"][0], "grey")

    def test_camera_rows(self):
        d = self.by(self.rows(cameras=[cam(1, "1", age=7.0, fps=0.0), cam(2, "2", age=None, fps=0.0,
                                                                         error="no frames from sat_cam2")]))
        self.assertEqual(d["Camera 1"], ("orange", "sat1 · no frames for 7 s"))
        self.assertEqual(d["Camera 2"], ("orange", "sat2 · no frames from sat_cam2"))
        # several cameras: a frame 4 s old already counts as missing (3 s), one camera tolerates 5 s
        self.assertEqual(self.by(self.rows(cameras=[cam(1, "1", age=4.0), cam(2, "2")]))["Camera 1"][0], "orange")
        self.assertEqual(self.by(self.rows(cameras=[cam(1, "1", age=4.0)]))["Camera 1"][0], "green")
        d = self.by(self.rows(cameras=[cam(1, "1", age=7.0)], camera_on=False))
        self.assertEqual(d["Camera 1"], ("orange", "sat1 · no frames for 7 s (camera off)"))
        d = self.by(self.rows(receiver_connected=False))
        self.assertEqual(d["Camera 1"], ("grey", "sat4103305000 · waiting for the receiver"))

    def test_camera_rows_with_preview_off(self):
        off = [cam(1, "1", measured=False), cam(2, "2", measured=False)]
        self.assertEqual(self.by(self.rows(cameras=off))["Camera 1"], ("green", "sat1 · on · preview off"))
        self.assertEqual(self.by(self.rows(cameras=off, camera_on=False))["Camera 2"], ("orange", "sat2 · off"))
        self.assertEqual(self.by(self.rows(cameras=off, camera_on=None))["Camera 2"][0], "grey")

    def test_recording_rows(self):
        d = self.by(self.rows(recording=True, elapsed_s=83, rate_bps=3.2e6, stalled_s=0.5))
        self.assertEqual(d["Recording"], ("green", "00:01:23 · 3.2 MB/s"))
        d = self.by(self.rows(recording=True, elapsed_s=83, rate_bps=0.0, stalled_s=4.0))
        self.assertEqual(d["Recording"], ("orange", "00:01:23 · 0 kB/s · file not growing"))
        self.assertEqual(self.by(self.rows(busy="starting"))["Recording"], ("orange", "starting…"))
        self.assertEqual(self.by(self.rows(busy="stopping", recording=True))["Recording"],
                         ("orange", "stopping · converting video"))

    def test_extra_rows(self):
        rows = self.rows(notice=("orange", "restart it"), settings_warning="could not save",
                         result=("green", "Saved: 952 frames"))
        self.assertEqual(rows[-3:], [("Notice", "orange", "restart it"), ("Settings", "orange", "not saved (see Details)"),
                                     ("Last recording", "green", "Saved: 952 frames")])

    def test_overall_status(self):
        rows = self.rows(receiver_connected=False)
        self.assertEqual(wl.overall_status(rows, False), ("red", "Receiver: not reachable"))
        self.assertEqual(wl.overall_status(self.rows(), True), ("green", "Recording — all good"))
        self.assertEqual(wl.overall_status(rows, True, "starting"), ("orange", "Starting recording…"))
        self.assertEqual(wl.overall_status(rows, True, "stopping")[0], "orange")
        # an old "Saved ..." result in orange must not become the headline problem
        rows = self.rows(result=("orange", "Saved: NOT synced"))
        self.assertEqual(wl.overall_status(rows, False), ("green", "All good — ready to record"))

    def test_detail_items(self):
        err = {"receiver": {"state": "error", "text": "receiver: stopped", "error": "receiver exited 1: boom"},
               "clock": SVC_OK["clock"]}
        p = panel(receiver_connected=False, service_states=err, receiver_error="ServiceError: refused",
                  clock={"ok": False, "reachable": False, "error": "clock log unreachable: timeout"},
                  settings_warning="could not save x")
        rows = wl.status_rows(p)
        lines = wl.sp.detail_lines(wl.detail_items(p), rows)
        self.assertEqual(lines, ["Settings: could not save x", "Receiver: receiver exited 1: boom",
                                 "Receiver: ServiceError: refused", "Clock log: clock log unreachable: timeout"])
        self.assertEqual(wl.sp.detail_lines(wl.detail_items(panel()), self.rows()), [])

    def test_details_open_default_closed(self):
        self.assertIs(wl.DEFAULTS["details_open"], False)


if __name__ == "__main__":
    unittest.main()


class ClockLabelChoiceTest(unittest.TestCase):
    # 2026-11-30: the satellite clock log held "laptop" (hand-started logger) and "cable" (window's logger);
    # Stop refused to sync ("clock log lists 2 labels") while the status line showed synced.
    def test_network_label_preferred_over_stale_one(self):
        self.assertEqual(wl.choose_label(["laptop", "cable"], network="cable"), "cable")
        self.assertEqual(wl.choose_label(["laptop", "router", "cable"], network="cable"), "cable")
        self.assertEqual(wl.choose_label(["cable", "router"], network="router"), "router")

    def test_configured_and_single_label_still_win(self):
        self.assertEqual(wl.choose_label(["laptop", "cable"], wanted="laptop", network="cable"), "laptop")
        self.assertEqual(wl.choose_label(["laptop"], network="cable"), "laptop")
        self.assertEqual(wl.choose_label(["a", "router"]), "router")

    def test_stop_uses_status_label(self):
        self.assertEqual(wl.stop_clock_label("", {"label": "cable"}), "cable")
        self.assertEqual(wl.stop_clock_label("router", {"label": "cable"}), "router")
        self.assertIsNone(wl.stop_clock_label("", None))
        self.assertIsNone(wl.stop_clock_label("", {"label": None}))

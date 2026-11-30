"""satellite/camera_pc_logic.py (no Qt, no thalamus, no network)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
import camera_pc_logic as cl  # noqa: E402

NOW = 1_000_000_000_000


class SettingsTests(unittest.TestCase):
    def test_first_run_creates_file_with_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "configs" / "camera_pc.local.json"
            s, warn = cl.load_settings(p)
            self.assertIsNone(warn)
            self.assertEqual(s, cl.DEFAULT_SETTINGS)
            self.assertEqual(json.loads(p.read_text()), cl.DEFAULT_SETTINGS)
            self.assertEqual(s["laptop_address_cable"], "192.168.50.20")
            self.assertEqual(s["camera_nodes"], [])
            self.assertIs(s["show_thalamus_window"], False)

    def test_migration_adds_missing_keys_keeps_values(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"laptop_address_cable": "10.0.0.2", "extra": 1}))
            s, warn = cl.load_settings(p)
            self.assertIsNone(warn)
            self.assertEqual(s["laptop_address_cable"], "10.0.0.2")
            self.assertEqual(s["clock_log_port"], 50061)
            self.assertEqual(s["extra"], 1)
            self.assertEqual(json.loads(p.read_text())["thalamus_port"], 50050)

    def test_damaged_file_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text("{not json")
            s, warn = cl.load_settings(p)
            self.assertEqual(s, cl.DEFAULT_SETTINGS)
            self.assertIn("unreadable", warn)
            self.assertEqual(p.read_text(), "{not json")

    def test_atomic_save_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            self.assertIsNone(cl.save_settings({"a": 1}, p))
            self.assertEqual(json.loads(p.read_text()), {"a": 1})
            self.assertEqual([x.name for x in Path(d).iterdir()], ["c.json"])

    def test_save_failure_returns_warning(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            self.assertIn("could not save", cl.save_settings({}, blocker / "sub" / "c.json"))

    def test_laptop_servers_skips_empty(self):
        s = dict(cl.DEFAULT_SETTINGS)
        self.assertEqual(cl.laptop_servers(s), [("cable", "192.168.50.20")])
        s["laptop_address_router"] = " 192.168.1.5 "
        self.assertEqual(cl.laptop_servers(s), [("cable", "192.168.50.20"), ("router", "192.168.1.5")])
        s["laptop_address_cable"] = ""
        self.assertEqual(cl.laptop_servers(s), [("router", "192.168.1.5")])


class CommandTests(unittest.TestCase):
    def test_thalamus_command_and_env(self):
        self.assertEqual(cl.thalamus_command(Path("/r/satellite/launch_satellite.sh")),
                         ["bash", "/r/satellite/launch_satellite.sh"])
        s = dict(cl.DEFAULT_SETTINGS)
        env = cl.thalamus_env(s, "/v/bin/python", {"PATH": "/bin", "QT_QPA_PLATFORM": "xcb"})
        self.assertEqual(env["THALAMUS_PYTHON"], "/v/bin/python")
        self.assertEqual(env["THALAMUS_PORT"], "50050")
        self.assertEqual(env["QT_QPA_PLATFORM"], "offscreen")
        self.assertTrue(env["THALAMUS_CERTS"].endswith("/certs"))
        self.assertNotIn("~", env["THALAMUS_CERTS"])
        s["show_thalamus_window"] = True
        env = cl.thalamus_env(s, "/v/bin/python", {"QT_QPA_PLATFORM": "offscreen"})
        self.assertNotIn("QT_QPA_PLATFORM", env)

    def test_clock_logger_command(self):
        s = dict(cl.DEFAULT_SETTINGS, laptop_address_router="192.168.1.5")
        cmd = cl.clock_logger_command("/v/bin/python", Path("/r/satellite/clock_logger.py"), s)
        self.assertEqual(cmd[:2], ["/v/bin/python", "/r/satellite/clock_logger.py"])
        self.assertEqual(cmd[2:6], ["--server", "cable=192.168.50.20:50050", "--server", "router=192.168.1.5:50050"])
        self.assertEqual(cmd[6], "--out")
        self.assertTrue(cmd[7].endswith("/clock_log") and "~" not in cmd[7])
        self.assertEqual(cmd[8:], ["--duration-s", "0", "--serve-port", "50061"])

    def test_clock_logger_command_one_address(self):
        cmd = cl.clock_logger_command("p", Path("c.py"), dict(cl.DEFAULT_SETTINGS))
        self.assertEqual(cmd.count("--server"), 1)


class AddressTests(unittest.TestCase):
    IP = ("lo               UNKNOWN        127.0.0.1/8 \n"
          "enp3s0           UP             192.168.50.10/24 \n"
          "wlp2s0           UP             192.168.1.37/24 10.0.0.9/16 \n"
          "docker0          DOWN           \n")

    def test_parse(self):
        got = cl.parse_ip_br_addr(self.IP)
        self.assertEqual(got, [("enp3s0", ["192.168.50.10/24"]), ("wlp2s0", ["192.168.1.37/24", "10.0.0.9/16"])])

    def test_text(self):
        t = cl.addresses_text(cl.parse_ip_br_addr(self.IP))
        self.assertIn("enp3s0 192.168.50.10", t)
        self.assertIn("wlp2s0 192.168.1.37, 10.0.0.9", t)
        self.assertIn("no IPv4", cl.addresses_text([]))

    def test_empty_and_garbage(self):
        self.assertEqual(cl.parse_ip_br_addr(""), [])
        self.assertEqual(cl.parse_ip_br_addr("garbage\n"), [])


PING_HDR = "seq,t1,t2,t3,t4,rtt_ns,offset_ns,instance_id\n"


class ClockRowTests(unittest.TestCase):
    def test_parse_with_trailer(self):
        row = cl.parse_ping_tail(PING_HDR + "1,100,200,300,1200000,1150000,5.0,abc\n2,1000,2,3,%d,1200000,5.0,abc\n" % NOW)
        self.assertEqual(row["t4_ns"], NOW)
        self.assertAlmostEqual(row["rtt_ms"], 1.2)

    def test_parse_without_trailer_uses_t4_minus_t1(self):
        row = cl.parse_ping_tail(PING_HDR + "1,1000000,,,3500000,,,\n")
        self.assertAlmostEqual(row["rtt_ms"], 2.5)

    def test_no_rows(self):
        self.assertIsNone(cl.parse_ping_tail(PING_HDR))
        self.assertIsNone(cl.parse_ping_tail(""))

    def test_answering_text(self):
        row = {"t1_ns": NOW - 1_300_000, "t4_ns": NOW, "rtt_ms": 1.2}
        st = cl.laptop_state("cable", "192.168.50.20", row, NOW + 2_000_000_000)
        self.assertTrue(st["answering"])
        self.assertEqual(st["text"], "laptop (cable) 192.168.50.20: answering, round trip 1.2 ms")

    def test_no_answer_text(self):
        row = {"t1_ns": NOW, "t4_ns": NOW, "rtt_ms": 1.2}
        st = cl.laptop_state("router", "192.168.1.5", row, NOW + 40_000_000_000)
        self.assertFalse(st["answering"])
        self.assertEqual(st["text"], "laptop (router) 192.168.1.5: no answer for 40 s")

    def test_no_row_and_error(self):
        self.assertIn("no ping recorded yet", cl.laptop_state("cable", "a", None, NOW)["text"])
        st = cl.laptop_state("cable", "a", None, NOW, error="refused")
        self.assertFalse(st["answering"])
        self.assertIn("not readable (refused)", st["text"])


class StatusTests(unittest.TestCase):
    UP = [{"label": "cable", "answering": True, "text": ""}]
    DOWN = [{"label": "cable", "answering": False, "text": ""}]

    def d(self, thal="found", cam=True, laptops=None, **kw):
        return cl.decide_status(thal, cam, self.UP if laptops is None else laptops, logger_state="started", **kw)

    def test_green(self):
        self.assertEqual(self.d()[0], cl.GREEN)
        self.assertEqual(self.d(thal="started")[0], cl.GREEN)
        both = self.UP + [{"label": "router", "answering": False, "text": ""}]
        self.assertEqual(self.d(laptops=both)[0], cl.GREEN)

    def test_orange(self):
        self.assertEqual(self.d(thal="starting")[0], cl.ORANGE)
        self.assertEqual(self.d(cam=None)[0], cl.ORANGE)
        self.assertEqual(self.d(cam=False)[0], cl.ORANGE)
        self.assertEqual(self.d(laptops=[])[0], cl.ORANGE)
        self.assertEqual(cl.decide_status("found", True, self.UP, logger_state="starting")[0], cl.ORANGE)

    def test_red(self):
        c, t = self.d(thal="error", thalamus_error="exited with code 1")
        self.assertEqual(c, cl.RED)
        self.assertIn("exited with code 1", t)
        self.assertEqual(self.d(laptops=self.DOWN)[0], cl.RED)
        self.assertEqual(self.d(has_servers=False)[0], cl.RED)
        self.assertEqual(cl.decide_status("found", True, self.UP, logger_state="error")[0], cl.RED)


class PreviewLogicTest(unittest.TestCase):
    def test_settings_defaults(self):
        self.assertIs(cl.DEFAULT_SETTINGS["preview_enabled"], True)
        self.assertEqual(cl.DEFAULT_SETTINGS["preview_max_fps"], 1)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"laptop_address_cable": "10.0.0.2"}))
            s, _ = cl.load_settings(p)
            self.assertIs(s["preview_enabled"], True)
            s["preview_enabled"] = False
            self.assertIsNone(cl.save_settings(s, p))
            self.assertIs(json.loads(p.read_text())["preview_enabled"], False)
            self.assertFalse(list(Path(d).glob("*.tmp")))

    def test_node_and_caption(self):
        self.assertEqual(cl.preview_node("thorcam2"), "thorcam2_h264")
        self.assertEqual(cl.preview_caption("thorcam1", 15.0, 0.1, None), "thorcam1 · 15.0 frames/s")
        self.assertEqual(cl.preview_caption("thorcam1", 0.0, 7.2, None), "thorcam1 · no frames for 7 s")
        self.assertEqual(cl.preview_caption("thorcam1", 0.0, None, None), "thorcam1 · no frames yet")
        self.assertEqual(cl.preview_caption("thorcam1", 0.0, None, "stream error: x"), "thorcam1 · stream error: x")

    def test_no_frames_warning(self):
        w = cl.no_frames_warning
        self.assertEqual(w("thorcam1", True, True, 7.4, 0), "thorcam1: no frames for 7 s")
        self.assertIsNone(w("thorcam1", True, True, 2.9, 0))          # frames arriving
        self.assertIsNone(w("thorcam1", True, True, 3.0, 0))          # exactly the limit: not yet
        self.assertIsNone(w("thorcam1", False, True, 20.0, 0))        # camera not Running
        self.assertIsNone(w("thorcam1", None, True, 20.0, 0))         # not known yet
        self.assertIsNone(w("thorcam1", True, False, 20.0, 0))        # previews off
        self.assertEqual(w("thorcam2", True, True, None, 5.0), "thorcam2: no frames for 5 s")  # never had one
        self.assertIsNone(w("thorcam2", True, True, None, 1.0))

    def test_with_frame_warnings(self):
        self.assertEqual(cl.with_frame_warnings(cl.GREEN, "ok", ["a: no frames for 5 s", "b: no frames for 6 s"]),
                         (cl.ORANGE, "a: no frames for 5 s; b: no frames for 6 s"))
        self.assertEqual(cl.with_frame_warnings(cl.GREEN, "ok", []), (cl.GREEN, "ok"))
        self.assertEqual(cl.with_frame_warnings(cl.RED, "bad", ["a: x"]), (cl.RED, "bad"))
        self.assertEqual(cl.with_frame_warnings(cl.ORANGE, "wait", ["a: x"]), (cl.ORANGE, "wait"))


if __name__ == "__main__":
    unittest.main()


class ServedLabelsTest(unittest.TestCase):
    def test_served_labels_from_index(self):
        html = '<a href="events.log">e</a><a href="laptop_analog.csv">a</a><a href="laptop_ping.csv">p</a>' \
               '<a href="cable_ping.csv">c</a><a href="cable_ping.csv">dup</a>'
        self.assertEqual(cl.served_labels(html), ["laptop", "cable"])
        self.assertEqual(cl.served_labels(""), [])

    def test_labels_to_poll_adds_unconfigured(self):
        got = cl.labels_to_poll([("cable", "192.168.50.20")], ["laptop", "cable"])
        self.assertEqual(got[0], ("cable", "192.168.50.20"))
        self.assertEqual(got[1][0], "laptop")
        self.assertIn("outside", got[1][1])
        self.assertEqual(cl.labels_to_poll([], []), [])


class LoggerSwapTest(unittest.TestCase):
    """2026-11-30: after Settings saved the router address, the clock logger kept running with --server cable
    only: the supervise worker restarted the stopped old logger before the new one was swapped in."""

    def test_settings_swap_starts_new_command_and_never_restarts_old(self):
        import threading
        import time as _t
        import camera_pc_window as w
        import window_processes as wp

        listening = {"on": True}
        started = []

        class FakeProc:
            def __init__(self, argv):
                self.argv, self.rc = argv, None
                started.append(argv)
                listening["on"] = True

            def poll(self):
                return self.rc

            def terminate(self):
                self.rc = 0
                listening["on"] = False

            def wait(self, t=None):
                _t.sleep(0.3)      # a real process takes a moment to exit: the window of the race
                return self.rc

            def kill(self):
                self.terminate()

        class FakeControl:
            connected = False

            def __init__(self, *a):
                pass

        tmp = Path(tempfile.mkdtemp())
        s = dict(cl.DEFAULT_SETTINGS)
        ctrl = w.Controller(s, tmp / "s.json", make_control=FakeControl)
        ctrl.thal_svc = wp.Service("camera Thalamus", lambda: False, None, enabled=False)
        old = wp.ManagedProcess("clock logger", ["logger", "--server", "cable=x"], tmp, tmp / "l.log",
                                popen=lambda argv, **k: FakeProc(argv))
        old.start(0.0)
        ctrl.logger_svc = wp.Service("clock logger", lambda: listening["on"], old)
        ctrl.states["logger"] = {"state": "started", "text": "", "error": None}
        new_cmd = ["logger", "--server", "cable=x", "--server", "router=y"]
        ctrl._logger_proc = lambda: wp.ManagedProcess("clock logger", new_cmd, tmp, tmp / "l.log",
                                                      popen=lambda argv, **k: FakeProc(argv))
        stop = threading.Event()

        def hammer():          # the supervise worker, polling as fast as it can
            while not stop.is_set():
                ctrl.logger_svc.ensure(_t.monotonic() + 1000)   # old's restart limit long passed
        th = threading.Thread(target=hammer, daemon=True)
        th.start()
        ctrl.apply_settings("x", "y")
        deadline = _t.time() + 5
        while _t.time() < deadline and started[-1] != new_cmd:
            _t.sleep(0.01)
        stop.set()
        th.join(2)
        self.assertEqual(started[-1], new_cmd)
        self.assertEqual(started.count(["logger", "--server", "cable=x"]), 1)   # the old one never came back


class CameraNodesTest(unittest.TestCase):
    CFG = {"nodes": [{"name": "thorcam1", "type": "THORCAM"}, {"name": "thorcam1_h264", "type": "MEDIA_CONVERTER"},
                     {"name": "thorcam2", "type": "THORCAM"}, {"name": "thorcam2_h264", "type": "MEDIA_CONVERTER"}]}

    def test_nodes_from_config_setting_and_fallback(self):
        self.assertEqual(cl.camera_nodes({}, self.CFG), ["thorcam1", "thorcam2"])
        self.assertEqual(cl.camera_nodes({"camera_node": "thorcam1"}, self.CFG), ["thorcam1", "thorcam2"])
        self.assertEqual(cl.camera_nodes({"camera_nodes": ["thorcam2"]}, self.CFG), ["thorcam2"])
        self.assertEqual(cl.camera_nodes({}, None), ["thorcam1"])
        self.assertEqual(cl.camera_nodes({"camera_node": "camX"}, {"nodes": []}), ["camX"])

    def test_repo_config_has_both_cameras(self):
        cfg = json.loads(cl.SATELLITE_CONFIG.read_text())
        self.assertEqual(cl.thorcam_nodes(cfg), ["thorcam1", "thorcam2"])
        serials = {n["name"]: n.get("Camera") for n in cfg["nodes"] if n.get("type") == "THORCAM"}
        self.assertEqual(serials, {"thorcam1": "UI124xSE-M:4103305000", "thorcam2": "UI124xSE-M:4103513944"})
        h264 = {n["name"]: n.get("Source") for n in cfg["nodes"] if n.get("type") == "MEDIA_CONVERTER"}
        self.assertEqual(h264, {"thorcam1_h264": "thorcam1", "thorcam2_h264": "thorcam2"})

    def test_cameras_on(self):
        self.assertIs(cl.cameras_on({"a": True, "b": True}), True)
        self.assertIs(cl.cameras_on({"a": True, "b": False}), False)
        self.assertIs(cl.cameras_on({"a": None, "b": False}), False)
        self.assertIsNone(cl.cameras_on({"a": True, "b": None}))
        self.assertIsNone(cl.cameras_on({}))
        self.assertEqual(cl.camera_lines(["a", "b"], {"a": True}), ["camera node a: running", "camera node b: not known yet"])

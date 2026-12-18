"""satellite/camera_pc_logic.py (no Qt, no thalamus, no network)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
import camera_pc_logic as cl  # noqa: E402
import status_panel_logic as sp  # noqa: E402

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

        def hammer():          # the supervise worker, polling as fast as it can (taking the lock, as _supervise does)
            while not stop.is_set():
                with ctrl.svc_lock:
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

    def test_node_detection_counts_webcam_thorcam_ffmpeg(self):
        cfg = {"nodes": [{"name": "w", "type": "WEBCAM"}, {"name": "w_h264", "type": "MEDIA_CONVERTER"},
                         {"name": "t", "type": "THORCAM"}, {"name": "f", "type": "FFMPEG"}, {"name": "x", "type": "REMOTE"}]}
        self.assertEqual(cl.camera_node_names(cfg), ["w", "t", "f"])
        self.assertEqual(cl.thorcam_nodes(cfg), ["w", "t", "f"])        # old name still works
        self.assertEqual(cl.camera_nodes({}, cfg), ["w", "t", "f"])

    def test_webcam_config_nodes(self):
        cfg = json.loads(cl.satellite_config_path({}).read_text())
        self.assertEqual(cl.camera_node_names(cfg), ["webcam1", "webcam2"])
        self.assertEqual(cl.camera_nodes({}, cfg), ["webcam1", "webcam2"])

    def test_satellite_config_setting(self):
        s = cl.DEFAULT_SETTINGS
        self.assertEqual(s["satellite_config"], "configs/satellite_webcam.json")
        self.assertEqual(s["webcam_controls"], {"exposure_dynamic_framerate": 0})
        self.assertEqual(cl.satellite_config_path({}), cl._HERE / "configs" / "satellite_webcam.json")
        old = cl.satellite_config_path({"satellite_config": "configs/satellite_thorcam.json"})
        self.assertEqual(old, cl._HERE / "configs" / "satellite_thorcam.json")
        self.assertEqual(cl.camera_node_names(json.loads(old.read_text())), ["thorcam1", "thorcam2"])
        self.assertEqual(cl.satellite_config_path({"satellite_config": "/x/y.json"}), Path("/x/y.json"))

    def test_thalamus_env_config(self):
        env = cl.thalamus_env(cl.DEFAULT_SETTINGS, "py", base={}, config=Path("/a/b.json"))
        self.assertEqual(env["THALAMUS_CONFIG"], "/a/b.json")
        self.assertNotIn("THALAMUS_CONFIG", cl.thalamus_env(cl.DEFAULT_SETTINGS, "py", base={}))

    def test_webcam_problem_rows(self):
        rows = [("Camera Thalamus", "green", "x")]
        r = cl.status_rows({"state": "started"}, {"state": "started"}, ["webcam2"], {"webcam2": True}, True, [],
                           cl.DEFAULT_SETTINGS, [], webcam_problems=["webcam ACA0382F is not plugged in"])
        self.assertIn(("Webcam", "red", "webcam ACA0382F is not plugged in"), r)

    def test_repo_config_has_both_cameras(self):
        cfg = json.loads((cl._HERE / "configs" / "satellite_thorcam.json").read_text())
        self.assertEqual(cl.thorcam_nodes(cfg), ["thorcam1", "thorcam2"])
        serials = {n["name"]: n.get("Camera") for n in cfg["nodes"] if n.get("type") == "THORCAM"}
        self.assertEqual(serials, {"thorcam1": "UI124xSE-M:4103305000", "thorcam2": "UI124xSE-M:4103513944"})
        h264 = {n["name"]: n.get("Source") for n in cfg["nodes"] if n.get("type") == "MEDIA_CONVERTER"}
        self.assertEqual(h264, {"thorcam1_h264": "thorcam1", "thorcam2_h264": "thorcam2"})

    def test_repo_config_opens_no_thalamus_viewer_windows(self):
        cfg = json.loads((cl._HERE / "configs" / "satellite_thorcam.json").read_text())
        views = {n["name"]: n.get("View") for n in cfg["nodes"] if n.get("type") == "THORCAM"}
        self.assertEqual(views, {"thorcam1": False, "thorcam2": False})

    def test_cameras_on(self):
        self.assertIs(cl.cameras_on({"a": True, "b": True}), True)
        self.assertIs(cl.cameras_on({"a": True, "b": False}), False)
        self.assertIs(cl.cameras_on({"a": None, "b": False}), False)
        self.assertIsNone(cl.cameras_on({"a": True, "b": None}))
        self.assertIsNone(cl.cameras_on({}))
        self.assertEqual(cl.camera_lines(["a", "b"], {"a": True}), ["camera node a: running", "camera node b: not known yet"])


NOW_NS = 5_000_000_000_000


def lap(label, addr, answering, short):
    return {"label": label, "address": addr, "answering": answering, "short": short, "text": "x"}


UP = {"state": "found", "text": "", "error": None}
STARTED = {"state": "started", "text": "", "error": None}


class StatusRowsTests(unittest.TestCase):
    def rows(self, **kw):
        a = dict(thalamus=UP, logger=STARTED, nodes=["thorcam1", "thorcam2"],
                 camera_states={"thorcam1": True, "thorcam2": True}, connected=True,
                 laptops=[lap("cable", "192.168.50.20", True, "answering · 1.2 ms")],
                 settings={"laptop_address_cable": "192.168.50.20", "laptop_address_router": ""},
                 addresses=[("enp3s0", ["192.168.50.10/24"]), ("wlp2s0", ["10.102.204.48/24"])],
                 fps={"thorcam1": 15.0, "thorcam2": 14.9})
        a.update(kw)
        return cl.status_rows(**a)

    def test_all_good(self):
        rows = self.rows()
        self.assertEqual([r[0] for r in rows], ["Camera Thalamus", "Camera 1", "Camera 2", "Clock logger",
                                                 "Laptop (cable)", "This computer"])
        self.assertTrue(all(r[1] == "green" for r in rows), rows)
        self.assertEqual(rows[1][2], "thorcam1 · running · 15.0 frames/s")
        self.assertEqual(rows[3][2], "running · started by this window")
        self.assertEqual(rows[4][2], "192.168.50.20 · answering · 1.2 ms")
        self.assertEqual(rows[5][2], "cable 192.168.50.10 · Wi-Fi 10.102.204.48")
        self.assertEqual(cl.overall_status(rows, 2), ("green", "All good — cameras on, laptop answering"))
        self.assertEqual(cl.overall_status(rows, 1)[1], "All good — camera on, laptop answering")

    def test_camera_rules(self):
        rows = self.rows(camera_states={"thorcam1": False, "thorcam2": True}, gaps={"thorcam2": 7.2},
                         fps={"thorcam1": 15.0})
        self.assertEqual(rows[1], ("Camera 1", "orange", "thorcam1 · off"))
        self.assertEqual(rows[2], ("Camera 2", "orange", "thorcam2 · running · no frames for 7 s"))
        self.assertEqual(cl.overall_status(rows)[0], "orange")
        self.assertEqual(cl.overall_status(rows)[1], "Camera 1: thorcam1 · off")
        rows = self.rows(camera_states={"thorcam1": None, "thorcam2": True}, fps={})
        self.assertEqual(rows[1][1:], ("orange", "thorcam1 · node not found yet (retrying)"))
        self.assertEqual(rows[2][1:], ("green", "thorcam2 · running"))          # preview off: no frame rate
        rows = self.rows(connected=False, camera_states={})
        self.assertEqual([r[1] for r in rows[1:3]], ["grey", "grey"])
        self.assertEqual(rows[0][1:], ("orange", "running · connecting…"))

    def test_thalamus_and_logger_rules(self):
        err = {"state": "error", "text": "", "error": "boom"}
        rows = self.rows(thalamus=err, connected=False, camera_states={})
        self.assertEqual(rows[0], ("Camera Thalamus", "red", "problem (see Details)"))
        self.assertEqual(cl.overall_status(rows)[1], "Camera Thalamus: problem (see Details)")
        self.assertEqual(self.rows(thalamus={"state": "starting", "text": "", "error": None}, connected=False,
                                   camera_states={})[0][1:], ("orange", "starting…"))
        self.assertEqual(self.rows(thalamus={"state": "started", "text": "", "error": None})[0][2],
                         "running · started by this window")
        self.assertEqual(self.rows(logger=err)[3][1], "red")
        self.assertEqual(self.rows(logger={"state": "starting", "text": "", "error": None})[3][1], "orange")

    def test_laptop_rules(self):
        two = [lap("cable", "192.168.50.20", True, "answering · 1.2 ms"),
               lap("router", "192.168.1.50", False, "no answer for 40 s")]
        rows = self.rows(laptops=two)
        self.assertEqual(rows[5], ("Laptop (router)", "orange", "192.168.1.50 · no answer for 40 s"))
        none = [lap("cable", "192.168.50.20", False, "no answer for 40 s")]
        rows = self.rows(laptops=none)
        self.assertEqual(rows[4][1], "red")
        self.assertEqual(cl.overall_status(rows)[1], "Laptop (cable): 192.168.50.20 · no answer for 40 s")
        outside = [lap("laptop", "(logger started outside this window)", True, "answering · 3.0 ms")]
        self.assertEqual(self.rows(laptops=outside)[4][2], "started outside this window · answering · 3.0 ms")
        pending = self.rows(laptops=[])                 # configured, not polled yet
        self.assertEqual(pending[4], ("Laptop (cable)", "grey", "192.168.50.20 · waiting for the first clock-log reading"))
        self.assertEqual(cl.overall_status(pending)[0], "green")      # grey rows never decide
        nothing = self.rows(laptops=[], settings={"laptop_address_cable": "", "laptop_address_router": ""})
        self.assertIn(("Laptop", "red", "no address set (Settings…)"), nothing)
        self.assertEqual(nothing[3], ("Clock logger", "grey", "not started (no laptop address)"))

    def test_router_row_only_when_set(self):
        s = {"laptop_address_cable": "192.168.50.20", "laptop_address_router": "192.168.1.50"}
        self.assertEqual([lab for lab, _a in cl.laptop_servers(s)], ["cable", "router"])
        rows = self.rows(laptops=[lap("cable", "192.168.50.20", True, "answering · 1 ms")])
        self.assertFalse([r for r in rows if "router" in r[0]])

    def test_this_computer_and_extras(self):
        rows = self.rows(addresses=[])
        self.assertEqual(rows[-1], ("This computer", "orange", "no IPv4 address found"))
        rows = self.rows(note="restart the clock logger yourself", settings_warning="could not save x")
        self.assertIn(("Note", "orange", "restart the clock logger yourself"), rows)
        self.assertIn(("Settings", "orange", "not saved (see Details)"), rows)

    def test_addresses_compact_and_iface_kind(self):
        self.assertEqual(cl.iface_kind("enp3s0"), "cable")
        self.assertEqual(cl.iface_kind("eth0"), "cable")
        self.assertEqual(cl.iface_kind("wlp2s0"), "Wi-Fi")
        self.assertEqual(cl.iface_kind("docker0"), "docker0")
        self.assertEqual(cl.addresses_compact([("enp3s0", ["1.2.3.4/24", "5.6.7.8/16"])]), "cable 1.2.3.4, 5.6.7.8")
        self.assertEqual(cl.addresses_compact([]), "")

    def test_laptop_state_short_and_address(self):
        row = {"t1_ns": NOW_NS - 3_000_000_000, "t4_ns": NOW_NS - 2_000_000_000, "rtt_ms": 1.24}
        st = cl.laptop_state("cable", "1.2.3.4", row, NOW_NS)
        self.assertEqual((st["address"], st["short"]), ("1.2.3.4", "answering · 1.2 ms"))
        self.assertEqual(cl.laptop_state("cable", "a", row, NOW_NS + 40_000_000_000)["short"], "no answer for 42 s")
        self.assertEqual(cl.laptop_state("cable", "a", None, NOW_NS)["short"], "no ping recorded yet")
        self.assertEqual(cl.laptop_state("cable", "a", None, NOW_NS, error="x")["short"], "clock log not readable")

    def test_no_frames_gap_matches_warning(self):
        self.assertEqual(cl.no_frames_gap(True, True, 7.4, 0), 7.4)
        self.assertIsNone(cl.no_frames_gap(True, True, 3.0, 0))
        self.assertIsNone(cl.no_frames_gap(False, True, 20.0, 0))
        self.assertIsNone(cl.no_frames_gap(True, False, 20.0, 0))
        self.assertEqual(cl.no_frames_gap(True, True, None, 5.0), 5.0)

    def test_detail_items_dedupe_against_rows(self):
        err = {"state": "error", "text": "", "error": "camera Thalamus did not answer within 60 s (log: /x)"}
        rows = self.rows(thalamus=err)
        lines = sp.detail_lines(cl.detail_items(err, STARTED, "Thalamus has no node 'thorcam2' yet", None,
                                                "could not save s"), rows)
        self.assertEqual(lines, ["Camera Thalamus: camera Thalamus did not answer within 60 s (log: /x)",
                                 "Cameras: Thalamus has no node 'thorcam2' yet", "Settings: could not save s"])

    def test_default_details_closed(self):
        self.assertIs(cl.DEFAULT_SETTINGS["details_open"], False)


class HideViewersTest(unittest.TestCase):
    """The satellite window switches Thalamus's own viewer windows off, once per connection, in the supervise worker."""

    def test_view_false_once_per_connection(self):
        import camera_pc_window as w
        import window_processes as wp
        calls = []

        class FakeControl:
            def __init__(self, *a):
                self.connected = False
                self.nodes = {"thorcam1": {"Running": True, "View": True}, "thorcam2": {"Running": True, "View": True}}

            def connect(self):
                self.connected = True

            def close(self):
                self.connected = False

            def get_node(self, name):
                return self.nodes.get(name)

            def set_node_property(self, name, key, value):
                calls.append((name, key, value))

        tmp = Path(tempfile.mkdtemp())
        ctrl = w.Controller(dict(cl.DEFAULT_SETTINGS), tmp / "s.json", make_control=FakeControl)
        ctrl.camera_nodes = ["thorcam1", "thorcam2"]
        ctrl.thal_svc = wp.Service("camera Thalamus", lambda: True, None, enabled=False)
        ctrl.logger_svc = wp.Service("clock logger", lambda: True, None, enabled=False)
        ctrl._supervise()
        ctrl._supervise()
        self.assertEqual(calls, [("thorcam1", "View", False), ("thorcam2", "View", False)])
        ctrl.control.close()                      # connection lost: the next connect hides the viewers again
        ctrl._supervise()
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(c[1:] == ("View", False) for c in calls))


class KeepLaptopRowsTest(unittest.TestCase):
    def test_stale_unconfigured_labels_hidden(self):
        rows = [{"label": "cable", "answering": True}, {"label": "laptop", "answering": False},
                {"label": "router", "answering": False}, {"label": "old", "answering": True}]
        got = [r["label"] for r in cl.keep_laptop_rows(rows, {"cable"})]
        self.assertEqual(got, ["cable", "old"])
        got = [r["label"] for r in cl.keep_laptop_rows([{"label": "cable", "answering": False}], {"cable"})]
        self.assertEqual(got, ["cable"])     # a configured laptop that is silent stays visible (it is a problem)


class ConnectionSwitchTest(unittest.TestCase):
    def test_servers_follow_switches(self):
        s = dict(cl.DEFAULT_SETTINGS, laptop_address_router="192.168.0.222")
        self.assertEqual(cl.laptop_servers(s), [("cable", "192.168.50.20"), ("router", "192.168.0.222")])
        self.assertEqual(cl.laptop_servers(dict(s, use_cable=False)), [("router", "192.168.0.222")])
        self.assertEqual(cl.laptop_servers(dict(s, use_router=False)), [("cable", "192.168.50.20")])
        self.assertEqual(cl.laptop_servers({"laptop_address_cable": "1.2.3.4"}), [("cable", "1.2.3.4")])  # old file
        self.assertEqual(cl.laptop_servers(dict(cl.DEFAULT_SETTINGS)), [("cable", "192.168.50.20")])  # router empty

    def test_validate_connections(self):
        self.assertEqual(cl.validate_connections(True, "192.168.50.20", False, ""), [])
        self.assertEqual(cl.validate_connections(True, "192.168.50.20", True, "192.168.0.222"), [])
        self.assertEqual(cl.validate_connections(False, "x", True, "laptop.local"), [])
        self.assertTrue(cl.validate_connections(False, "", False, ""))           # none on
        self.assertTrue(cl.validate_connections(True, "", False, ""))            # on without address
        self.assertTrue(cl.validate_connections(True, "192.168.50.999", False, ""))
        self.assertTrue(cl.validate_connections(False, "", True, "192.168"))
        self.assertEqual(cl.validate_connections(False, "garbage!!", True, "10.0.0.1"), [])  # off: not checked


class WebcamExposureTest(unittest.TestCase):
    FIXED = {"exposure_dynamic_framerate": 0, "auto_exposure": 1, "exposure_time_absolute": 312, "gain": 128,
             "sharpness": 128}

    def test_default_is_fixed(self):
        self.assertEqual(cl.DEFAULT_SETTINGS["webcam_exposure"], {"mode": "fixed", "exposure_time_absolute": 312, "gain": 128,
                                                                   "sharpness": 128})
        self.assertEqual(cl.webcam_controls(cl.DEFAULT_SETTINGS), self.FIXED)

    def test_control_order_auto_exposure_before_exposure_time(self):
        keys = list(cl.webcam_controls(cl.DEFAULT_SETTINGS))
        self.assertEqual(keys, ["exposure_dynamic_framerate", "auto_exposure", "exposure_time_absolute", "gain", "sharpness"])

    def test_auto_mode_sets_auto_exposure_and_sharpness(self):
        s = dict(cl.DEFAULT_SETTINGS, webcam_exposure={"mode": "auto", "exposure_time_absolute": 78, "gain": 10,
                                                      "sharpness": 160})
        self.assertEqual(cl.webcam_controls(s), {"exposure_dynamic_framerate": 0, "auto_exposure": 3, "sharpness": 160})

    def test_fixed_values_used(self):
        s = dict(cl.DEFAULT_SETTINGS, webcam_exposure={"mode": "fixed", "exposure_time_absolute": 78, "gain": 0})
        self.assertEqual(cl.webcam_controls(s)["exposure_time_absolute"], 78)
        self.assertEqual(cl.webcam_controls(s)["gain"], 0)

    def test_old_webcam_controls_exposure_keys_are_dropped(self):
        s = dict(cl.DEFAULT_SETTINGS, webcam_controls={"exposure_dynamic_framerate": 0, "auto_exposure": 3,
                                                       "exposure_time_absolute": 5, "gain": 3, "sharpness": 64,
                                                       "brightness": 100})
        got = cl.webcam_controls(s)
        self.assertEqual(got, {"exposure_dynamic_framerate": 0, "brightness": 100, "auto_exposure": 1,
                               "exposure_time_absolute": 312, "gain": 128, "sharpness": 128})

    def test_sharpness(self):
        ok = lambda v: cl.webcam_exposure({"webcam_exposure": {"sharpness": v}})["sharpness"]
        self.assertEqual([ok(v) for v in (0, 64, 255)], [0, 64, 255])
        self.assertEqual([ok(v) for v in (-1, 256, True, "64", 64.0, None)], [128] * 6)
        self.assertEqual([bool(cl.sharpness_warning(v)) for v in (0, 64, 127, 128, 160)],
                         [True, True, True, False, False])

    def test_satellite_file_of_2026_12_16_comes_out_at_128(self):
        """webcam_controls held sharpness 64 (loses frames) and webcam_exposure had no sharpness yet."""
        s = dict(cl.DEFAULT_SETTINGS,
                 webcam_controls={"exposure_dynamic_framerate": 0, "auto_exposure": 1, "exposure_time_absolute": 312,
                                  "gain": 128, "sharpness": 64},
                 webcam_exposure={"mode": "fixed", "exposure_time_absolute": 312, "gain": 128})
        self.assertEqual(cl.webcam_controls(s), self.FIXED)

    def test_bad_and_partial_values_fall_back_to_defaults(self):
        D = cl.DEFAULT_EXPOSURE
        for bad in (None, "x", 5, [], {}, {"mode": "fast"}, {"exposure_time_absolute": "312"}):
            self.assertEqual(cl.webcam_exposure({"webcam_exposure": bad}), D, bad)
        self.assertEqual(cl.webcam_exposure({}), D)
        self.assertEqual(cl.webcam_exposure(None), D)
        got = cl.webcam_exposure({"webcam_exposure": {"mode": "auto", "exposure_time_absolute": 333, "gain": 300}})
        self.assertEqual(got, {"mode": "auto", "exposure_time_absolute": 312, "gain": 128, "sharpness": 128})   # 333 is not a step
        got = cl.webcam_exposure({"webcam_exposure": {"exposure_time_absolute": 39, "gain": -1}})
        self.assertEqual(got, {"mode": "fixed", "exposure_time_absolute": 39, "gain": 128, "sharpness": 128})
        self.assertEqual(cl.webcam_exposure({"webcam_exposure": {"gain": True}})["gain"], 128)
        self.assertEqual(cl.webcam_exposure({"webcam_exposure": {"gain": 12.5}})["gain"], 128)

    def test_bad_webcam_controls_never_raise(self):
        for bad in (None, "x", [1], 3):
            self.assertEqual(cl.webcam_controls({"webcam_controls": bad}),
                             {"exposure_dynamic_framerate": 0, "auto_exposure": 1,
                              "exposure_time_absolute": 312, "gain": 128, "sharpness": 128})
        self.assertEqual(cl.webcam_controls(None), self.FIXED)

    def test_labels_and_status(self):
        self.assertEqual([cl.exposure_label(x) for x in cl.EXPOSURE_STEPS],
                         ["31.2 ms (default)", "15.6 ms", "7.8 ms", "3.9 ms", "1.9 ms", "0.9 ms", "0.5 ms", "0.3 ms"])
        self.assertEqual(cl.exposure_status(cl.DEFAULT_EXPOSURE), "Exposure mode: fixed, 31.2 ms, gain 128, sharpness 128")
        self.assertIn("automatic", cl.exposure_status({"mode": "auto"}))

    def test_migration_of_an_old_settings_file(self):
        old = {"laptop_address_cable": "10.0.0.2",
               "webcam_controls": {"exposure_dynamic_framerate": 0, "auto_exposure": 3}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps(old))
            s, warn = cl.load_settings(p)
            self.assertIsNone(warn)
            self.assertEqual(s["webcam_exposure"], cl.DEFAULT_EXPOSURE)          # key added and saved
            self.assertEqual(json.loads(p.read_text())["webcam_exposure"], cl.DEFAULT_EXPOSURE)
            self.assertEqual(cl.webcam_controls(s), self.FIXED)                  # old auto_exposure 3 no longer wins

    def test_webcam_setup_defaults_match(self):
        import webcam_setup as ws
        self.assertEqual(ws.DEFAULT_CONTROLS, cl.webcam_controls(cl.DEFAULT_SETTINGS))
        self.assertEqual(list(ws.DEFAULT_CONTROLS), list(cl.webcam_controls(cl.DEFAULT_SETTINGS)))


class IconTest(unittest.TestCase):
    def test_launcher_and_window_use_the_same_existing_icon(self):
        sat = Path(cl.__file__).resolve().parent
        lines = [s for s in (sat / "camera_pc_window.desktop").read_text().splitlines() if s.startswith("Icon=")]
        self.assertEqual(len(lines), 1)
        icon = sat.parent / lines[0].split("/video_recording_gui/")[1]
        data = icon.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(int.from_bytes(data[16:20], "big"), 256)          # width in px
        self.assertIn('"icons" / "%s"' % icon.name, (sat / "camera_pc_window.py").read_text(encoding="utf-8"))

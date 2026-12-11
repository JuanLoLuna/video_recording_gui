"""Settings dialog logic (satellite/window_logic.py) and live apply (satellite_window.Controller)."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE / "satellite"))
sys.path.insert(0, str(HERE))
import window_logic as wl  # noqa: E402


class MigrationTests(unittest.TestCase):
    def test_defaults(self):
        s = wl.normalize_settings({})
        self.assertEqual((s["network"], s["satellite_address_cable"], s["satellite_address_router"], s["satellite_address"]),
                         ("cable", "192.168.50.10", "", "192.168.50.10"))

    def test_legacy_cable_address(self):
        s = wl.normalize_settings({"satellite_address": "192.168.50.77"})
        self.assertEqual((s["network"], s["satellite_address_cable"], s["satellite_address"]),
                         ("cable", "192.168.50.77", "192.168.50.77"))
        self.assertEqual(s["satellite_address_router"], "")

    def test_legacy_other_address_is_router(self):
        s = wl.normalize_settings({"satellite_address": "192.168.0.130"})
        self.assertEqual((s["network"], s["satellite_address_router"], s["satellite_address"]),
                         ("router", "192.168.0.130", "192.168.0.130"))
        self.assertEqual(s["satellite_address_cable"], "192.168.50.10")
        self.assertEqual(wl.normalize_settings({"satellite_address": "satcam.local"})["network"], "router")

    def test_derived_address_wins_over_stale_file_value(self):
        s = wl.normalize_settings({"network": "router", "satellite_address_router": "10.0.0.5",
                                   "satellite_address": "192.168.50.10"})
        self.assertEqual(s["satellite_address"], "10.0.0.5")
        s = wl.normalize_settings({"network": "cable", "satellite_address_cable": "192.168.50.20"})
        self.assertEqual(s["satellite_address"], "192.168.50.20")

    def test_bad_network_falls_back_to_cable(self):
        self.assertEqual(wl.normalize_settings({"network": "bluetooth"})["network"], "cable")

    def test_load_settings_migrates_file_and_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as dd:
            p = Path(dd) / "w.json"
            p.write_text(json.dumps({"satellite_address": "192.168.0.130", "serial": "9"}))
            s, warn = wl.load_settings(p)
            self.assertIsNone(warn)
            self.assertEqual((s["network"], s["satellite_address"], s["serial"]), ("router", "192.168.0.130", "9"))
            self.assertNotIn("network", json.loads(p.read_text()))


class CameraListTests(unittest.TestCase):
    def test_default_from_serial_key(self):
        s = wl.normalize_settings({"serial": "777"})
        self.assertEqual(s["cameras"], [{"serial": "777", "satellite_node": "webcam1"}])
        self.assertEqual(s["serial"], "777")
        self.assertEqual(wl.normalize_settings({})["cameras"],
                         [{"serial": wl.DEFAULTS["serial"], "satellite_node": "webcam1"}])

    def test_two_cameras_keep_order_and_first_serial_wins(self):
        s = wl.normalize_settings({"serial": "old", "cameras": [
            {"serial": 111, "satellite_node": "thorcam1"}, {"serial": "222"}]})
        self.assertEqual(s["cameras"], [{"serial": "111", "satellite_node": "thorcam1"},
                                        {"serial": "222", "satellite_node": "webcam2"}])
        self.assertEqual(s["serial"], "111")

    def test_unusable_cameras_fall_back_to_serial(self):
        for bad in ([], "x", [{"satellite_node": "thorcam1"}], [None]):
            s = wl.normalize_settings({"serial": "9", "cameras": bad})
            self.assertEqual(s["cameras"], [{"serial": "9", "satellite_node": "webcam1"}], bad)

    def test_load_settings_migrates_file_and_leaves_it_alone(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "w.json"
            p.write_text(json.dumps({"serial": "5"}))
            s, warn = wl.load_settings(p)
            self.assertEqual(s["cameras"], [{"serial": "5", "satellite_node": "webcam1"}])
            self.assertEqual(json.loads(p.read_text()), {"serial": "5"})


class ValidationTests(unittest.TestCase):
    def test_good_addresses(self):
        for a in ("192.168.50.10", "192.168.0.130", " 10.0.0.1 ", "satcam", "sat-cam.local", "a1.b2.example.org"):
            self.assertIsNone(wl.validate_address(a), a)

    def test_bad_addresses(self):
        for a in ("", "   ", "192.168.0", "192.168.0.256", "1.2.3.4.5", "192.168.0.1:50050",
                  "http://x", "has space", "-bad.local", "bad-.local", "a..b"):
            self.assertIsNotNone(wl.validate_address(a), a)

    def test_folder_existing_writable_leaves_no_temp_file(self):
        with tempfile.TemporaryDirectory() as dd:
            self.assertIsNone(wl.validate_output_dir(dd))
            self.assertEqual(os.listdir(dd), [])

    def test_folder_missing_not_created_while_typing_but_created_on_ok(self):
        with tempfile.TemporaryDirectory() as dd:
            target = os.path.join(dd, "a", "b")
            self.assertIsNone(wl.validate_output_dir(target))
            self.assertFalse(os.path.exists(target))
            self.assertIsNone(wl.validate_output_dir(target, create=True))
            self.assertTrue(os.path.isdir(target))
            self.assertEqual(os.listdir(target), [])

    def test_folder_empty_relative_or_a_file(self):
        self.assertIsNotNone(wl.validate_output_dir(""))
        self.assertIsNotNone(wl.validate_output_dir("recordings"))
        with tempfile.TemporaryDirectory() as dd:
            f = os.path.join(dd, "x.txt")
            Path(f).write_text("x")
            self.assertIn("file", wl.validate_output_dir(f))
            self.assertIn("file", wl.validate_output_dir(os.path.join(f, "sub")))

    def test_folder_unwritable(self):
        with tempfile.TemporaryDirectory() as dd:
            with mock.patch("window_logic.tempfile.mkstemp", side_effect=PermissionError(13, "Permission denied")):
                self.assertIn("not writable", wl.validate_output_dir(dd))
            with mock.patch("window_logic.os.makedirs", side_effect=PermissionError(13, "Permission denied")):
                self.assertIn("cannot create", wl.validate_output_dir(os.path.join(dd, "new"), create=True))

    @unittest.skipIf(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), "needs POSIX non-root")
    def test_folder_really_read_only(self):
        with tempfile.TemporaryDirectory() as dd:
            os.chmod(dd, 0o500)
            try:
                self.assertIn("not writable", wl.validate_output_dir(dd))
                self.assertIn("not writable", wl.validate_output_dir(os.path.join(dd, "sub")))
            finally:
                os.chmod(dd, 0o700)


class UpdatesAndSaveTests(unittest.TestCase):
    cur = wl.normalize_settings({})

    def test_no_change_no_updates(self):
        self.assertEqual(wl.settings_updates(self.cur, "cable", "192.168.50.10", "", self.cur["output_dir"]), {})

    def test_folder_only(self):
        self.assertEqual(wl.settings_updates(self.cur, "cable", "192.168.50.10", "", "D:/rec"), {"output_dir": "D:/rec"})

    def test_switch_to_router_derives_address_and_writes_all_connection_keys(self):
        u = wl.settings_updates(self.cur, "router", " 192.168.50.10", "192.168.0.130 ", self.cur["output_dir"])
        self.assertEqual(u, {"network": "router", "satellite_address_cable": "192.168.50.10",
                             "satellite_address_router": "192.168.0.130", "satellite_address": "192.168.0.130"})

    def test_edit_unused_address_still_saved(self):
        u = wl.settings_updates(self.cur, "cable", "192.168.50.10", "10.1.1.1", self.cur["output_dir"])
        self.assertEqual(u["satellite_address"], "192.168.50.10")
        self.assertEqual(u["satellite_address_router"], "10.1.1.1")

    def test_unknown_network_rejected(self):
        with self.assertRaises(ValueError):
            wl.settings_updates(self.cur, "bluetooth", "a", "b", "c")

    def test_single_atomic_write_keeps_unknown_keys(self):
        with tempfile.TemporaryDirectory() as dd:
            p = Path(dd) / "w.json"
            p.write_text(json.dumps({"serial": "9", "my_note": "keep me", "satellite_address": "192.168.50.10"}))
            u = wl.settings_updates(self.cur, "router", "192.168.50.10", "192.168.0.130", "D:/rec")
            with mock.patch("window_logic.os.replace", wraps=os.replace) as rep:
                self.assertIsNone(wl.update_settings(u, p))
            self.assertEqual(rep.call_count, 1)
            data = json.loads(p.read_text())
            self.assertEqual((data["serial"], data["my_note"], data["output_dir"], data["network"], data["satellite_address"]),
                             ("9", "keep me", "D:/rec", "router", "192.168.0.130"))
            self.assertEqual(wl.load_settings(p)[0]["satellite_address"], "192.168.0.130")
            self.assertEqual([f for f in os.listdir(dd) if f != "w.json"], [])

    def test_failed_save_returns_warning_and_keeps_file(self):
        with tempfile.TemporaryDirectory() as dd:
            p = Path(dd) / "w.json"
            p.write_text('{"serial": "9"}')
            with mock.patch("window_logic.os.replace", side_effect=OSError("disk full")):
                self.assertIn("disk full", wl.update_settings({"output_dir": "x"}, p))
            self.assertEqual(json.loads(p.read_text()), {"serial": "9"})


class RestartPlanTests(unittest.TestCase):
    def test_unchanged_address_needs_nothing(self):
        for here in (True, False):
            self.assertEqual(wl.restart_plan("1.2.3.4", "1.2.3.4", here),
                             {"address_changed": False, "regenerate_config": False,
                              "restart_receiver": False, "warn_not_started_here": False})

    def test_started_here_restarts(self):
        p = wl.restart_plan("1.2.3.4", "5.6.7.8", True)
        self.assertEqual((p["regenerate_config"], p["restart_receiver"], p["warn_not_started_here"]), (True, True, False))

    def test_found_running_only_warns(self):
        p = wl.restart_plan("1.2.3.4", "5.6.7.8", False, receiver_running=True)
        self.assertEqual((p["regenerate_config"], p["restart_receiver"], p["warn_not_started_here"]), (True, False, True))

    def test_nothing_running_needs_no_warning(self):
        p = wl.restart_plan("1.2.3.4", "5.6.7.8", False, receiver_running=False)
        self.assertEqual((p["restart_receiver"], p["warn_not_started_here"]), (False, False))


class SerialsTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(wl.parse_serials(" 4103305000,4103513944 ; 123456 "), ["4103305000", "4103513944", "123456"])
        self.assertEqual(wl.parse_serials(""), [])

    def test_good(self):
        for t in ("4103305000", "4103305000, 4103513944", "123456,1234567890,111111111111,222222",
                  "ACA0382F, 5D87D76F", "aca0382f", "abcdef,ABCDEF1"):
            self.assertIsNone(wl.validate_serials(t), t)

    def test_bad(self):
        for t, word in (("", "at least one"), (" , ", "at least one"), ("41033-bc00", "letters or digits"),
                        ("4103305000, x", "letters or digits"), ("ACA 0382F!", "letters or digits"),
                        ("ACA0382F, aca0382f", "duplicate"), ("12345", "6 to 12"), ("1234567890123", "6 to 12"),
                        ("4103305000, 4103305000", "duplicate"),
                        ("111111, 222222, 333333, 444444, 555555", "at most 4")):
            err = wl.validate_serials(t)
            self.assertIsNotNone(err, t)
            self.assertIn(word, err)

    def test_case_is_kept_duplicates_ignore_case(self):
        self.assertEqual(wl.parse_serials("ACA0382F, 5d87d76f"), ["ACA0382F", "5d87d76f"])
        self.assertIn("duplicate", wl.validate_serials("5D87D76F, ACA0382F, 5d87d76f"))
        self.assertIsNone(wl.validate_serials("ACA0382F, ACA0382G"))

    def test_defaults_and_prefix(self):
        self.assertEqual(wl.DEFAULTS["serial"], "ACA0382F")
        self.assertEqual(wl.DEFAULTS["expected_fps"], 30)
        self.assertEqual(wl.DEFAULTS["satellite_node_prefix"], "webcam")
        self.assertEqual(wl.cameras_from_serials(["A1", "B2"]),
                         [{"serial": "A1", "satellite_node": "webcam1"}, {"serial": "B2", "satellite_node": "webcam2"}])
        self.assertEqual(wl.cameras_from_serials(["A1", "B2"], "thorcam")[1]["satellite_node"], "thorcam2")
        self.assertEqual(wl.camera_list({})[0]["satellite_node"], "webcam1")
        self.assertEqual(wl.camera_list({"satellite_node_prefix": "thorcam", "serial": "4103305000"}),
                         [{"serial": "4103305000", "satellite_node": "thorcam1"}])
        self.assertEqual(wl.camera_list({"satellite_node_prefix": "thorcam", "cameras": [{"serial": "1"}, {"serial": "2"}]})[1]
                         ["satellite_node"], "thorcam2")
        cur = wl.normalize_settings({"satellite_node_prefix": "thorcam", "serial": "4103305000"})
        u = wl.settings_updates(cur, "cable", cur["satellite_address_cable"], "", cur["output_dir"],
                                serials=["4103305000", "4103513944"])
        self.assertEqual([c["satellite_node"] for c in u["cameras"]], ["thorcam1", "thorcam2"])

    def test_receiver_accepts_letter_serials(self):
        import receiver_service as rs
        svc = rs.ReceiverService(None, cameras=["ACA0382F", "5d87d76f"])
        self.assertEqual([c["tag"] for c in svc.cameras], ["satACA0382F", "sat5d87d76f"])

    def test_updates_only_when_changed(self):
        cur = wl.normalize_settings({"serial": "4103305000"})
        args = (cur, "cable", cur["satellite_address_cable"], "", cur["output_dir"])
        self.assertEqual(wl.settings_updates(*args, serials=["4103305000"]), {})
        self.assertEqual(wl.settings_updates(*args), {})
        u = wl.settings_updates(*args, serials=["4103305000", "4103513944"])
        self.assertEqual(u["cameras"], [{"serial": "4103305000", "satellite_node": "webcam1"},
                                        {"serial": "4103513944", "satellite_node": "webcam2"}])
        self.assertEqual(u["serial"], "4103305000")
        u = wl.settings_updates(*args, serials=["4103513944"])
        self.assertEqual((u["serial"], len(u["cameras"])), ("4103513944", 1))

    def test_restart_plan_cameras_changed(self):
        p = wl.restart_plan("1.2.3.4", "1.2.3.4", True, cameras_changed=True)
        self.assertEqual(p, {"address_changed": False, "regenerate_config": True,
                             "restart_receiver": True, "warn_not_started_here": False})
        p = wl.restart_plan("1.2.3.4", "1.2.3.4", False, True, cameras_changed=True)
        self.assertEqual((p["regenerate_config"], p["restart_receiver"], p["warn_not_started_here"]), (True, False, True))
        p = wl.restart_plan("1.2.3.4", "1.2.3.4", False, False, cameras_changed=True)
        self.assertEqual((p["restart_receiver"], p["warn_not_started_here"]), (False, False))


class StatusNetworkTests(unittest.TestCase):
    def test_network_in_status_line(self):
        clock = {"ok": True, "reachable": True, "label": "router", "uncertainty_ms": 1.0, "age_s": 1}
        _, txt = wl.decide_status({"receiver_connected": True, "clock": clock, "network": "cable"})
        self.assertIn("network: cable", txt)
        _, txt = wl.decide_status({"receiver_connected": True, "clock": clock, "network": "router"})
        self.assertIn("network: router", txt)


class FakeControl:
    connected = True

    def __init__(self, *a):
        self.closed = 0

    def close(self):
        self.closed += 1

    def get_node(self, name):
        return None


class ControllerApplyTests(unittest.TestCase):
    def make(self, **over):
        import satellite_window as sw
        s = wl.normalize_settings({"preview_max_fps": 0, "receiver_address": "localhost:59999",
                                   "start_clock_server": False, **over})
        svc = SimpleNamespace(clock_log_url=wl.clock_log_url(s))
        ctrl = sw.Controller(s, make_control=FakeControl, make_service=lambda: svc)
        ctrl.settings_path = Path(tempfile.mkdtemp()) / "w.json"
        return sw, ctrl, svc

    def test_cameras_change_rebuilds_recording_service(self):
        # 2026-11-30: after Settings added camera 2, the receiver stored sat_cam1 and sat_cam2 but Stop processed
        # only camera 1, because the recording service kept its old one-camera list.
        import satellite_window as sw
        s = wl.normalize_settings({"preview_max_fps": 0, "receiver_address": "localhost:59999",
                                   "start_clock_server": False, "serial": "4103305000"})
        ctrl = sw.Controller(s, make_control=FakeControl)
        ctrl.settings_path = Path(tempfile.mkdtemp()) / "w.json"
        self.assertEqual([c["node"] for c in ctrl.service.cameras], ["sat_cam1"])
        ctrl.apply_settings({"cameras": wl.cameras_from_serials(["4103305000", "4103513944"]),
                             "serial": "4103305000"})
        self.assertEqual([(c["serial"], c["node"]) for c in ctrl.service.cameras],
                         [("4103305000", "sat_cam1"), ("4103513944", "sat_cam2")])

    def test_output_dir_used_by_next_recording(self):
        sw, ctrl, svc = self.make()
        ctrl.apply_settings({"output_dir": "D:/new"})
        calls = []
        svc.start = lambda out: calls.append(out) or {"ok": True}
        ctrl.start_recording()
        for _ in range(100):
            if calls:
                break
            time.sleep(0.01)
        self.assertEqual(calls, ["D:/new"])

    def test_stop_syncs_with_the_status_line_label(self):
        # 2026-11-30: Stop failed "clock log lists 2 labels ['cable', 'laptop']" while the status line was synced.
        sw, ctrl, svc = self.make()
        svc.clock_label = None
        ctrl.clock_result = {"ok": True, "label": "cable"}
        ctrl.recording = True
        calls = []
        svc.stop = lambda out: calls.append(out) or {"ok": True}
        ctrl.stop_recording()
        for _ in range(100):
            if calls:
                break
            time.sleep(0.01)
        self.assertEqual(svc.clock_label, "cable")
        self.assertEqual(len(calls), 1)

    def test_address_change_updates_clock_url_and_drops_stale_result(self):
        sw, ctrl, svc = self.make()
        old_gen = ctrl.clock_gen
        ctrl.clock_result = {"ok": True}
        ctrl.q.put(("clock", (old_gen, {"ok": False, "error": "old address"})))
        ctrl.apply_settings({"network": "router", "satellite_address_router": "192.168.0.130",
                             "satellite_address": "192.168.0.130"})
        self.assertEqual(ctrl.clock.base, "http://192.168.0.130:50061/")
        self.assertEqual(svc.clock_log_url, "http://192.168.0.130:50061/")
        self.assertEqual(ctrl.settings["clock_label"], "")
        self.assertIsNone(ctrl.clock_result)
        ctrl._drain(0)
        self.assertIsNone(ctrl.clock_result)   # the old-address result was ignored

    def test_not_started_here_warns_orange_and_no_restart(self):
        sw, ctrl, svc = self.make()
        ctrl.connected = True    # found running
        ctrl.apply_settings({"satellite_address": "192.168.50.99", "satellite_address_cable": "192.168.50.99"})
        self.assertEqual(ctrl.notice, (wl.ORANGE, wl.RESTART_WARNING))
        self.assertFalse(ctrl.restarting)
        self.assertEqual(ctrl.view()["notice"], ctrl.notice)

    def test_started_here_restarts_in_worker_with_new_config(self):
        sw, ctrl, svc = self.make()
        stopped = []
        proc = SimpleNamespace(alive=True, stop=lambda: stopped.append(1), proc="p", t_start=5.0, log_path="x")
        ctrl.recv_svc.proc = proc
        supervised = []
        ctrl._supervise = lambda: supervised.append(ctrl.settings["satellite_address"]) or {"error": None}
        ctrl.apply_settings({"satellite_address": "192.168.50.99", "satellite_address_cable": "192.168.50.99"})
        self.assertTrue(ctrl.restarting)
        self.assertFalse(ctrl.can_change_settings())
        self.assertFalse(ctrl.view()["settings_enabled"])
        for _ in range(200):
            ctrl._drain(0)
            if not ctrl.restarting:
                break
            time.sleep(0.01)
        self.assertFalse(ctrl.restarting)
        self.assertEqual((stopped, supervised, ctrl.control.closed), ([1], ["192.168.50.99"], 1))
        self.assertIsNone(proc.proc)
        self.assertIsNone(ctrl.notice)

    CAMS = [{"serial": "4103305000", "satellite_node": "thorcam1"},
            {"serial": "4103513944", "satellite_node": "thorcam2"}]

    def test_cameras_change_restarts_when_started_here(self):
        sw, ctrl, svc = self.make()
        stopped = []
        proc = SimpleNamespace(alive=True, stop=lambda: stopped.append(1), proc="p", t_start=5.0, log_path="x")
        ctrl.recv_svc.proc = proc
        supervised = []
        ctrl._supervise = lambda: supervised.append(len(wl.camera_list(ctrl.settings))) or {"error": None}
        clock = ctrl.clock
        ctrl.apply_settings({"cameras": self.CAMS, "serial": "4103305000"})
        self.assertTrue(ctrl.restarting)
        self.assertIs(ctrl.clock, clock)   # address unchanged: clock monitor kept
        for _ in range(200):
            ctrl._drain(0)
            if not ctrl.restarting:
                break
            time.sleep(0.01)
        self.assertEqual((stopped, supervised), ([1], [2]))
        self.assertIsNone(ctrl.notice)

    def test_cameras_change_warns_when_not_started_here(self):
        sw, ctrl, svc = self.make()
        ctrl.connected = True
        ctrl.apply_settings({"cameras": self.CAMS, "serial": "4103305000"})
        self.assertEqual(ctrl.notice, (wl.ORANGE, wl.RESTART_WARNING))
        self.assertFalse(ctrl.restarting)

    def test_same_cameras_do_nothing(self):
        sw, ctrl, svc = self.make(serial="4103305000")
        ctrl.connected = True
        ctrl.apply_settings({"cameras": [{"serial": "4103305000", "satellite_node": "webcam1"}]})
        self.assertIsNone(ctrl.notice)
        self.assertFalse(ctrl.restarting)

    def test_unchanged_address_does_nothing_and_settings_disabled_when_busy(self):
        sw, ctrl, svc = self.make()
        ctrl.apply_settings({"output_dir": "D:/x"})
        self.assertFalse(ctrl.restarting)
        self.assertIsNone(ctrl.notice)
        ctrl.busy = "starting"
        self.assertFalse(ctrl.view()["settings_enabled"])
        ctrl.busy, ctrl.recording = None, True
        self.assertFalse(ctrl.can_change_settings())
        ctrl.recording = False
        self.assertTrue(ctrl.can_change_settings())

    def test_save_and_apply_writes_once_then_applies(self):
        sw, ctrl, svc = self.make()
        with mock.patch("window_logic.os.replace", wraps=os.replace) as rep:
            u = sw.save_and_apply(ctrl, {"network": "router", "address_cable": "192.168.50.10",
                                         "address_router": "192.168.0.130", "output_dir": "D:/r"})
        self.assertEqual(rep.call_count, 1)
        self.assertEqual(json.loads(ctrl.settings_path.read_text())["satellite_address"], "192.168.0.130")
        self.assertEqual((ctrl.settings["output_dir"], ctrl.settings["network"]), ("D:/r", "router"))
        self.assertEqual(u["output_dir"], "D:/r")


if __name__ == "__main__":
    unittest.main()

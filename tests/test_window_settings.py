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

CERT_NAMES = ("ca.pem", "thalamus.internal.pem", "thalamus.internal-key.pem")


def put_certs(folder, names=CERT_NAMES):
    Path(folder).mkdir(parents=True, exist_ok=True)
    for n in names:
        (Path(folder) / n).write_text("not a real certificate")


class CertsLogicTests(unittest.TestCase):
    def test_names_match_receiver_service(self):
        import receiver_service as rs
        self.assertEqual(wl.CERT_FILE_NAMES, tuple(rs.CERT_FILES.values()))

    def test_all_present(self):
        with tempfile.TemporaryDirectory() as d:
            put_certs(d)
            self.assertEqual(wl.missing_certs(d), [])
            self.assertIsNone(wl.certs_problem(d))

    def test_some_missing_message(self):
        with tempfile.TemporaryDirectory() as d:
            put_certs(d, ("thalamus.internal.pem",))
            self.assertEqual(wl.missing_certs(d), ["ca.pem", "thalamus.internal-key.pem"])
            self.assertEqual(wl.certs_problem(d),
                             "Certificates missing in %s: ca.pem, thalamus.internal-key.pem. "
                             "Copy them there, or choose the right folder in Settings." % d)

    def test_folder_not_found_is_different(self):
        with tempfile.TemporaryDirectory() as d:
            gone = os.path.join(d, "certs_renamed")
            self.assertIsNone(wl.missing_certs(gone))
            self.assertIn("folder not found", wl.certs_problem(gone))
            self.assertNotIn("missing in", wl.certs_problem(gone))

    def test_a_folder_named_like_a_file_does_not_count(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "ca.pem").mkdir()
            self.assertIn("ca.pem", wl.missing_certs(d))

    def test_relative_path_is_an_error_empty_is_fine(self):
        self.assertIsNotNone(wl.validate_certs_dir("certs"))
        self.assertIsNone(wl.validate_certs_dir(""))
        self.assertIsNone(wl.validate_certs_dir(str(Path(tempfile.gettempdir()))))

    def test_default_folder_is_stored_as_empty(self):
        self.assertEqual(wl.certs_setting_value(str(wl.DEFAULT_CERTS)), "")
        self.assertEqual(wl.certs_setting_value("  "), "")
        self.assertEqual(wl.certs_setting_value(" /x/certs "), "/x/certs")

    def test_settings_updates_certs_dir(self):
        cur = wl.normalize_settings({})
        args = (cur, "cable", cur["satellite_address_cable"], "", cur["output_dir"])
        self.assertEqual(wl.settings_updates(*args), {})                      # old callers: unchanged
        self.assertEqual(wl.settings_updates(*args, certs_dir=None), {})
        self.assertEqual(wl.settings_updates(*args, certs_dir=str(wl.DEFAULT_CERTS)), {})
        self.assertEqual(wl.settings_updates(*args, certs_dir="/x/certs"), {"certs_dir": "/x/certs"})
        cur2 = dict(cur, certs_dir="/x/certs")
        self.assertEqual(wl.settings_updates(cur2, "cable", cur["satellite_address_cable"], "", cur["output_dir"],
                                             certs_dir=str(wl.DEFAULT_CERTS)), {"certs_dir": ""})
        self.assertEqual(wl.settings_updates(cur2, "cable", cur["satellite_address_cable"], "", cur["output_dir"],
                                             certs_dir="/x/certs"), {})

    def test_restart_plan_certs_changed(self):
        p = wl.restart_plan("a", "a", True, certs_changed=True)
        self.assertEqual((p["address_changed"], p["restart_receiver"], p["warn_not_started_here"]), (False, True, False))
        p = wl.restart_plan("a", "a", False, True, certs_changed=True)
        self.assertEqual((p["restart_receiver"], p["warn_not_started_here"]), (False, True))

    def test_only_output_dir_change_plans_nothing(self):
        self.assertFalse(wl.restart_plan("a", "a", True)["regenerate_config"])


class CertsControl:
    """Control that is not connected until connect() runs."""

    def __init__(self, address, certs_dir):
        self.certs_dir, self.is_connected, self.connects, self.closed = Path(certs_dir), False, 0, 0

    @property
    def connected(self):
        return self.is_connected

    def connect(self):
        self.connects += 1
        self.is_connected = True

    def close(self):
        self.closed += 1
        self.is_connected = False

    def get_node(self, name):
        return {"name": name, "Running": True}

    def set_node_property(self, *a):
        pass


class ControllerCertsTests(unittest.TestCase):
    def make(self, certs, **over):
        import satellite_window as sw
        tmp = Path(tempfile.mkdtemp())
        s = wl.normalize_settings({"preview_max_fps": 0, "receiver_address": "localhost:59999",
                                   "start_clock_server": False, "certs_dir": str(certs), **over})
        ctrl = sw.Controller(s, make_control=CertsControl, make_service=lambda: SimpleNamespace(clock_log_url=""))
        ctrl.settings_path = tmp / "w.json"
        self.spawned = []
        up = []

        class FakeProc:
            def __init__(self):
                self.polled = None
            def poll(self):
                return self.polled
            def terminate(self):
                self.polled = 0
            def wait(self, t):
                pass

        def popen(argv, **kw):
            self.spawned.append(list(argv))
            up.append(True)
            return FakeProc()
        proc = ctrl.recv_svc.proc
        proc.popen, proc.before_start, proc.cwd, proc.log_path = popen, None, tmp / "logs", tmp / "logs" / "r.log"
        ctrl.recv_svc.probe = lambda: bool(up) and proc.alive      # the port answers once "started"
        return sw, ctrl

    def test_receiver_not_started_while_certs_are_missing_then_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            certs = Path(d) / "certs"
            put_certs(certs, ("ca.pem",))
            sw, ctrl = self.make(certs)
            res = ctrl._supervise()
            msg = wl.certs_problem(certs)
            self.assertEqual(self.spawned, [])
            self.assertEqual(ctrl.control.connects, 0)
            self.assertEqual(res, {"error": msg})
            self.assertIn("thalamus.internal.pem", msg)
            rows = {r[0]: r for r in ctrl.view()["rows"]}
            self.assertEqual(rows["Receiver"][1:], (wl.RED, msg))
            self.assertEqual(ctrl.view()["level"], wl.RED)
            self.assertIn(msg, ctrl.view()["text"])
            ctrl._supervise()                       # still missing: still not started, no exception
            self.assertEqual(self.spawned, [])
            put_certs(certs)                        # the files come back
            ctrl._supervise()
            self.assertEqual(len(self.spawned), 1)
            self.assertEqual(self.spawned[0][self.spawned[0].index("--ca") + 1], str(certs / "ca.pem"))
            ctrl._supervise()                       # now it answers: connects
            self.assertEqual(ctrl.control.connects, 1)
            self.assertNotEqual(dict((r[0], r[1]) for r in ctrl.view()["rows"])["Receiver"], wl.RED)

    def test_folder_not_found_message_in_the_row(self):
        with tempfile.TemporaryDirectory() as d:
            sw, ctrl = self.make(Path(d) / "renamed")
            ctrl._supervise()
            self.assertEqual(self.spawned, [])
            row = [r for r in ctrl.view()["rows"] if r[0] == "Receiver"][0]
            self.assertEqual(row[1], wl.RED)
            self.assertIn("folder not found", row[2])

    def test_changing_certs_changes_argv_and_restarts(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = Path(d) / "old", Path(d) / "new"
            put_certs(old)
            put_certs(new)
            sw, ctrl = self.make(old)
            ctrl._supervise()
            ctrl._supervise()
            self.assertEqual((len(self.spawned), ctrl.control.connects), (1, 1))
            ctrl.connected = True
            first = ctrl.recv_svc.proc.proc
            ctrl.apply_settings({"certs_dir": str(new)})
            self.assertEqual(ctrl.control.certs_dir, new)
            self.assertEqual(ctrl.recv_svc.proc.argv[ctrl.recv_svc.proc.argv.index("--cert") + 1],
                             str(new / "thalamus.internal.pem"))
            self.assertTrue(ctrl.restarting)
            for _ in range(300):
                ctrl._drain(0)
                if not ctrl.restarting:
                    break
                time.sleep(0.01)
            self.assertFalse(ctrl.restarting)
            self.assertEqual(first.polled, 0)                      # the old receiver was stopped
            self.assertEqual(len(self.spawned), 2)                 # and started again
            self.assertEqual(self.spawned[1][self.spawned[1].index("--ca") + 1], str(new / "ca.pem"))
            self.assertGreaterEqual(ctrl.control.closed, 1)

    def test_changing_certs_to_a_bad_folder_restarts_but_does_not_start(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path(d) / "old"
            put_certs(old)
            sw, ctrl = self.make(old)
            ctrl._supervise()
            ctrl.apply_settings({"certs_dir": str(Path(d) / "nope")})
            for _ in range(300):
                ctrl._drain(0)
                if not ctrl.restarting:
                    break
                time.sleep(0.01)
            self.assertEqual(len(self.spawned), 1)
            self.assertIn("folder not found", ctrl.receiver_error)

    def test_certs_change_with_receiver_not_started_here_gives_notice(self):
        with tempfile.TemporaryDirectory() as d:
            sw, ctrl = self.make(Path(d) / "a")
            ctrl.connected = True                       # something else answers
            ctrl.apply_settings({"certs_dir": str(Path(d) / "b")})
            self.assertEqual(ctrl.notice, (wl.ORANGE, wl.RESTART_WARNING))
            self.assertFalse(ctrl.restarting)
            self.assertEqual(ctrl.control.certs_dir, Path(d) / "b")

    def test_recordings_folder_change_does_not_restart_or_touch_argv(self):
        with tempfile.TemporaryDirectory() as d:
            put_certs(Path(d) / "c")
            sw, ctrl = self.make(Path(d) / "c")
            ctrl._supervise()
            argv = list(ctrl.recv_svc.proc.argv)
            ctrl.apply_settings({"output_dir": "D:/new"})
            self.assertFalse(ctrl.restarting)
            self.assertIsNone(ctrl.notice)
            self.assertEqual(ctrl.recv_svc.proc.argv, argv)

    def test_connected_control_is_not_blocked_by_a_missing_folder(self):
        with tempfile.TemporaryDirectory() as d:
            sw, ctrl = self.make(Path(d) / "gone")
            ctrl.control.is_connected = True
            ctrl.recv_svc.probe = lambda: True
            ctrl._supervise()
            self.assertEqual(ctrl.service_states["receiver"]["state"], "found")

    def test_save_and_apply_passes_certs_dir(self):
        with tempfile.TemporaryDirectory() as d:
            put_certs(Path(d) / "n")
            sw, ctrl = self.make(Path(d) / "n")
            vals = {"network": "cable", "address_cable": ctrl.settings["satellite_address_cable"],
                    "address_router": "", "output_dir": ctrl.settings["output_dir"], "certs_dir": str(wl.DEFAULT_CERTS)}
            ctrl.recv_svc.proc.proc = None
            updates = sw.save_and_apply(ctrl, vals)
            self.assertEqual(updates, {"certs_dir": ""})
            self.assertEqual(json.loads(ctrl.settings_path.read_text())["certs_dir"], "")
            self.assertEqual(ctrl.control.certs_dir, wl.DEFAULT_CERTS)



class CertsDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PyQt6 import QtWidgets
        except ImportError:
            raise unittest.SkipTest("PyQt6 not installed")
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def dialog(self, **over):
        import satellite_window as sw
        from PyQt6 import QtWidgets
        s = wl.normalize_settings({"output_dir": tempfile.gettempdir(), **over})
        try:
            import thalamus.qt  # noqa: F401
            d = sw.build_settings_dialog(s)
        except ImportError:   # no Thalamus here: an empty thalamus.qt makes the dialog fall back to PyQt6
            import types
            stub = types.ModuleType("thalamus.qt")
            with mock.patch.dict(sys.modules, {"thalamus": types.ModuleType("thalamus"), "thalamus.qt": stub}):
                d = sw.build_settings_dialog(s)
        ok = d.buttons.button(QtWidgets.QDialogButtonBox.StandardButton.Ok)
        return d, ok

    def test_shows_effective_default_and_warns_without_blocking_ok(self):
        with tempfile.TemporaryDirectory() as dd:
            put_certs(dd, ("ca.pem",))
            d, ok = self.dialog(certs_dir=dd)
            self.assertEqual(d.certs.text(), dd)
            self.assertIn("thalamus.internal.pem", d.certs_warning.text())
            self.assertIn("e08a00", d.certs_warning.styleSheet())
            self.assertTrue(ok.isEnabled())
            self.assertEqual(d.error.text(), "")
            put_certs(dd)
            d.certs.setText(dd + "/")           # typing again re-checks
            d.certs.setText(dd)
            self.assertEqual(d.certs_warning.text(), "")
            self.assertEqual(d.values()["certs_dir"], dd)
        d, _ = self.dialog()
        self.assertEqual(d.certs.text(), str(wl.DEFAULT_CERTS))

    def test_relative_path_is_an_error_and_disables_ok(self):
        d, ok = self.dialog()
        d.certs.setText("certs")
        self.assertFalse(ok.isEnabled())
        self.assertIn("Certificates folder", d.error.text())
        d.certs.setText("")                    # empty = default folder
        self.assertTrue(ok.isEnabled())


if __name__ == "__main__":
    unittest.main()

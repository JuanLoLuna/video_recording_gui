"""Pure logic of the heartbeat strip / settings file (no Qt) and a light offscreen MainWindow check."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fake_spinnaker import install_pyspin_stub  # noqa: E402

install_pyspin_stub()   # gui.main imports PySpin through backend.camera_control

from backend.heartbeat_process import HeartbeatSettings, HeartbeatState, StopResult
from backend import heartbeat_status as hs

STATE = HeartbeatState(pid=1234, argv=[], settings={"device": "Dev9", "led_line": "port0/line2",
                       "min_interval_s": 5, "max_interval_s": 6}, out_dir="/x", console_log="/x/c.txt",
                       started_wall_iso="2026-12-01T14:02:11+00:00")
HEADER = {"rec": "header", "sink": {"line": "Dev1/port0/line0"},
          "config": {"min_interval_s": 8.0, "max_interval_s": 12.0}}


class StatusText(unittest.TestCase):
    def test_stopped(self):
        self.assertEqual(hs.status_for(None, None), ("grey", "Heartbeat: stopped"))

    def test_busy(self):
        self.assertEqual(hs.status_for("starting", None), ("orange", "Heartbeat: starting…"))
        self.assertEqual(hs.status_for("stopping", STATE), ("orange", "Heartbeat: stopping…"))

    def test_running_uses_header(self):
        colour, text = hs.status_for(None, STATE, HEADER, "/x/heartbeat_20261201_ab12cd34.jsonl")
        self.assertEqual(colour, "green")
        for part in ("running since", "(pid 1234)", "line Dev1/port0/line0", "8-12 s",
                     "heartbeat_20261201_ab12cd34.jsonl"):
            self.assertIn(part, text)
        self.assertNotIn("Dev9", text)

    def test_running_without_header_marks_unconfirmed(self):
        _, text = hs.status_for(None, STATE, {}, None)
        self.assertIn("Dev9/port0/line2", text)
        self.assertIn("not yet confirmed", text)

    def test_found_earlier(self):
        _, text = hs.status_for(None, STATE, HEADER, None, found_earlier=True)
        self.assertIn("started by an earlier GUI session", text)

    def test_error_is_red_first_line(self):
        colour, text = hs.status_for(None, None, error="boom\nconsole tail")
        self.assertEqual(colour, "red")
        self.assertIn("boom", text)
        self.assertNotIn("console tail", text)

    def test_stop_summary(self):
        self.assertIn("stop record", hs.stop_summary(StopResult(True, stop_record=True)))
        self.assertIn("NO stop record", hs.stop_summary(StopResult(True, stop_record=False, log_path="/l")))
        self.assertEqual(hs.stop_summary(StopResult(False, message="did not exit")), "did not exit")


class SettingsFile(unittest.TestCase):
    def test_round_trip_and_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "s.json"
            self.assertEqual(hs.load_settings(p), HeartbeatSettings())
            s = HeartbeatSettings(script_path="/a/heartbeat.py", device="Dev2", lines_available=2,
                                  line2="port0/line1", min_interval_s=3.0, max_interval_s=4.0, out_dir="/o")
            hs.save_settings(s, p)
            self.assertEqual(hs.load_settings(p), s)

    def test_corrupt_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text("{not json")
            self.assertEqual(hs.load_settings(p), HeartbeatSettings())

    def test_unused_lines_dropped(self):
        s = hs.settings_from_fields({"lines_available": 1, "line2": "a", "line3": "b"})
        self.assertEqual((s.line2, s.line3), ("", ""))
        s = hs.settings_from_fields({"lines_available": 2, "line2": "a", "line3": "b"})
        self.assertEqual((s.line2, s.line3), ("a", ""))


try:
    from PySide6.QtWidgets import QApplication
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class WindowWithHeartbeat(unittest.TestCase):
    def test_found_running_heartbeat_fills_fields_and_is_not_stopped_on_close(self):
        from gui.main import MainWindow
        QApplication.instance() or QApplication([])
        saved = HeartbeatSettings(script_path="/s/heartbeat.py", device="DevZ", min_interval_s=2.0,
                                  max_interval_s=3.0, out_dir="/o").to_dict()
        st = HeartbeatState(pid=4321, argv=[], settings=saved, out_dir="/o", console_log="",
                            started_wall_iso="2026-12-01T14:02:11+00:00")
        ctrl = mock.Mock()
        ctrl.running.return_value = st
        ctrl.log_path.return_value = None
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("gui.main.HeartbeatController", return_value=ctrl), \
                mock.patch("gui.main.load_heartbeat_settings", return_value=HeartbeatSettings()):
            w = MainWindow()
            try:
                self.assertIn("found running", w.heartbeat_label.text())
                self.assertIn("pid 4321", w.heartbeat_label.text())
                self.assertEqual(w.hb_device_edit.text(), "DevZ")
                self.assertEqual(w.hb_min_spin.value(), 2.0)
                self.assertFalse(w.hb_device_edit.isEnabled())
                self.assertEqual(w.heartbeat_button.text(), "Stop heartbeat")
            finally:
                w.close()
            ctrl.stop.assert_not_called()
            ctrl.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()

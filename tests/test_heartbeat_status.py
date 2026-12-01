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


class ErrorInStrip(unittest.TestCase):
    def test_start_error_shows_console_tail_in_the_strip(self):
        err = ("heartbeat exited with code 3 (another heartbeat is already running). Console tail:\n"
               + "\n".join("line %d" % i for i in range(1, 10)))
        color, text = hs.status_for(None, None, error=err)
        self.assertEqual(color, hs.RED)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Heartbeat error: heartbeat exited with code 3 "
                                   "(another heartbeat is already running).")
        self.assertEqual([ln.strip() for ln in lines[1:]], ["line %d" % i for i in range(4, 10)])

    def test_one_line_error_stays_one_line(self):
        self.assertEqual(hs.error_text("could not check the heartbeat: boom"),
                         "Heartbeat error: could not check the heartbeat: boom")
        self.assertEqual(hs.error_text("   "), "Heartbeat error")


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

    def test_error_is_red_with_its_details(self):
        colour, text = hs.status_for(None, None, error="boom\nconsole tail")
        self.assertEqual(colour, "red")
        self.assertEqual(text, "Heartbeat error: boom\n    console tail")

    def test_stop_summary(self):
        self.assertIn("stop record", hs.stop_summary(StopResult(True, stop_record=True)))
        self.assertIn("NO stop record", hs.stop_summary(StopResult(True, stop_record=False, log_path="/l")))
        self.assertEqual(hs.stop_summary(StopResult(False, message="did not exit")), "did not exit")


def summ(**kw):
    from backend.heartbeat_log import HeartbeatLogSummary
    return HeartbeatLogSummary(**kw)


class PulseText(unittest.TestCase):
    def test_green_with_pulses(self):
        c, t = hs.status_for(None, STATE, HEADER, None, summary=summ(pulses=5, seconds_since_last_pulse=3))
        self.assertEqual(c, "green")
        self.assertIn("line Dev1/port0/line0", t)
        self.assertIn("· 5 pulses · last 3 s ago", t)

    def test_errors_orange(self):
        c, t = hs.status_for(None, STATE, HEADER, None, summary=summ(
            pulses=1, seconds_since_last_pulse=3, errors=2, last_error="segment 0: boom"))
        self.assertEqual(c, "orange")
        self.assertIn("2 errors (last: segment 0: boom)", t)

    def test_stale_pulse_orange_threshold(self):
        ok = hs.status_for(None, STATE, HEADER, None, summary=summ(pulses=1, seconds_since_last_pulse=29))
        late = hs.status_for(None, STATE, HEADER, None, summary=summ(pulses=1, seconds_since_last_pulse=30))
        self.assertEqual(ok[0], "green")                  # 2 x 12 + 5 = 29 s
        self.assertEqual(late[0], "orange")
        self.assertIn("no pulse for 30 s", late[1])

    def test_threshold_uses_state_settings_without_header(self):
        c, _ = hs.status_for(None, STATE, {}, None, summary=summ(pulses=1, seconds_since_last_pulse=18))
        self.assertEqual(c, "orange")                     # state max 6 s -> 17 s

    def test_no_pulse_yet_and_line3(self):
        _, t = hs.status_for(None, STATE, HEADER, None, summary=summ())
        self.assertIn("0 pulses · no pulse yet", t)
        c, t = hs.status_for(None, STATE, HEADER, None, summary=summ(pulses=1, seconds_since_last_pulse=1,
                                                                    line3_state="down"))
        self.assertEqual(c, "orange")

    def test_found_earlier_note_stays_last(self):
        _, t = hs.status_for(None, STATE, HEADER, None, found_earlier=True,
                             summary=summ(pulses=2, seconds_since_last_pulse=1))
        self.assertTrue(t.endswith("(found running, started by an earlier GUI session)"))
        self.assertIn("2 pulses", t)

    def test_no_summary_unchanged(self):
        self.assertNotIn("pulse", hs.status_for(None, STATE, HEADER, None)[1])


class SettingsFile(unittest.TestCase):
    def test_clock_path_backward_compatible(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            hs.save_settings(HeartbeatSettings(device="D"), p)           # no clock field requested
            self.assertEqual(hs.load_clock_script_path(p), "")
            hs.save_clock_script_path("C:/x/sleeve-clock.ps1", p)
            self.assertEqual(hs.load_clock_script_path(p), "C:/x/sleeve-clock.ps1")
            self.assertEqual(hs.load_settings(p).device, "D")
            hs.save_settings(HeartbeatSettings(device="E"), p)           # keeps the clock path
            self.assertEqual(hs.load_clock_script_path(p), "C:/x/sleeve-clock.ps1")
            hs.save_settings(HeartbeatSettings(device="E"), p, clock_script_path="")
            self.assertEqual(hs.load_clock_script_path(p), "")
            self.assertEqual(hs.load_clock_script_path(Path(d) / "none.json"), "")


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

    def test_reattach_then_button_stops_instead_of_starting(self):
        from gui.main import MainWindow
        QApplication.instance() or QApplication([])
        st = HeartbeatState(pid=4321, argv=[], settings=HeartbeatSettings(max_interval_s=3.0).to_dict(),
                            out_dir="/o", console_log="", started_wall_iso="2026-12-01T14:02:11+00:00")
        ctrl = mock.Mock()
        ctrl.running.return_value = st
        ctrl.log_path.return_value = None
        with mock.patch("gui.main.HeartbeatController", return_value=ctrl), \
                mock.patch("gui.main.load_heartbeat_settings", return_value=HeartbeatSettings()), \
                mock.patch("gui.main.run_clock_server_status") as clock:
            clock.return_value = __import__("backend.clock_server_status", fromlist=["x"]).ClockServerStatus(
                "orange", "Clock server: up (test)", "tip")
            w = MainWindow()
            try:
                ctrl.start.assert_not_called()
                self.assertEqual(w.heartbeat_button.text(), "Stop heartbeat")
                w.heartbeat_button.click()
                self.assertEqual(w._heartbeat_job_kind, "stopping")
                w._heartbeat_job.result(timeout=5)
                ctrl.stop.assert_called_once()
                ctrl.start.assert_not_called()
                # clock strip: filled from the worker thread's result
                w._clock_job.result(timeout=5)
                w._poll_clock_job()
                self.assertEqual(w.clock_label.text(), "Clock server: up (test)")
                self.assertEqual(w.clock_label.toolTip(), "tip")
            finally:
                w.close()


if __name__ == "__main__":
    unittest.main()

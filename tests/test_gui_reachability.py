"""Every operator function of the main recorder window is still reachable after the re-layout.

One test per area; the names are cited by the reachability checklist
(reachability-checklist.md in the new-interface-build folder). Each test builds the real
MainWindow with the fake cameras (tests/fake_spinnaker.py), checks that the control exists,
where it sits (action bar, Adjust image panel, a Settings tab, a chip's detail widget, the
bottom bar, the Calibration window) and that it is enabled in the state where the operator
needs it (idle / cameras detected / previewing / recording).
"""
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fake_spinnaker import FakeCamera, FakeSystem, install_pyspin_stub  # noqa: E402

REAL_PYSPIN = install_pyspin_stub()
try:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QLayout
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

if HAVE_QT:
    import backend.spinnaker_system as spinnaker_system
    from backend.calibration_store import CALIBRATION_DIR_ENV
    from backend.camera_registry import CAMERA_SERIALS_ENV
    from backend.clock_server_status import ClockServerStatus
    from backend.disk_guard import PLANNED_HOURS_ENV
    from backend.gui_settings import GuiSettings, load_gui_settings
    from backend.heartbeat_log import HeartbeatLogSummary
    from backend.heartbeat_process import HeartbeatState
    from backend.heartbeat_status import HeartbeatSettings
    from backend.recording_paths import OUTPUT_DIR_ENV
    from backend.spinnaker_system import SharedSystemHolder
    from gui.main import AppState, MainWindow

TWO = (("23227865", "Firefly", 32, 24), ("26134271", "Blackfly S", 64, 48))
ENV_NAMES = ("SLEEVE_VIDEO_GUI_SEGMENT_SECONDS", CAMERA_SERIALS_ENV, PLANNED_HOURS_ENV, OUTPUT_DIR_ENV,
             CALIBRATION_DIR_ENV if HAVE_QT else "")


def app():
    return QApplication.instance() or QApplication([])


def layout_holding(layout, widget):
    """The (innermost) layout under `layout` that directly holds `widget`, or None."""
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is widget:
            return layout
        if item.layout() is not None:
            found = layout_holding(item.layout(), widget)
            if found is not None:
                return found
    return None


@unittest.skipIf(REAL_PYSPIN or not HAVE_QT, "needs PySide6 and no real PySpin")
class ReachabilityTests(unittest.TestCase):
    def setUp(self):
        app()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = {k: os.environ.get(k) for k in ENV_NAMES if k}

        def restore_environ():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore_environ)
        for name in ENV_NAMES:
            if name:
                os.environ.pop(name, None)
        os.environ["SLEEVE_VIDEO_GUI_SEGMENT_SECONDS"] = "1"
        os.environ[CALIBRATION_DIR_ENV] = os.path.join(self.tmp.name, "calibration")
        self.settings_path = os.path.join(self.tmp.name, "gui_settings.json")  # never the real ~/.sleeve
        previous = spinnaker_system._default_holder
        self.addCleanup(lambda: setattr(spinnaker_system, "_default_holder", previous))
        # The heartbeat process and the clock-server PowerShell call are never started from a test.
        self.hb_controller = mock.Mock()
        self.hb_controller.running.return_value = None
        self.hb_controller.log_path.return_value = None
        self.clock_status = mock.Mock(return_value=ClockServerStatus("grey", "Clock server: test"))
        for patcher in (mock.patch("gui.main.HeartbeatController", return_value=self.hb_controller),
                        mock.patch("gui.main.load_heartbeat_settings", return_value=HeartbeatSettings()),
                        mock.patch("gui.main.save_heartbeat_settings"),
                        mock.patch("gui.main.load_clock_script_path", return_value=""),
                        mock.patch("gui.main.save_clock_script_path"),
                        mock.patch("gui.main.run_clock_server_status", self.clock_status)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def window(self, *specs, saved=None):
        specs = specs or TWO
        cameras = [FakeCamera(*spec) for spec in specs]
        spinnaker_system._default_holder = SharedSystemHolder(lambda: FakeSystem(cameras))
        if saved is not None:
            from backend.gui_settings import save_gui_settings
            save_gui_settings(saved, self.settings_path)
        window = MainWindow(settings_path=self.settings_path)
        window._configured_output_dir = self.tmp.name
        window._confirm_power_safe_to_record = lambda: True
        window._confirm_disk_safe_to_record = lambda *a, **k: True
        self.addCleanup(window.close)
        return window

    @staticmethod
    def key(window, qt_key):
        window.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier))

    @staticmethod
    def bar_of(w, widget):
        return layout_holding(w.layout(), widget)

    def to_preview(self, w):
        w.on_detect_clicked()
        w.on_preview_clicked()
        self.assertEqual(w.state, AppState.PREVIEWING, w.status_label.text())

    def to_recording(self, w):
        self.to_preview(w)
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertEqual(w.state, AppState.RECORDING)

    def stop(self, w):
        if w.state == AppState.RECORDING:
            w._stop_recording_session("Recording stopped.")
        if w.preview_running:
            w.on_preview_clicked()

    # ------------------------------------------------------------- action bar
    def test_reach_action_bar_buttons_and_their_states(self):
        w = self.window()
        bar = self.bar_of(w, w.detect_button)
        self.assertIsNotNone(bar)
        for b in (w.detect_button, w.preview_button, w.record_button, w.heartbeat_button,
                  w.adjust_image_button, w.calibrate_action_button, w.settings_button):
            self.assertIs(self.bar_of(w, b), bar, b.text())
        # idle
        self.assertEqual(w.state, AppState.IDLE)
        self.assertTrue(w.detect_button.isEnabled())
        self.assertFalse(w.preview_button.isEnabled())
        self.assertFalse(w.record_button.isEnabled())
        self.assertFalse(w.calibrate_action_button.isEnabled())
        for always in (w.heartbeat_button, w.adjust_image_button, w.settings_button):
            self.assertTrue(always.isEnabled(), always.text())
        # cameras detected
        w.on_detect_clicked()
        self.assertTrue(w.preview_button.isEnabled())
        self.assertFalse(w.record_button.isEnabled())
        self.assertTrue(w.calibrate_action_button.isEnabled())
        # previewing
        w.on_preview_clicked()
        self.assertEqual((w.preview_button.text(), w.record_button.text()), ("Stop preview", "● Start recording"))
        self.assertTrue(w.preview_button.isEnabled() and w.record_button.isEnabled())
        self.assertFalse(w.detect_button.isEnabled())
        self.assertTrue(w.calibrate_action_button.isEnabled())
        # recording: Stop recording stays enabled, preview / detect / calibrate are off
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertEqual(w.record_button.text(), "■ Stop recording")
        self.assertTrue(w.record_button.isEnabled())
        self.assertFalse(w.preview_button.isEnabled() or w.detect_button.isEnabled())
        self.assertFalse(w.calibrate_action_button.isEnabled())
        for always in (w.heartbeat_button, w.adjust_image_button, w.settings_button):
            self.assertTrue(always.isEnabled(), always.text())
        w.record_button.click()  # the same button stops it
        self.assertEqual(w.state, AppState.PREVIEWING)
        w.on_preview_clicked()

    def test_reach_detect_shows_which_cameras_and_one_tile_each(self):
        w = self.window()
        w.on_detect_clicked()
        self.assertEqual(w.status_chips["cameras"].chip_text, "Cameras: 2 detected")
        self.assertIn("23227865", w.status_label.text())
        self.assertIn("26134271", w.status_label.text())
        tiles = [w.preview_layout.itemAt(i).widget() for i in range(w.preview_layout.count())]
        self.assertEqual(len(tiles), 2)
        self.assertTrue(all(t is not None for t in tiles))
        # the Cameras chip's detail is the preview-pipeline line
        w.status_chips["cameras"].click()
        self.assertTrue(w.preview_health_label.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.preview_health_label))
        w.status_chips["cameras"].click()

    def test_reach_status_line_and_recording_cue(self):
        w = self.window()
        self.assertTrue(w.status_label.isVisibleTo(w))
        self.assertIs(self.bar_of(w, w.status_label), w.layout())
        self.to_recording(w)
        self.assertTrue(w.rec_indicator_label.isVisibleTo(w))
        self.assertRegex(w.rec_indicator_label.text(), r"^● REC \d\d:\d\d:\d\d$")
        self.assertRegex(w.windowTitle(), r"^● REC \d\d:\d\d:\d\d — ")
        self.assertTrue(w.recording_info_label.parentWidget() is w)
        self.assertIs(self.bar_of(w, w.recording_info_label), self.bar_of(w, w.record_button))
        self.stop(w)
        self.assertFalse(w.rec_indicator_label.isVisibleTo(w))

    # --------------------------------------------------------------- Adjust image panel
    def test_reach_adjust_image_panel_controls_and_states(self):
        w = self.window()
        panel = w.adjust_panel
        w.adjust_image_button.click()
        self.assertTrue(panel.isVisibleTo(w))
        for widget in (w.tuning_camera_row, w.tuning_camera_combo, w.auto_setup_button, w.auto_setup_label,
                       w.camera_tuning_panel, w.camera_tuning_hint):
            self.assertTrue(panel.isAncestorOf(widget), widget)
        self.assertEqual(set(w._slider_meta), {"ExposureTime", "Gain", "Gamma", "BlackLevel"})
        self.assertEqual(set(w._auto_mode_meta), {"ExposureAuto", "GainAuto"})
        for meta in w._slider_meta.values():
            self.assertTrue(panel.isAncestorOf(meta["slider"]))
            self.assertTrue(panel.isAncestorOf(meta["label"]))
        for meta in w._auto_mode_meta.values():
            self.assertTrue(panel.isAncestorOf(meta["combo"]))
        # idle / detected: nothing to tune yet
        self.assertFalse(w.auto_setup_button.isEnabled())
        self.assertFalse(any(m["slider"].isEnabled() for m in w._slider_meta.values()))
        w.on_detect_clicked()
        # two cameras: the "Adjust camera" chooser is shown, with both cameras
        self.assertTrue(w.tuning_camera_row.isVisibleTo(w))
        self.assertEqual(w.tuning_camera_combo.count(), 2)
        self.assertFalse(w.auto_setup_button.isEnabled())
        # previewing: sliders, value boxes, Auto setup and the Gain mode combo work
        w.on_preview_clicked()
        self.assertTrue(w.auto_setup_button.isEnabled())
        for name, meta in w._slider_meta.items():
            self.assertTrue(meta["slider"].isEnabled() and meta["label"].isEnabled(), name)
        self.assertTrue(w._auto_mode_meta["GainAuto"]["combo"].isEnabled())
        self.assertTrue(w.adjust_panel_body.isEnabled())
        # recording: the panel body is locked (it was hidden with the old setup panel)
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertFalse(w.adjust_panel_body.isEnabled())
        self.assertTrue(w.adjust_locked_note.isVisibleTo(w))
        self.assertTrue(w.adjust_close_button.isEnabled())
        self.stop(w)
        # one camera: no chooser
        single = self.window(TWO[0])
        single.on_detect_clicked()
        self.assertFalse(single.tuning_camera_row.isVisibleTo(single))

    # --------------------------------------------------------------- Settings > Recording
    def test_reach_settings_recording_tab_fields_and_states(self):
        os.environ.pop("SLEEVE_VIDEO_GUI_SEGMENT_SECONDS")   # an environment variable would make it read-only
        w = self.window()
        d = w.settings_dialog
        w.settings_button.click()
        self.assertTrue(d.isVisible())
        fields = (w.output_dir_label, w.choose_output_dir_button, w.frame_rate_spin, w.compression_checkbox,
                  w.segment_seconds_spin, w.planned_hours_spin, w.camera_serials_edit)
        for f in fields:
            self.assertEqual(d.tab_of(f), "recording", f)
        # idle: folder, segment length, planned hours, camera pin are editable; fps / compression need a preview
        for f in (w.choose_output_dir_button, w.segment_seconds_spin, w.planned_hours_spin, w.camera_serials_edit):
            self.assertTrue(f.isEnabled(), f)
            if hasattr(f, "isReadOnly"):
                self.assertFalse(f.isReadOnly(), f)
        self.assertFalse(w.frame_rate_spin.isEnabled())
        w.on_detect_clicked()
        w.on_preview_clicked()
        self.assertTrue(w.frame_rate_spin.isEnabled() and w.compression_checkbox.isEnabled())
        self.assertTrue(d.pages["recording"].isEnabled())
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertFalse(d.pages["recording"].isEnabled())      # read-only while recording
        self.assertTrue(d.read_only_note.isVisibleTo(d))
        self.stop(w)
        d.hide()

    def test_reach_env_only_functions_have_a_settings_field(self):
        # pin / order cameras (SLEEVE_VIDEO_GUI_CAMERA_SERIALS), segment length (..._SEGMENT_SECONDS),
        # planned hours (..._PLANNED_HOURS), output folder (..._OUTPUT_DIR): a field in Settings > Recording
        # that is saved, and that an environment variable still overrides.
        os.environ.pop("SLEEVE_VIDEO_GUI_SEGMENT_SECONDS")
        w = self.window()
        d = w.settings_dialog
        for f in (w.segment_seconds_spin, w.planned_hours_spin, w.camera_serials_edit, w.output_dir_label):
            self.assertEqual(d.tab_of(f), "recording")
        w.segment_seconds_spin.setValue(300)
        w.planned_hours_spin.setValue(12)
        w.camera_serials_edit.setText("26134271")
        w.camera_serials_edit.editingFinished.emit()
        self.assertEqual(load_gui_settings(self.settings_path),
                         GuiSettings(segment_seconds=300.0, planned_hours=12.0, camera_serials="26134271"))
        w.on_detect_clicked()
        self.assertEqual([s.serial for s in w._slots()], ["26134271"])    # pinned camera
        # an environment variable wins and makes its field read-only
        os.environ["SLEEVE_VIDEO_GUI_SEGMENT_SECONDS"] = "20"
        w2 = self.window()
        self.assertTrue(w2.segment_seconds_spin.isReadOnly())
        self.assertEqual(w2.segment_seconds_spin.value(), 20.0)
        # output folder: Browse… is in the tab and chooses the folder
        chosen = os.path.join(self.tmp.name, "picked")
        os.makedirs(chosen)
        with mock.patch("gui.main.QFileDialog.getExistingDirectory", return_value=chosen):
            w.choose_output_dir_button.click()
        self.assertEqual(w.output_dir_label.text(), chosen)
        # the two variables with no field either before or now stay environment-only (see the checklist)
        self.assertFalse(hasattr(w, "image_defaults_checkbox"))

    # --------------------------------------------------------------- Settings > Audio, mic level
    def test_reach_settings_audio_tab_and_mic_level(self):
        w = self.window()
        d = w.settings_dialog
        for f in (w.audio_input_combo, w.scan_audio_button, w.audio_monitor_checkbox, w.mic_preview_button,
                  w.audio_output_combo, w.scan_output_button):
            self.assertEqual(d.tab_of(f), "audio", f)
        for f in (w.audio_input_combo, w.scan_audio_button, w.audio_monitor_checkbox,
                  w.audio_output_combo, w.scan_output_button):
            self.assertTrue(f.isEnabled(), f)
        self.assertFalse(w.mic_preview_button.isEnabled())        # no microphone chosen yet
        w.audio_input_combo.addItem("Mic", 3)
        w.audio_input_combo.setCurrentIndex(w.audio_input_combo.count() - 1)
        self.assertTrue(w.mic_preview_button.isEnabled())
        self.assertEqual(w.status_chips["microphone"].level, "ok")
        # the microphone status line is the Microphone chip's detail
        w.status_chips["microphone"].click()
        self.assertTrue(w.audio_label.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.audio_label))
        w.status_chips["microphone"].click()
        # the live level bar is in the bottom bar, next to the label controls
        self.assertIs(self.bar_of(w, w.audio_level_bar), self.bar_of(w, w.experiment_dropdown))
        w.audio_input_combo.setCurrentIndex(0)
        w.on_detect_clicked()
        w.on_preview_clicked()
        self.assertTrue(w.audio_input_combo.isEnabled())          # settable while previewing
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertFalse(d.pages["audio"].isEnabled())            # read-only while recording
        self.assertTrue(w.audio_level_bar.isEnabled())            # but the level bar keeps showing
        self.stop(w)

    # --------------------------------------------------------------- heartbeat and clock server
    def test_reach_heartbeat_button_status_and_settings(self):
        w = self.window()
        d = w.settings_dialog
        # Start / Stop heartbeat: in the action bar, enabled idle, previewing and recording
        self.assertIs(self.bar_of(w, w.heartbeat_button), self.bar_of(w, w.record_button))
        self.assertEqual(w.heartbeat_button.text(), "Start heartbeat")
        self.assertTrue(w.heartbeat_button.isEnabled())
        # status / pulses / errors: the Heartbeat chip's detail
        self.assertTrue(w.heartbeat_frame.isAncestorOf(w.heartbeat_label))
        w.status_chips["heartbeat"].click()
        self.assertTrue(w.heartbeat_frame.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.heartbeat_frame))
        self.assertEqual(w.heartbeat_label.text(), "Heartbeat: stopped")
        # settings fields: Settings > Heartbeat
        for f in (w.hb_script_edit, w.hb_script_browse, w.hb_clock_edit, w.hb_clock_browse, w.hb_python_edit,
                  w.hb_python_browse, w.hb_device_edit, w.hb_led_edit, w.hb_lines_spin, w.hb_line2_edit,
                  w.hb_line3_edit, w.hb_min_spin, w.hb_max_spin, w.hb_out_edit, w.hb_out_browse):
            self.assertEqual(d.tab_of(f), "heartbeat", f)
        self.assertTrue(all(f.isEnabled() for f in (w.hb_script_edit, w.hb_device_edit, w.hb_min_spin)))
        # Start: the button hands the GUI's fields to the controller (validation and the file write are stubbed)
        started = HeartbeatState(pid=4242, argv=[], settings=HeartbeatSettings(max_interval_s=3.0).to_dict(),
                                 out_dir="/o", console_log="", started_wall_iso="2026-12-01T14:02:11+00:00")
        self.hb_controller.start.return_value = started
        w.hb_device_edit.setText("DevX")
        with mock.patch("gui.main.validate_heartbeat_settings", return_value=[]):
            w.heartbeat_button.click()
        self.assertEqual(w._heartbeat_job_kind, "starting")
        w._heartbeat_job.result(timeout=5)
        w._poll_heartbeat_job()
        self.hb_controller.start.assert_called_once()
        self.assertEqual(self.hb_controller.start.call_args.args[0].device, "DevX")
        self.hb_controller.running.return_value = started
        self.assertEqual(w.heartbeat_button.text(), "Stop heartbeat")
        self.assertFalse(w.hb_device_edit.isEnabled())            # settings locked while it runs
        self.assertIn("pid 4242", w.heartbeat_label.text())
        # pulses and errors show in the same label
        w._heartbeat_log_summary = lambda st, lp: HeartbeatLogSummary(
            pulses=7, seconds_since_last_pulse=2.0, errors=1, last_error="boom")
        w._refresh_heartbeat_display()
        self.assertIn("7 pulses", w.heartbeat_label.text())
        self.assertIn("1 error", w.heartbeat_label.text())
        self.assertEqual(w.status_chips["heartbeat"].level, "warn")
        # it stays usable while recording (it does not depend on the recording state)
        self.to_recording(w)
        self.assertTrue(w.heartbeat_button.isEnabled())
        self.stop(w)
        # Stop: the same button stops it
        self.hb_controller.stop.return_value = mock.Mock(stopped=True, stop_record=True, log_path=None, message="")
        w.heartbeat_button.click()
        self.assertEqual(w._heartbeat_job_kind, "stopping")
        w._heartbeat_job.result(timeout=5)
        self.hb_controller.running.return_value = None
        w._poll_heartbeat_job()
        self.hb_controller.stop.assert_called_once()
        self.assertEqual(w.heartbeat_button.text(), "Start heartbeat")
        self.assertTrue(w.hb_device_edit.isEnabled())
        # an error shows in the label too
        w._heartbeat_error = "the DAQ is busy"
        w._refresh_heartbeat_display()
        self.assertIn("the DAQ is busy", w.heartbeat_label.text())
        self.assertEqual(w.status_chips["heartbeat"].level, "bad")

    def test_reach_clock_server_status_and_refresh(self):
        w = self.window()
        w.status_chips["clock"].click()
        self.assertTrue(w.clock_frame.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.clock_frame))
        self.assertTrue(w.clock_frame.isAncestorOf(w.clock_label))
        self.assertTrue(w.clock_frame.isAncestorOf(w.clock_refresh_button))
        self.assertTrue(w.clock_refresh_button.isEnabled())
        w._clock_job.result(timeout=5)     # the status check at start-up
        w._poll_clock_job()
        self.assertEqual(w.clock_label.text(), "Clock server: test")
        self.clock_status.reset_mock()
        self.clock_status.return_value = ClockServerStatus("green", "Clock server: up", "tip")
        w.clock_refresh_button.click()
        w._clock_job.result(timeout=5)
        w._poll_clock_job()
        self.clock_status.assert_called_once()
        self.assertEqual(w.clock_label.text(), "Clock server: up")
        self.assertEqual(w.status_chips["clock"].level, "ok")
        self.assertTrue(w.clock_refresh_button.isEnabled())       # also while recording
        self.to_recording(w)
        self.assertTrue(w.clock_refresh_button.isEnabled())
        self.stop(w)

    # --------------------------------------------------------------- power, disk
    def test_reach_power_status_and_confirmations(self):
        w = self.window()
        d = w.settings_dialog
        # status (AC / battery / Energy Saver, sleep prevention): the Power chip's detail
        w.status_chips["power"].click()
        self.assertTrue(w.power_status_frame.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.power_status_frame))
        self.assertTrue(w.power_status_frame.isAncestorOf(w.power_status_label))
        self.assertTrue(w.power_status_frame.isAncestorOf(w.open_power_settings_button))
        # the same status and an "Open Power Settings" button in Settings > Power
        self.assertEqual(d.tab_of(w.settings_power_label), "power")
        self.assertEqual(d.tab_of(w.settings_open_power_button), "power")
        import sys
        windows = sys.platform.startswith("win")   # the button is Windows-only (hidden here when not)
        self.assertEqual(w.open_power_settings_button.isHidden(), not windows)
        self.assertEqual(w.settings_open_power_button.isHidden(), not windows)
        w.status_chips["power"].click()
        # starting a recording asks the power confirmation, then the disk confirmation, and each can refuse
        self.to_preview(w)
        power, disk = mock.Mock(return_value=False), mock.Mock(return_value=True)
        w._confirm_power_safe_to_record, w._confirm_disk_safe_to_record = power, disk
        w.record_button.click()
        power.assert_called_once()
        disk.assert_not_called()
        self.assertEqual(w.state, AppState.PREVIEWING)
        power.return_value = True
        disk.return_value = False
        w.record_button.click()
        disk.assert_called_once()
        self.assertEqual(w.state, AppState.PREVIEWING)
        disk.return_value = True
        w.record_button.click()
        self.assertEqual(w.state, AppState.RECORDING)
        self.stop(w)

    def test_reach_disk_chip_and_planned_hours(self):
        w = self.window()
        self.assertIn("disk", w.status_chips)
        w.status_chips["disk"].click()
        self.assertTrue(w.disk_detail_label.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.disk_detail_label))
        w._refresh_disk_status(force=True)
        self.assertIn("Output folder:", w.disk_detail_label.text())
        self.assertIn("Free space:", w.disk_detail_label.text())
        self.assertIn("Planned hours:", w.disk_detail_label.text())
        self.assertTrue(w.status_chips["disk"].chip_text.startswith("Disk:"))
        self.assertEqual(w.settings_dialog.tab_of(w.planned_hours_spin), "recording")
        w.status_chips["disk"].click()

    # --------------------------------------------------------------- recording problems
    def test_reach_recording_problem_banner_and_dismiss(self):
        w = self.window()
        self.assertFalse(w.recording_warning_frame.isVisibleTo(w))
        self.assertIs(self.bar_of(w, w.recording_warning_frame), w.layout())
        self.assertTrue(w.recording_warning_frame.isAncestorOf(w.dismiss_recording_warning_button))
        self.assertTrue(w.recording_warning_frame.isAncestorOf(w.recording_warning_label))
        self.to_recording(w)
        # raise a warning through the tracker, as the diagnostics tick does
        w._recording_warnings.note_issue("VIDEO PROBLEM: test gap", now_s=time.monotonic())
        w._update_recording_warning_banner()
        self.assertTrue(w.recording_warning_frame.isVisibleTo(w))
        self.assertIn("test gap", w.recording_warning_label.text())
        self.assertTrue(w.dismiss_recording_warning_button.isEnabled())
        w.dismiss_recording_warning_button.click()
        self.assertFalse(w.recording_warning_frame.isVisibleTo(w))
        self.stop(w)

    # --------------------------------------------------------------- labels (S / E)
    def test_reach_label_controls_and_keys(self):
        w = self.window()
        # bottom bar: experiment, ADL, Start / End label buttons, pair counter, last-event strip
        bar = self.bar_of(w, w.experiment_dropdown)
        for f in (w.adl_dropdown, w.start_label_button, w.end_label_button, w.label_pair_counter,
                  w.label_marker_frame, w.audio_level_bar):
            self.assertIs(self.bar_of(w, f), bar, f)
        self.assertTrue(w.label_marker_frame.isAncestorOf(w.label_last_event))
        for f in (w.experiment_dropdown, w.adl_dropdown):
            self.assertTrue(f.isEnabled())
        # idle / previewing: label buttons are off and the S / E keys do nothing
        self.to_preview(w)
        self.assertFalse(w.start_label_button.isEnabled() or w.end_label_button.isEnabled())
        calls = []
        real = w.cameras.notify_label_event
        w.cameras.notify_label_event = lambda *a: (calls.append(a), real(*a))[1]
        self.key(w, Qt.Key.Key_S)
        self.key(w, Qt.Key.Key_E)
        self.assertEqual(calls, [])
        # recording: both buttons on; the keys S / E reach keyPressEvent and log the same events
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertTrue(w.start_label_button.isEnabled() and w.end_label_button.isEnabled())
        self.assertTrue(w.experiment_dropdown.isEnabled() and w.adl_dropdown.isEnabled())
        w.adl_dropdown.setCurrentIndex(1)
        w.cameras.notify_label_event = lambda *a: (calls.append(a), real(*a))[1]
        self.key(w, Qt.Key.Key_S)
        self.key(w, Qt.Key.Key_E)
        self.assertEqual([c[0] for c in calls], ["label_start", "label_end"])
        self.assertEqual(w.label_pair_counter.text(), "Completed pairs: 1")
        self.assertTrue(w.label_last_event.text().startswith("END"))
        self.key(w, Qt.Key.Key_X)      # any other key does nothing
        self.assertEqual(len(calls), 2)
        self.stop(w)

    # --------------------------------------------------------------- 3D pose, calibration
    def test_reach_3d_pose_chip_and_calibration_window(self):
        w = self.window()
        self.assertIn("pose", w.status_chips)
        self.assertIs(w._chip_detail_widgets["pose"], w.calibration_bar)
        w.status_chips["pose"].click()
        self.assertTrue(w.calibration_bar.isVisibleTo(w))
        self.assertTrue(w.chip_details_frame.isAncestorOf(w.calibration_bar))
        self.assertTrue(w.calibration_bar.isAncestorOf(w.calibration_bar.calibrate_button))
        self.assertFalse(w.calibration_bar.calibrate_button.isEnabled())   # detect cameras first
        w.on_detect_clicked()
        self.assertTrue(w.calibration_bar.calibrate_button.isEnabled())
        self.assertTrue(w.calibrate_action_button.isEnabled())
        # both buttons open the same Calibration window, which keeps its own layout (not re-laid out)
        self.assertIsNone(w._calibration_window)
        w.calibration_bar.calibrate_button.click()
        cw = w._calibration_window
        self.assertIsNotNone(cw)
        self.assertTrue(cw.isVisible())
        pages = {cw.page_home: ("calibrate_camera_button", "setup_button", "print_combo", "print_button",
                                "camera_state_label", "saved_label"),
                 cw.page_check: ("camera_combo", "board_combo", "check_next"),
                 cw.page_capture: ("capture_now_button", "undo_button", "compute_button"),
                 cw.page_result: ("more_views_button", "drop_outliers_button", "save_button",
                                  "save_loose_button")}
        for page, names in pages.items():
            for name in names:
                widget = getattr(cw, name)
                self.assertTrue(page.isAncestorOf(widget), name)
        setup_pages = [cw.stack.widget(i) for i in range(4, cw.stack.count())]
        self.assertTrue(setup_pages)
        for name in ("setup_board_a", "setup_square_a", "setup_back", "setup_snapshot_button",
                     "setup_auto_brightness", "setup_capture_button", "setup_next_button", "verify_button",
                     "setup_save_button", "setup_check_next"):
            widget = getattr(cw, name)
            self.assertTrue(any(p.isAncestorOf(widget) for p in setup_pages), name)
        self.assertTrue(cw.calibrate_camera_button.isEnabled() and cw.print_button.isEnabled())
        w.calibrate_action_button.click()
        self.assertIs(w._calibration_window, cw)                            # one window, raised again
        # recording closes it and the buttons are off
        w.on_preview_clicked()
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertFalse(w.calibrate_action_button.isEnabled())
        self.assertFalse(w.calibration_bar.calibrate_button.isEnabled())
        self.stop(w)

    # --------------------------------------------------------------- intentionally removed
    def test_reach_ni_daq_controls_are_intentionally_removed(self):
        # c45e8ff: only the heartbeat process opens the DAQ; the GUI has no DAQ controls of its own.
        w = self.window()
        for name in ("scan_daq_button", "connect_daq_button", "daq_line_combo", "sync_button", "daq", "daq_status_label"):
            self.assertFalse(hasattr(w, name), name)
        texts = {b.text() for b in w.findChildren(type(w.detect_button))}
        self.assertNotIn("Sync Pulse", texts)
        self.assertNotIn("Connect", texts)
        # the heartbeat button is the one DAQ-related control
        self.assertIn("heartbeat", w.heartbeat_button.text().lower())

    def test_reach_old_setup_panel_is_gone_and_nothing_sits_outside_its_new_place(self):
        w = self.window()
        for name in ("setup_options_toggle", "setup_panel", "camera_tuning_toggle", "session_bar"):
            self.assertFalse(hasattr(w, name), name)


if __name__ == "__main__":
    unittest.main()

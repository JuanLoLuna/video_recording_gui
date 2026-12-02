"""The re-arranged main window: status chips, action bar, Adjust image panel, Settings window, bottom bar."""
import os
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fake_spinnaker import FakeCamera, FakeSystem, install_pyspin_stub  # noqa: E402

REAL_PYSPIN = install_pyspin_stub()
try:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication, QDialog
    HAVE_QT = True
except ImportError:  # pragma: no cover
    HAVE_QT = False

if HAVE_QT:
    import backend.spinnaker_system as spinnaker_system
    from backend.camera_registry import CAMERA_SERIALS_ENV
    from backend.disk_guard import PLANNED_HOURS_ENV
    from backend.gui_settings import GuiSettings, load_gui_settings, save_gui_settings
    from backend.recording_paths import OUTPUT_DIR_ENV
    from backend.segment_policy import SEGMENT_SECONDS_ENV, segment_frames_for
    from backend.spinnaker_system import SharedSystemHolder
    from gui.main import APP_TITLE, AppState, MainWindow
    from gui.status_chips import LEVELS, StatusChip


def app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(HAVE_QT, "PySide6 missing")
class StatusChipTests(unittest.TestCase):
    def test_set_state_sets_level_text_and_dot_colour(self):
        app()
        chip = StatusChip("cameras")
        expected = {"ok": "#2e7d32", "warn": "#e65100", "bad": "#b71c1c", "off": "#9e9e9e"}
        self.assertEqual(set(LEVELS), set(expected))
        for level, color in expected.items():
            chip.set_state(level, f"Cameras: {level}")
            self.assertEqual(chip.level, level)
            self.assertEqual(chip.chip_text, f"Cameras: {level}")
            self.assertEqual(chip.dot_color, color)
            self.assertIn(color, chip._dot.styleSheet())

    def test_unknown_level_is_refused(self):
        app()
        with self.assertRaises(ValueError):
            StatusChip("x").set_state("purple", "?")

    def test_chip_is_checkable_and_does_not_take_keyboard_focus(self):
        app()
        chip = StatusChip("x")
        self.assertTrue(chip.isCheckable())
        self.assertEqual(chip.focusPolicy(), Qt.FocusPolicy.NoFocus)


@unittest.skipIf(REAL_PYSPIN or not HAVE_QT, "needs PySide6 and no real PySpin")
class MainWindowLayoutTests(unittest.TestCase):
    def setUp(self):
        app()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved = {k: os.environ.get(k) for k in ("SLEEVE_VIDEO_GUI_SEGMENT_SECONDS", CAMERA_SERIALS_ENV,
                                                PLANNED_HOURS_ENV, OUTPUT_DIR_ENV)}

        def restore_environ():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore_environ)
        os.environ["SLEEVE_VIDEO_GUI_SEGMENT_SECONDS"] = "1"
        for name in (CAMERA_SERIALS_ENV, PLANNED_HOURS_ENV, OUTPUT_DIR_ENV):
            os.environ.pop(name, None)
        self.settings_path = os.path.join(self.tmp.name, "gui_settings.json")  # never the real ~/.sleeve
        previous = spinnaker_system._default_holder
        self.addCleanup(lambda: setattr(spinnaker_system, "_default_holder", previous))

    def window(self, *specs, saved=None, configure_output=True):
        cameras = [FakeCamera(*spec) for spec in specs]
        spinnaker_system._default_holder = SharedSystemHolder(lambda: FakeSystem(cameras))
        if saved is not None:
            save_gui_settings(saved, self.settings_path)
        window = MainWindow(settings_path=self.settings_path)
        if configure_output:
            window._configured_output_dir = self.tmp.name
        window._confirm_power_safe_to_record = lambda: True
        window._confirm_disk_safe_to_record = lambda *a, **k: True
        self.addCleanup(window.close)
        return window

    @staticmethod
    def key(window, qt_key):
        window.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier))

    # ------------------------------------------------------------------ chips
    def test_clock_chip_shows_the_number_of_connected_devices(self):
        from backend.clock_server_status import ClockServerStatus
        w = self.window(("23227865", "Firefly", 32, 24))
        chip = w.status_chips["clock"]
        two = {"running": True, "clients": [{"address": "a"}, {"address": "b"}]}
        w._apply_clock_status(ClockServerStatus("green", "t", data=two))
        self.assertTrue(chip.chip_text.endswith("· 2 devices"), chip.chip_text)
        self.assertEqual(chip.level, "ok")
        w._apply_clock_status(ClockServerStatus("green", "t", data={"running": True, "clients": [{"address": "a"}]}))
        self.assertTrue(chip.chip_text.endswith("· 1 device"), chip.chip_text)
        w._apply_clock_status(ClockServerStatus("orange", "t", data={"running": True, "clients": []}))
        self.assertTrue(chip.chip_text.endswith("· 0 devices"), chip.chip_text)
        w._apply_clock_status(ClockServerStatus("grey", "Clock server: checking…"))
        self.assertNotIn("device", chip.chip_text)
        w._apply_clock_status(ClockServerStatus("red", "t", data={"running": False}))
        self.assertNotIn("device", chip.chip_text)

    def test_chips_follow_the_state_the_detail_widgets_show(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        chips = w.status_chips
        self.assertEqual(list(chips), ["cameras", "microphone", "heartbeat", "clock", "disk", "power", "pose"])
        self.assertEqual((chips["cameras"].level, chips["cameras"].chip_text), ("off", "Cameras: not detected"))
        self.assertEqual(chips["microphone"].level, "off")
        self.assertEqual(chips["pose"].level, "off")
        w.on_detect_clicked()
        self.assertEqual((chips["cameras"].level, chips["cameras"].chip_text), ("ok", "Cameras: 1 detected"))
        # a microphone chosen -> green; a failed recording microphone -> red
        w.audio_input_combo.addItem("Mic", 3)
        w.audio_input_combo.setCurrentIndex(1)
        self.assertEqual(chips["microphone"].level, "ok")
        # heartbeat / clock / power: level comes from the colour the strips already use
        w._heartbeat_error = "boom"
        w._refresh_heartbeat_display()
        self.assertEqual(chips["heartbeat"].level, "bad")
        w._heartbeat_error = ""
        w._refresh_heartbeat_display()
        self.assertEqual(chips["heartbeat"].level, "off")
        from backend.clock_server_status import ClockServerStatus
        for color, level in (("green", "ok"), ("orange", "warn"), ("red", "bad"), ("grey", "off")):
            w._apply_clock_status(ClockServerStatus(color, "Clock server: test"))
            self.assertEqual(chips["clock"].level, level, color)
        for assessed, level in (("safe", "ok"), ("warning", "warn"), ("danger", "bad"), ("neutral", "off")):
            w._power_assessment = mock.Mock(level=assessed, summary="s", reason="", recording_blocked=False)
            w._update_power_status_display()
            self.assertEqual(chips["power"].level, level, assessed)
        w._preview_health_level = "warn"
        w.preview_running = True
        w._update_status_chips()
        self.assertEqual(chips["cameras"].level, "warn")
        w.preview_running = False

    def test_chip_click_shows_that_topics_detail_widget_one_at_a_time(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        details = {
            "cameras": w.preview_health_label, "microphone": w.audio_label,
            "heartbeat": w.heartbeat_frame, "clock": w.clock_frame, "disk": w.disk_detail_label,
            "power": w.power_status_frame, "pose": w.calibration_bar,
        }
        self.assertEqual(w._chip_detail_widgets, details)
        # nothing selected: details area and every detail widget hidden
        self.assertFalse(w.chip_details_frame.isVisibleTo(w))
        for key, widget in details.items():
            w.status_chips[key].click()
            self.assertTrue(w.chip_details_frame.isVisibleTo(w), key)
            for other, other_widget in details.items():
                self.assertEqual(other_widget.isVisibleTo(w), other == key, (key, other))
            self.assertTrue(w.status_chips[key].isChecked())
        # clicking the selected chip again hides the details
        w.status_chips["pose"].click()
        self.assertFalse(w.chip_details_frame.isVisibleTo(w))
        self.assertFalse(w.calibration_bar.isVisibleTo(w))

    def test_a_chip_that_turns_red_opens_its_detail_once_when_none_is_open(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        w._heartbeat_error = "boom"
        w._refresh_heartbeat_display()
        self.assertEqual(w._chip_selected, "heartbeat")
        self.assertTrue(w.heartbeat_frame.isVisibleTo(w))
        w.status_chips["heartbeat"].click()          # user closes it
        w._refresh_heartbeat_display()               # still red: not re-opened
        self.assertIsNone(w._chip_selected)

    # ------------------------------------------------------------- action bar / panel
    def test_button_wording_and_calibrate_mirrors_the_bar_button(self):
        w = self.window(("23227865", "Firefly", 32, 24), ("26134271", "Blackfly S", 64, 48))
        self.assertEqual(w.detect_button.text(), "Detect cameras")
        self.assertEqual((w.preview_button.text(), w.record_button.text()), ("Start preview", "● Start recording"))
        self.assertFalse(w.calibrate_action_button.isEnabled())
        w.on_detect_clicked()
        self.assertTrue(w.calibrate_action_button.isEnabled())
        self.assertEqual(w.calibrate_action_button.isEnabled(), w.calibration_bar.calibrate_button.isEnabled())
        w.on_preview_clicked()
        self.assertEqual((w.preview_button.text(), w.record_button.text()), ("Stop preview", "● Start recording"))
        # the same slot as the 3D pose bar's button: it opens the Calibration window
        self.assertIsNone(w._calibration_window)
        w.calibrate_action_button.click()
        self.assertIsNotNone(w._calibration_window)
        w._close_calibration_window()
        w.on_preview_clicked()

    def test_adjust_image_button_toggles_the_side_panel(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        self.assertFalse(w.adjust_panel.isVisibleTo(w))
        w.adjust_image_button.click()
        self.assertTrue(w.adjust_panel.isVisibleTo(w))
        self.assertTrue(w.adjust_image_button.isChecked())
        w.adjust_image_button.click()
        self.assertFalse(w.adjust_panel.isVisibleTo(w))
        w.adjust_image_button.click()
        w.adjust_close_button.click()
        self.assertFalse(w.adjust_panel.isVisibleTo(w))
        self.assertFalse(w.adjust_image_button.isChecked())
        # the old collapsible setup widgets are gone; the tuning widgets live in the panel
        for name in ("setup_options_toggle", "setup_panel", "camera_tuning_toggle"):
            self.assertFalse(hasattr(w, name), name)
        for widget in (w.tuning_camera_row, w.auto_setup_button, w.camera_tuning_panel, w.camera_tuning_hint):
            self.assertTrue(w.adjust_panel.isAncestorOf(widget))

    # --------------------------------------------------------------------- settings
    def test_settings_dialog_hosts_the_moved_widgets(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        d = w.settings_dialog
        self.assertIsInstance(d, QDialog)
        self.assertFalse(d.isModal())
        placement = {
            "recording": (w.output_dir_label, w.choose_output_dir_button, w.frame_rate_spin,
                          w.segment_seconds_spin, w.planned_hours_spin, w.camera_serials_edit,
                          w.compression_checkbox, w.frame_rate_hint, w.compression_hint),
            "audio": (w.audio_input_combo, w.scan_audio_button, w.audio_monitor_checkbox,
                      w.mic_preview_button, w.audio_output_combo, w.scan_output_button),
            "heartbeat": (w.hb_script_edit, w.hb_device_edit, w.hb_min_spin, w.hb_out_edit),
            "power": (w.settings_power_label, w.settings_open_power_button),
        }
        for tab, widgets in placement.items():
            for widget in widgets:
                self.assertEqual(d.tab_of(widget), tab, widget)
        self.assertEqual([d.tabs.tabText(i) for i in range(d.tabs.count())],
                         ["Recording", "Audio", "Heartbeat", "Power"])
        w.settings_button.click()
        self.assertTrue(d.isVisible())
        d.hide()

    def test_settings_pages_are_read_only_while_recording_and_restored_after(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        d = w.settings_dialog
        w.on_detect_clicked()
        w.on_preview_clicked()
        before = {wd: wd.isEnabled() for wd in (w.frame_rate_spin, w.hb_device_edit, w.scan_audio_button)}
        self.assertTrue(all(page.isEnabled() for page in d.pages.values()))
        self.assertFalse(d.read_only_note.isVisibleTo(d))
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertFalse(any(page.isEnabled() for page in d.pages.values()))
        self.assertTrue(d.read_only_note.isVisibleTo(d))
        self.assertEqual(d.read_only_note.text(), "Read-only while recording")
        self.assertFalse(w.adjust_panel_body.isEnabled())
        w._stop_recording_session("Recording stopped.")
        self.assertTrue(all(page.isEnabled() for page in d.pages.values()))
        self.assertFalse(d.read_only_note.isVisibleTo(d))
        self.assertTrue(w.adjust_panel_body.isEnabled())
        # each child kept its own enabled state through the round trip
        self.assertEqual({wd: wd.isEnabled() for wd in before}, before)
        w.on_preview_clicked()

    # ------------------------------------------------------------------ label buttons
    def test_label_buttons_use_the_same_path_as_the_s_e_keys(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        self.assertFalse(w.start_label_button.isEnabled())
        self.assertFalse(w.end_label_button.isEnabled())
        self.assertEqual((w.start_label_button.text(), w.end_label_button.text()),
                         ("Start label (S)", "End label (E)"))
        w.on_detect_clicked()
        w.on_preview_clicked()
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertTrue(w.start_label_button.isEnabled() and w.end_label_button.isEnabled())
        w.adl_dropdown.setCurrentIndex(2)
        calls = []
        real = w.cameras.notify_label_event
        w.cameras.notify_label_event = lambda *a: (calls.append(a), real(*a))[1]
        self.key(w, Qt.Key.Key_S)
        w.start_label_button.click()
        self.key(w, Qt.Key.Key_E)
        w.end_label_button.click()
        self.assertEqual([c[0] for c in calls], ["label_start", "label_start", "label_end", "label_end"])
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[2], calls[3])
        self.assertEqual(w.label_pair_counter.text(), "Completed pairs: 1")  # the button End has no open label left to close
        self.assertTrue(w.label_last_event.text().startswith("END"))
        # the bar's controls never take keyboard focus (so S / E keep reaching the window)
        for widget in (w.start_label_button, w.end_label_button, w.experiment_dropdown, w.adl_dropdown):
            self.assertEqual(widget.focusPolicy(), Qt.FocusPolicy.NoFocus)
        w._stop_recording_session("Recording stopped.")
        self.assertFalse(w.start_label_button.isEnabled())
        # outside a recording the method does nothing
        w.cameras.notify_label_event = lambda *a: self.fail("label logged while not recording")
        w._log_label_event("label_start")
        w.on_preview_clicked()

    # ------------------------------------------------------------------------ title
    def test_window_title_idle_vs_recording_and_diagnostics_do_not_override_it(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        self.assertEqual(w.windowTitle(), APP_TITLE)
        self.assertEqual(APP_TITLE, "SmartSleeve Recorder")
        w.on_detect_clicked()
        w.on_preview_clicked()
        self.assertEqual(w.windowTitle(), "SmartSleeve Recorder")
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        self.assertRegex(w.windowTitle(), r"^● REC \d\d:\d\d:\d\d — SmartSleeve Recorder$")
        self.assertEqual(w.record_button.text(), "■ Stop recording")
        self.assertTrue(w.rec_indicator_label.isVisibleTo(w))
        self.assertRegex(w.rec_indicator_label.text(), r"^● REC \d\d:\d\d:\d\d$")
        w._sample_preview_diagnostics()
        self.assertRegex(w.windowTitle(), r"^● REC \d\d:\d\d:\d\d — SmartSleeve Recorder$")
        w._stop_recording_session("Recording stopped.")
        self.assertEqual(w.windowTitle(), "SmartSleeve Recorder")
        self.assertFalse(w.rec_indicator_label.isVisibleTo(w))
        w._power_paused = True
        w._update_window_title()
        self.assertEqual(w.windowTitle(), "SmartSleeve Recorder — Paused for power safety")
        w._power_paused = False
        w.on_preview_clicked()

    # ------------------------------------------------- saved Recording settings (Task A)
    def test_saved_values_load_into_the_rows_and_reach_the_resolvers(self):
        os.environ.pop(SEGMENT_SECONDS_ENV)
        saved = GuiSettings(output_dir=self.tmp.name, segment_seconds=120.0, planned_hours=6.0,
                            camera_serials="26134271, 23227865")
        w = self.window(("23227865", "Firefly", 32, 24), ("26134271", "Blackfly S", 64, 48),
                        saved=saved, configure_output=False)
        self.assertEqual(w.segment_seconds_spin.value(), 120.0)
        self.assertEqual(w.planned_hours_spin.value(), 6.0)
        self.assertEqual(w.camera_serials_edit.text(), "26134271, 23227865")
        self.assertEqual(w.output_dir_label.text(), self.tmp.name)  # saved folder used at startup
        self.assertFalse(w.segment_seconds_spin.isReadOnly())
        # Detect uses the saved camera order
        w.on_detect_clicked()
        self.assertEqual([s.serial for s in w._slots()], ["26134271", "23227865"])
        w.on_preview_clicked()
        # segment length is read at recording start
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        for slot in w._slots():
            fps = slot.controller.recording_fps
            self.assertEqual(slot.controller._max_frames_per_segment, segment_frames_for(fps, 120.0))
        self.assertEqual(str(w._rec_session_paths.output_dir), self.tmp.name)
        w._stop_recording_session("Recording stopped.")
        w.on_preview_clicked()

    def test_changing_a_row_saves_and_the_next_use_sees_it(self):
        os.environ.pop(SEGMENT_SECONDS_ENV)
        w = self.window(("23227865", "Firefly", 32, 24), ("26134271", "Blackfly S", 64, 48))
        self.assertEqual(load_gui_settings(self.settings_path), GuiSettings())  # nothing saved by merely opening
        w.segment_seconds_spin.setValue(300)
        w.planned_hours_spin.setValue(12)
        w.camera_serials_edit.setText("26134271")
        w.camera_serials_edit.editingFinished.emit()
        self.assertEqual(load_gui_settings(self.settings_path),
                         GuiSettings(segment_seconds=300.0, planned_hours=12.0, camera_serials="26134271"))
        w.planned_hours_spin.setValue(0)  # "none"
        self.assertEqual(w.planned_hours_spin.specialValueText(), "none")
        self.assertIsNone(load_gui_settings(self.settings_path).planned_hours)
        w.on_detect_clicked()
        self.assertEqual([s.serial for s in w._slots()], ["26134271"])
        w.on_preview_clicked()
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        ctrl = w._slots()[0].controller
        self.assertEqual(ctrl._max_frames_per_segment, segment_frames_for(ctrl.recording_fps, 300.0))
        w._stop_recording_session("Recording stopped.")
        w.on_preview_clicked()

    def test_browse_saves_the_output_folder_and_a_new_window_uses_it(self):
        w = self.window(("23227865", "Firefly", 32, 24), configure_output=False)
        chosen = os.path.join(self.tmp.name, "picked")
        os.makedirs(chosen)
        with mock.patch("gui.main.QFileDialog.getExistingDirectory", return_value=chosen):
            w.choose_output_dir_button.click()
        self.assertEqual(load_gui_settings(self.settings_path).output_dir, chosen)
        self.assertEqual(w.output_dir_label.text(), chosen)
        w2 = self.window(("23227865", "Firefly", 32, 24), configure_output=False)
        self.assertEqual(w2.output_dir_label.text(), chosen)

    def test_environment_variable_wins_and_makes_the_field_read_only(self):
        os.environ[SEGMENT_SECONDS_ENV] = "20"
        os.environ[PLANNED_HOURS_ENV] = "240"
        os.environ[CAMERA_SERIALS_ENV] = "26134271"
        os.environ[OUTPUT_DIR_ENV] = os.path.join(self.tmp.name, "envout")
        saved = GuiSettings(output_dir="/saved/out", segment_seconds=300.0, planned_hours=6.0,
                            camera_serials="23227865")
        w = self.window(("23227865", "Firefly", 32, 24), ("26134271", "Blackfly S", 64, 48),
                        saved=saved, configure_output=False)
        self.assertTrue(w.segment_seconds_spin.isReadOnly())
        self.assertEqual(w.segment_seconds_spin.value(), 20.0)
        self.assertIn("set by environment variable SLEEVE_VIDEO_GUI_SEGMENT_SECONDS", w.segment_seconds_hint.text())
        self.assertTrue(w.planned_hours_spin.isReadOnly())
        self.assertEqual(w.planned_hours_spin.value(), 240.0)
        self.assertIn("set by environment variable SLEEVE_VIDEO_GUI_PLANNED_HOURS", w.planned_hours_hint.text())
        self.assertTrue(w.camera_serials_edit.isReadOnly())
        self.assertEqual(w.camera_serials_edit.text(), "26134271")
        self.assertIn("set by environment variable SLEEVE_VIDEO_GUI_CAMERA_SERIALS", w.camera_serials_hint.text())
        # The output folder env var only sets the folder at launch; Browse… still overrides it (as before).
        self.assertTrue(w.choose_output_dir_button.isEnabled())
        self.assertIn("set by environment variable SLEEVE_VIDEO_GUI_OUTPUT_DIR", w.output_dir_hint.text())
        self.assertEqual(w.output_dir_label.text(), os.environ[OUTPUT_DIR_ENV])
        browsed = os.path.join(self.tmp.name, "browsed")
        os.makedirs(browsed)
        with mock.patch("gui.main.QFileDialog.getExistingDirectory", return_value=browsed):
            w.choose_output_dir_button.click()
        self.assertEqual(w.output_dir_label.text(), browsed)
        self.assertEqual(str(w._current_output_dir()), browsed)
        w.on_detect_clicked()
        self.assertEqual([s.serial for s in w._slots()], ["26134271"])
        # env-set fields are not written to the file; the Browse… choice is (the env var wins again at launch)
        expected = GuiSettings(output_dir=browsed, segment_seconds=300.0, planned_hours=6.0,
                               camera_serials="23227865")
        self.assertEqual(load_gui_settings(self.settings_path), expected)

    def test_serial_validation_shows_an_error_and_saves_nothing(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        w.settings_dialog.show()
        self.addCleanup(w.settings_dialog.hide)
        w.camera_serials_edit.setText("26134271, abc")
        w.camera_serials_edit.editingFinished.emit()
        self.assertTrue(w.camera_serials_error.isVisibleTo(w.settings_dialog))
        self.assertIn("digits", w.camera_serials_error.text())
        self.assertEqual(load_gui_settings(self.settings_path).camera_serials, "")
        w.camera_serials_edit.setText("26134271 23227865")
        w.camera_serials_edit.editingFinished.emit()
        self.assertFalse(w.camera_serials_error.isVisibleTo(w.settings_dialog))
        self.assertEqual(load_gui_settings(self.settings_path).camera_serials, "26134271 23227865")

    # ------------------------------------------------------------------ Disk chip (Task B)
    GB = 10**9

    def _usage(self, free_gb, total_gb=4000):
        """A stand-in for gui.main.sample_disk_usage reporting `free_gb` free."""
        from backend.disk_guard import DiskSample
        return mock.Mock(side_effect=lambda path, at_s: DiskSample(
            int(total_gb * self.GB), int((total_gb - free_gb) * self.GB), int(free_gb * self.GB), at_s))

    def _big_rate(self, w):
        """Make every camera report 1280x1024 mono at 100 fps (the fake cameras are tiny); return bytes/hour."""
        from backend.disk_guard import StreamRate
        for slot in w._slots():
            patcher = mock.patch.object(slot.controller, "get_stream_rate",
                                        return_value=StreamRate(1280, 1024, 1, 100.0))
            patcher.start()
            self.addCleanup(patcher.stop)
        return w._estimated_bytes_per_hour()

    def _disk(self, w, free_gb, **kw):
        with mock.patch("gui.main.sample_disk_usage", self._usage(free_gb, **kw)):
            w._refresh_disk_status(force=True)
        return w.status_chips["disk"]

    def test_disk_chip_sits_before_power_and_shows_free_space(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        keys = list(w.status_chips)
        self.assertEqual(keys.index("disk") + 1, keys.index("power"))
        chip = self._disk(w, 412)
        self.assertEqual((chip.level, chip.chip_text), ("ok", "Disk: 412 GB free"))
        # no camera detected: no write rate to project, only the hard floor (20 GiB) counts
        self.assertEqual(self._disk(w, 15).level, "bad")
        self.assertEqual(self._disk(w, 25).level, "ok")

    def test_disk_chip_levels_follow_assess_disk_with_the_detected_cameras(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        w.on_detect_clicked()
        self.assertEqual(self._disk(w, 25).level, "ok")  # frame size not readable yet: only the floor counts
        w.on_preview_clicked()
        rate = self._big_rate(w)
        hours = lambda h: h * rate / self.GB  # free GB for h hours
        self.assertEqual(self._disk(w, hours(500)).level, "ok")
        self.assertEqual(self._disk(w, hours(5)).level, "warn")   # under the 8 h warning line
        self.assertEqual(self._disk(w, hours(1)).level, "bad")    # under the 2 h critical line
        self.assertEqual(self._disk(w, 15).level, "bad")          # under the hard floor: recording blocked
        # planned hours above what fits: orange even when well above the 8 h line
        w.planned_hours_spin.setValue(1000)
        with mock.patch("gui.main.sample_disk_usage", self._usage(hours(500))):
            w._refresh_disk_status(force=True)
        self.assertEqual(w.status_chips["disk"].level, "warn")
        self.assertIn("1000 h", w.disk_detail_label.text())
        w.on_preview_clicked()

    def test_disk_chip_text_and_detail_while_recording(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        w.on_detect_clicked()
        w.on_preview_clicked()
        w.planned_hours_spin.setValue(3)
        self.assertTrue(w._begin_recording_session(bypass_confirmation=True), w.status_label.text())
        rate = self._big_rate(w)
        free_gb = 20 * rate / self.GB  # 20 hours
        chip = self._disk(w, free_gb, total_gb=20000)
        self.assertRegex(chip.chip_text, r"^Disk: \d+\.\d TB free · ~20\.0 h left$")
        self.assertEqual(chip.level, "ok")
        detail = w.disk_detail_label.text()
        self.assertIn("Output folder: " + self.tmp.name, detail)
        self.assertIn("Free space: %.1f TB of 20.0 TB" % (free_gb / 1000), detail)
        self.assertIn("Estimated time left: ~20.0 h", detail)
        self.assertIn("Planned hours: 3 h", detail)
        w.status_chips["disk"].click()
        self.assertTrue(w.disk_detail_label.isVisibleTo(w))
        w._stop_recording_session("Recording stopped.")
        self.assertNotIn("left", w.status_chips["disk"].chip_text)  # hours only while recording
        w.on_preview_clicked()

    def test_disk_chip_is_grey_with_the_reason_when_the_folder_is_unreachable(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        with mock.patch("gui.main.sample_disk_usage", side_effect=PermissionError("denied")):
            w._refresh_disk_status(force=True)
        chip = w.status_chips["disk"]
        self.assertEqual((chip.level, chip.chip_text), ("off", "Disk: unavailable"))
        self.assertIn("cannot be read (denied)", w.disk_detail_label.text())
        # a folder that does not exist yet shows the space of its nearest existing parent
        w._configured_output_dir = os.path.join(self.tmp.name, "not", "yet")
        chip = self._disk(w, 300)
        self.assertEqual(chip.level, "ok")
        self.assertIn("does not exist yet", w.disk_detail_label.text())

    def test_disk_refresh_is_throttled_to_30_seconds_unless_forced(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        with mock.patch("gui.main.sample_disk_usage", self._usage(300)) as du:
            w._refresh_disk_status(force=True)
            w._refresh_disk_status()
            w._refresh_disk_status()
            self.assertEqual(du.call_count, 1)
            w._disk_checked_at -= 31
            w._refresh_disk_status()
            self.assertEqual(du.call_count, 2)
            w._configured_output_dir = self.tmp.name
            w._refresh_output_dir_label()  # output folder changed: immediate
            self.assertEqual(du.call_count, 3)
        self.assertEqual(w.disk_status_timer.interval(), 30000)


if __name__ == "__main__":
    unittest.main()

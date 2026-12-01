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
        saved = {k: os.environ.get(k) for k in ("SLEEVE_VIDEO_GUI_SEGMENT_SECONDS", CAMERA_SERIALS_ENV)}

        def restore_environ():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.addCleanup(restore_environ)
        os.environ["SLEEVE_VIDEO_GUI_SEGMENT_SECONDS"] = "1"
        os.environ.pop(CAMERA_SERIALS_ENV, None)
        previous = spinnaker_system._default_holder
        self.addCleanup(lambda: setattr(spinnaker_system, "_default_holder", previous))

    def window(self, *specs):
        cameras = [FakeCamera(*spec) for spec in specs]
        spinnaker_system._default_holder = SharedSystemHolder(lambda: FakeSystem(cameras))
        window = MainWindow()
        window._configured_output_dir = self.tmp.name
        window._confirm_power_safe_to_record = lambda: True
        window._confirm_disk_safe_to_record = lambda *a, **k: True
        self.addCleanup(window.close)
        return window

    @staticmethod
    def key(window, qt_key):
        window.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, qt_key, Qt.KeyboardModifier.NoModifier))

    # ------------------------------------------------------------------ chips
    def test_chips_follow_the_state_the_detail_widgets_show(self):
        w = self.window(("23227865", "Firefly", 32, 24))
        chips = w.status_chips
        self.assertEqual(list(chips), ["cameras", "microphone", "heartbeat", "clock", "power", "pose"])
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
            "heartbeat": w.heartbeat_frame, "clock": w.clock_frame,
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


if __name__ == "__main__":
    unittest.main()

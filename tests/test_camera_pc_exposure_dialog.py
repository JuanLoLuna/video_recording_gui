"""Webcam exposure in the satellite camera window: Controller (live apply, OK, Cancel, clock logger untouched) and the
Settings dialog (Qt offscreen, fake v4l2-ctl runner, no thalamus).

The window uses PyQt6, the main GUI's tests PySide6, and one process cannot load both: these tests run in their own
Python process (ExposureDialogTest exists only there, CHILD_ENV set; RunInOwnProcessTest starts it)."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import camera_pc_logic as cl  # noqa: E402

CHILD_ENV = "CAMERA_PC_QT_TESTS"
IN_CHILD = bool(os.environ.get(CHILD_ENV))
HAVE_PYQT6 = importlib.util.find_spec("PyQt6") is not None     # looks for it without loading it
if IN_CHILD:
    from PyQt6 import QtWidgets
    import camera_pc_window as w  # noqa: E402
    import window_processes as wp  # noqa: E402

C920 = "usb-046d_HD_Pro_Webcam_C920_%s-video-index0"


class FakeControl:
    connected = False

    def __init__(self, *a):
        pass


class Runner:
    def __init__(self, returncode=0):
        self.calls, self.returncode = [], returncode

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        return subprocess.CompletedProcess(cmd, self.returncode, "", "boom\n" if self.returncode else "")


@unittest.skipIf(IN_CHILD, "this is the child process")
@unittest.skipUnless(HAVE_PYQT6, "PyQt6 not installed")
class RunInOwnProcessTest(unittest.TestCase):
    def test_exposure_dialog_tests_pass_in_their_own_process(self):
        res = subprocess.run([sys.executable, str(Path(__file__).resolve()), "ExposureDialogTest"], capture_output=True,
                             text=True, timeout=120, env=dict(os.environ, **{CHILD_ENV: "1"}))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertRegex(res.stderr, r"Ran [1-9]\d* tests")


@unittest.skipUnless(IN_CHILD, "run by RunInOwnProcessTest in its own process")
class ExposureDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        by_id = self.tmp / "by-id"
        by_id.mkdir()
        for n, ser in ((0, "ACA0382F"), (2, "5D87D76F")):
            (self.tmp / ("video%d" % n)).touch()
            os.symlink("../video%d" % n, by_id / (C920 % ser))
        self.settings = dict(cl.DEFAULT_SETTINGS, laptop_address_router="192.168.1.50")
        self.ctrl = w.Controller(self.settings, self.tmp / "s.json", make_control=FakeControl)
        self.ctrl.by_id_dir = by_id
        self.ctrl.run = self.run = Runner()
        self.ctrl.thal_svc = wp.Service("camera Thalamus", lambda: True, None, enabled=False)
        self.ctrl.logger_svc = wp.Service("clock logger", lambda: True, None, enabled=False)
        self.ctrl._spawn = lambda name, fn: self.ctrl.q.put((name, fn()))     # run the worker at once
        self.win = w.build_window(self.ctrl)

    def exposure_calls(self):
        return [c for c in self.run.calls if any(a.startswith("auto_exposure") for a in c)]

    def flush(self, d):
        d.apply_timer.stop()
        d.send_exposure()
        self.ctrl._drain()

    def test_group_shown_with_webcam_nodes_and_fixed_by_default(self):
        d = self.win.make_settings_dialog()
        self.assertTrue(d.has_exposure)
        self.assertEqual(d.exposure(), cl.DEFAULT_EXPOSURE)
        self.assertEqual(d.exposure_combo.itemText(0), "31.2 ms (default)")
        self.assertEqual(d.exposure_combo.count(), len(cl.EXPOSURE_STEPS))
        self.assertTrue(d.exposure_combo.isEnabled() and d.gain_slider.isEnabled())
        self.assertEqual(d.exposure_status.text(), "Exposure mode: fixed, 31.2 ms, gain 128, sharpness 128")

    def test_group_hidden_without_webcam_nodes(self):
        self.ctrl.sat_cfg = {"nodes": [{"name": "thorcam1", "type": "THORCAM"}]}
        d = self.win.make_settings_dialog()
        self.assertFalse(d.has_exposure)
        self.assertFalse(hasattr(d, "exposure_combo"))
        self.assertEqual(d.exposure(), cl.DEFAULT_EXPOSURE)

    def test_automatic_greys_out_and_back_to_fixed_resets(self):
        d = self.win.make_settings_dialog()
        d.exposure_combo.setCurrentIndex(2)
        d.gain_spin.setValue(40)
        self.assertEqual(d.gain_slider.value(), 40)
        d.auto_btn.click()
        self.assertEqual(d.exposure()["mode"], "auto")
        self.assertFalse(d.exposure_combo.isEnabled() or d.gain_slider.isEnabled() or d.gain_spin.isEnabled())
        self.assertIn("automatic", d.exposure_status.text())
        d.fixed_btn.click()
        self.assertEqual(d.exposure(), cl.DEFAULT_EXPOSURE)
        self.assertTrue(d.exposure_combo.isEnabled() and d.gain_slider.isEnabled())

    def test_sharpness_live_warning_cancel_and_saved(self):
        d = self.win.make_settings_dialog()
        self.assertEqual((d.sharp_slider.value(), d.sharp_spin.value()), (128, 128))
        self.assertEqual(d.sharp_warning.text(), "")
        d.sharp_spin.setValue(64)
        self.assertEqual(d.sharp_slider.value(), 64)
        self.assertIn("lose frames", d.sharp_warning.text())
        self.flush(d)
        self.assertEqual([c[-1] for c in self.exposure_calls()], ["sharpness=64"] * 2)
        d.reject()                                                   # Cancel: the old value again
        self.ctrl._drain()
        self.assertEqual([c[-1] for c in self.exposure_calls()[-2:]], ["sharpness=128"] * 2)
        d = self.win.make_settings_dialog()
        d.sharp_slider.setValue(160)
        d.auto_btn.click()                                           # sharpness also counts with automatic exposure
        self.assertTrue(d.sharp_slider.isEnabled() and d.sharp_spin.isEnabled())
        d.accept()
        self.assertEqual(self.exposure_calls()[-1][-4:], ["-c", "auto_exposure=3", "-c", "sharpness=160"])
        self.ctrl.apply_settings(d.cable.text(), d.router.text(), True, True, d.exposure())
        self.assertEqual(json.loads(self.ctrl.settings_path.read_text())["webcam_exposure"]["sharpness"], 160)
        d = self.win.make_settings_dialog()                          # reopened: the saved value
        self.assertEqual(d.sharp_spin.value(), 160)
        d.fixed_btn.click()
        self.assertEqual(d.exposure(), cl.DEFAULT_EXPOSURE)

    def test_changes_are_debounced_and_applied_live(self):
        d = self.win.make_settings_dialog()
        for g in (10, 20, 30):
            d.gain_slider.setValue(g)
        self.assertEqual(self.exposure_calls(), [])                  # nothing yet: waiting for the 300 ms
        self.assertTrue(d.apply_timer.isActive())
        self.flush(d)
        calls = self.exposure_calls()
        self.assertEqual(len(calls), 2)                              # one run, both webcams
        self.assertEqual([c[2] for c in calls], ["/dev/video0", "/dev/video2"])
        self.assertEqual(calls[0][3:], ["-c", "exposure_dynamic_framerate=0", "-c", "auto_exposure=1",
                                        "-c", "exposure_time_absolute=312", "-c", "gain=30", "-c", "sharpness=128"])
        self.assertEqual(self.settings["webcam_exposure"], cl.DEFAULT_EXPOSURE)   # not saved before OK

    def test_cancel_applies_the_previous_values_again(self):
        d = self.win.make_settings_dialog()
        d.auto_btn.click()
        self.flush(d)
        self.assertEqual(self.exposure_calls()[-1][-4:], ["-c", "auto_exposure=3", "-c", "sharpness=128"])
        d.reject()
        self.ctrl._drain()
        self.assertEqual(self.exposure_calls()[-1][4:][-4:], ["-c", "gain=128", "-c", "sharpness=128"])
        self.assertIn("auto_exposure=1", " ".join(self.exposure_calls()[-1]))
        self.assertEqual(self.settings["webcam_exposure"], cl.DEFAULT_EXPOSURE)
        self.assertFalse(self.ctrl.settings_path.exists())

    def test_cancel_without_change_runs_nothing(self):
        d = self.win.make_settings_dialog()
        d.reject()
        self.assertEqual(self.run.calls, [])

    def test_ok_flushes_pending_change_saves_and_keeps_the_logger(self):
        restarts = []
        self.ctrl._spawn = lambda name, fn: (restarts.append(name) if name == "restart"
                                              else self.ctrl.q.put((name, fn())))
        d = self.win.make_settings_dialog()
        d.exposure_combo.setCurrentIndex(1)                          # 15.6 ms, still inside the 300 ms
        d.accept()
        self.assertEqual(len(self.exposure_calls()), 2)              # sent at OK
        self.assertIn("exposure_time_absolute=156", self.exposure_calls()[0])
        self.ctrl.apply_settings(d.cable.text(), d.router.text(), d.use_cable.isChecked(),
                                 d.use_router.isChecked(), d.exposure())
        self.assertEqual(restarts, [])                               # only exposure changed: logger not restarted
        saved = json.loads(self.ctrl.settings_path.read_text())
        self.assertEqual(saved["webcam_exposure"], {"mode": "fixed", "exposure_time_absolute": 156, "gain": 128,
                                                    "sharpness": 128})

    def test_changed_address_still_restarts_the_logger(self):
        restarts = []
        self.ctrl._spawn = lambda name, fn: restarts.append(name)
        self.ctrl.states["logger"] = {"state": "started", "text": "", "error": None}
        self.ctrl.apply_settings("192.168.50.20", "192.168.1.99", True, True, cl.DEFAULT_EXPOSURE)
        self.assertEqual(restarts, ["restart"])

    def test_v4l2_failure_shows_in_webcam_errors(self):
        self.run.returncode = 1
        d = self.win.make_settings_dialog()
        d.auto_btn.click()
        self.flush(d)
        self.assertEqual(len(self.ctrl.webcam_errors), 2)
        self.assertIn("boom", self.ctrl.webcam_errors[0])
        self.run.returncode = 0
        d.fixed_btn.click()
        self.flush(d)
        self.assertEqual(self.ctrl.webcam_errors, [])

    def test_new_pictures_are_drawn_by_the_fast_timer_once_each(self):
        class Worker:
            seq, picture, width = 1, (4, 2, 12, bytes([200, 10, 10] * 4) * 2), None

            def latest(self):
                return self.seq, self.picture, "rgb888"

            def set_width(self, width):
                self.width = width

            def snapshot(self):
                return {"enabled": True, "fps": 30.0, "frame_age_s": 0.01, "picture": self.picture,
                        "picture_format": "rgb888", "picture_seq": self.seq, "picture_age_s": 0.01, "error": None}
        n = self.ctrl.camera_nodes[0]
        self.ctrl.previews = {n: Worker()}
        self.win.refresh()
        pic, drawn = self.win.pics[n], []
        self.assertGreaterEqual(self.ctrl.previews[n].width, 160)            # decoded at the width it is shown at
        self.assertEqual(pic._pm.toImage().pixelColor(1, 1).getRgb()[:3], (200, 10, 10))   # colour on screen
        pic.set_picture = drawn.append
        self.win.draw_new_pictures()
        self.assertEqual(len(drawn), 0)                                      # nothing new: nothing drawn
        self.ctrl.previews[n].seq = 2
        self.win.draw_new_pictures()
        self.win.draw_new_pictures()
        self.assertEqual(len(drawn), 1)
        self.assertLessEqual(self.win.pic_timer.interval(), 15)              # (the 0.5 s timer would show 2 pictures/s)

    def test_picture_made_for_the_box_is_not_rescaled(self):
        from PyQt6 import QtGui
        import status_widgets
        pic = status_widgets.build(w._qt()).AspectLabel()                    # on its own: no layout resizes it
        for size, same in (((400, 225), True), ((399, 224), True), ((200, 112), False), ((480, 270), False)):
            pm = QtGui.QPixmap(*size)
            pm.fill(QtGui.QColor("red"))
            pic.resize(400, 225)
            pic.set_picture(pm)
            pic.grab()                                                       # paints
            self.assertEqual(pic._scaled is pm, same, size)

    def test_fake_mode_executes_nothing(self):
        ctrl = w.Controller(dict(cl.DEFAULT_SETTINGS), fake=True)
        ctrl.run = run = Runner()
        ctrl._spawn = lambda *a: self.fail("no worker in --fake")
        win = w.build_window(ctrl)
        d = win.make_settings_dialog()
        self.assertTrue(d.has_exposure)
        d.auto_btn.click()
        d.accept()
        d.reject()
        ctrl.apply_webcam_exposure_live({"mode": "auto"})
        self.assertEqual(run.calls, [])


if __name__ == "__main__":
    unittest.main()

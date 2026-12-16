"""satellite/webcam_setup.py: serial -> /dev/videoN, config resolution, v4l2-ctl controls (fake /dev folder, fake runner)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
import webcam_setup as ws  # noqa: E402

TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "satellite" / "configs" / "satellite_webcam.json"


def fake_dev(root: Path, links: dict) -> Path:
    """root/dev/video0.. plus root/dev/v4l/by-id/<name> -> ../../videoN; returns the by-id folder."""
    by_id = root / "dev" / "v4l" / "by-id"
    by_id.mkdir(parents=True)
    for n in range(4):
        (root / "dev" / ("video%d" % n)).touch()
    for name, target in links.items():
        os.symlink("../../" + target, by_id / name)
    return by_id


C920 = "usb-046d_HD_Pro_Webcam_C920_%s-video-index%d"
BOTH = {C920 % ("ACA0382F", 0): "video0", C920 % ("ACA0382F", 1): "video1",
        C920 % ("5D87D76F", 0): "video2", C920 % ("5D87D76F", 1): "video3"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def dev(self, n):
        return str((self.root / "dev" / ("video%d" % n)).resolve())


class FindDeviceTests(Base):
    def test_finds_capture_node_not_index1(self):
        by_id = fake_dev(self.root, BOTH)
        self.assertEqual(ws.find_device("ACA0382F", by_id), self.dev(0))
        self.assertEqual(ws.find_device("5D87D76F", by_id), self.dev(2))

    def test_follows_a_renumbering(self):
        by_id = fake_dev(self.root, {C920 % ("ACA0382F", 0): "video3"})
        self.assertEqual(ws.find_device("ACA0382F", by_id), self.dev(3))

    def test_missing_serial_and_missing_folder(self):
        by_id = fake_dev(self.root, {C920 % ("ACA0382F", 0): "video0"})
        self.assertIsNone(ws.find_device("5D87D76F", by_id))
        self.assertIsNone(ws.find_device("ACA0382F", self.root / "nope"))

    def test_only_index1_present_is_not_a_device(self):
        by_id = fake_dev(self.root, {C920 % ("ACA0382F", 1): "video1"})
        self.assertIsNone(ws.find_device("ACA0382F", by_id))

    def test_serial_must_match_whole_token(self):
        by_id = fake_dev(self.root, {C920 % ("XACA0382F", 0): "video0"})
        self.assertIsNone(ws.find_device("ACA0382F", by_id))


class ResolveConfigTests(Base):
    def template(self):
        return json.loads(TEMPLATE_PATH.read_text())

    def test_repo_template_shape(self):
        t = self.template()
        self.assertEqual([(n["name"], n["type"]) for n in t["nodes"]],
                         [("webcam1", "WEBCAM"), ("webcam1_h264", "MEDIA_CONVERTER"),
                          ("webcam2", "WEBCAM"), ("webcam2_h264", "MEDIA_CONVERTER")])
        self.assertEqual([n["Serial"] for n in t["nodes"] if n["type"] == "WEBCAM"], ["ACA0382F", "5D87D76F"])
        self.assertEqual([n["Source"] for n in t["nodes"] if n["type"] == "MEDIA_CONVERTER"], ["webcam1", "webcam2"])
        self.assertEqual(t["nodes"][0]["Format"], {"width": 1280, "height": 720, "frame_rate": 30, "format": "MJPEG"})

    def test_h264_nodes_copy_the_thorcam_converters(self):
        thor = json.loads((TEMPLATE_PATH.parent / "satellite_thorcam.json").read_text())
        strip = lambda n: {k: v for k, v in n.items() if k not in ("name", "Source")}
        a = [strip(n) for n in thor["nodes"] if n["type"] == "MEDIA_CONVERTER"]
        b = [strip(n) for n in self.template()["nodes"] if n["type"] == "MEDIA_CONVERTER"]
        self.assertEqual(a, b)

    def test_resolves_both(self):
        by_id = fake_dev(self.root, BOTH)
        tpl = self.template()
        cfg, problems = ws.resolve_config(tpl, by_id)
        self.assertEqual(problems, [])
        w1, w2 = cfg["nodes"][0], cfg["nodes"][2]
        self.assertEqual(w1["Camera"], {"index": 0, "name": "HD Pro Webcam C920",
                                        "description": "Video4Linux Device @ " + self.dev(0)})
        self.assertEqual(w2["Camera"]["index"], 2)
        self.assertNotIn("Serial", w1)
        self.assertEqual(w1["Format"], tpl["nodes"][0]["Format"])
        self.assertIn("Serial", tpl["nodes"][0])                       # the template itself is not changed
        self.assertEqual(cfg["nodes"][1], tpl["nodes"][1])             # converters untouched

    def test_missing_webcam_is_a_problem_other_still_resolved(self):
        by_id = fake_dev(self.root, {C920 % ("5D87D76F", 0): "video2"})
        cfg, problems = ws.resolve_config(self.template(), by_id)
        self.assertEqual(problems, ["webcam ACA0382F is not plugged in"])
        self.assertNotIn("Camera", cfg["nodes"][0])
        self.assertNotIn("Serial", cfg["nodes"][0])
        self.assertEqual(cfg["nodes"][2]["Camera"]["index"], 2)

    def test_name_comes_from_the_link(self):
        by_id = fake_dev(self.root, {"usb-0000_Other_Cam_AAAA1111-video-index0": "video1"})
        cfg, _ = ws.resolve_config({"nodes": [{"name": "w", "type": "WEBCAM", "Serial": "AAAA1111"}]}, by_id)
        self.assertEqual(cfg["nodes"][0]["Camera"]["name"], "Other Cam")

    def test_other_node_types_untouched(self):
        tpl = {"nodes": [{"name": "t", "type": "THORCAM", "Camera": "UI124xSE-M:1"},
                         {"name": "w", "type": "WEBCAM", "Camera": {"index": 5}}]}
        cfg, problems = ws.resolve_config(tpl, self.root)
        self.assertEqual((cfg, problems), (tpl, []))

    def test_has_webcam_nodes(self):
        self.assertTrue(ws.has_webcam_nodes(self.template()))
        self.assertFalse(ws.has_webcam_nodes(json.loads((TEMPLATE_PATH.parent / "satellite_thorcam.json").read_text())))
        self.assertFalse(ws.has_webcam_nodes(None))


class Runner:
    def __init__(self, returncode=0, stderr="", exc=None):
        self.calls, self.returncode, self.stderr, self.exc = [], returncode, stderr, exc

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(cmd, self.returncode, "", self.stderr)


class ApplyControlsTests(unittest.TestCase):
    CONTROLS = {"exposure_dynamic_framerate": 0, "auto_exposure": 3}

    def test_command_line(self):
        r = Runner()
        self.assertIsNone(ws.apply_controls("/dev/video0", self.CONTROLS, r))
        self.assertEqual(r.calls, [["/usr/bin/v4l2-ctl", "-d", "/dev/video0",
                                    "-c", "exposure_dynamic_framerate=0", "-c", "auto_exposure=3"]])

    def test_failure_is_a_text_not_an_exception(self):
        err = ws.apply_controls("/dev/video0", self.CONTROLS, Runner(returncode=1, stderr="VIDIOC_S_EXT_CTRLS: failed\n"))
        self.assertIn("/dev/video0", err)
        self.assertIn("VIDIOC_S_EXT_CTRLS: failed", err)

    def test_missing_v4l2_ctl(self):
        err = ws.apply_controls("/dev/video0", self.CONTROLS, Runner(exc=FileNotFoundError("v4l2-ctl")))
        self.assertIn("not installed", err)

    def test_timeout_and_other_errors(self):
        err = ws.apply_controls("/dev/video0", self.CONTROLS,
                                Runner(exc=subprocess.TimeoutExpired("v4l2-ctl", 10)))
        self.assertIn("v4l2-ctl failed", err)

    def test_no_controls_runs_nothing(self):
        r = Runner()
        self.assertIsNone(ws.apply_controls("/dev/video0", {}, r))
        self.assertEqual(r.calls, [])


class DefaultControlsTests(unittest.TestCase):
    def test_default_is_fixed_exposure_in_the_right_order(self):
        self.assertEqual(list(ws.DEFAULT_CONTROLS.items()),
                         [("exposure_dynamic_framerate", 0), ("auto_exposure", 1),
                          ("exposure_time_absolute", 312), ("gain", 128), ("sharpness", 128)])
        r = Runner()
        ws.apply_controls("/dev/video0", ws.DEFAULT_CONTROLS, r)
        self.assertEqual(r.calls[0][3:], ["-c", "exposure_dynamic_framerate=0", "-c", "auto_exposure=1",
                                          "-c", "exposure_time_absolute=312", "-c", "gain=128", "-c", "sharpness=128"])


class ApplyToWebcamsTests(Base):
    def test_applies_to_each_webcam_found_without_writing(self):
        by_id = fake_dev(self.root, BOTH)
        template = json.loads(TEMPLATE_PATH.read_text())
        r = Runner()
        problems, errors = ws.apply_to_webcams(template, {"auto_exposure": 3}, by_id, r)
        self.assertEqual((problems, errors), ([], []))
        self.assertEqual([c[1:3] for c in r.calls], [["-d", "/dev/video0"], ["-d", "/dev/video2"]])
        self.assertTrue(all(c[-2:] == ["-c", "auto_exposure=3"] for c in r.calls))
        self.assertIn("Serial", json.dumps(template))       # the template itself is untouched

    def test_missing_webcam_is_a_problem_and_errors_are_collected(self):
        by_id = fake_dev(self.root, {C920 % ("5D87D76F", 0): "video2"})
        problems, errors = ws.apply_to_webcams(json.loads(TEMPLATE_PATH.read_text()), {"gain": 1}, by_id,
                                               Runner(returncode=1, stderr="boom\n"))
        self.assertEqual(problems, ["webcam ACA0382F is not plugged in"])
        self.assertEqual(len(errors), 1)
        self.assertIn("boom", errors[0])

    def test_never_raises(self):
        self.assertEqual(ws.apply_to_webcams(None, {"gain": 1}, "/nonexistent", Runner())[1], [])


class PrepareAndCliTests(Base):
    def test_prepare_writes_config_and_applies_controls_to_found_webcams(self):
        by_id = fake_dev(self.root, {C920 % ("5D87D76F", 0): "video2"})
        out, r = self.root / "out" / "resolved.json", Runner()
        problems, errors = ws.prepare(TEMPLATE_PATH, out, None, by_id, r)
        self.assertEqual(problems, ["webcam ACA0382F is not plugged in"])
        self.assertEqual(errors, [])
        self.assertEqual(len(r.calls), 1)
        self.assertIn(self.dev(2).replace(str(self.root / "dev"), "/dev"), r.calls[0])     # /dev/video2
        written = json.loads(out.read_text())
        self.assertEqual(written["nodes"][2]["Camera"]["index"], 2)

    def test_prepare_collects_control_errors(self):
        by_id = fake_dev(self.root, BOTH)
        problems, errors = ws.prepare(TEMPLATE_PATH, self.root / "o.json", {"a": 1}, by_id, Runner(returncode=2))
        self.assertEqual(problems, [])
        self.assertEqual(len(errors), 2)

    def test_cli_exit_code(self):
        by_id = fake_dev(self.root, {C920 % ("5D87D76F", 0): "video2"})
        out = self.root / "o.json"
        # no v4l2-ctl run is faked here: a missing/failing v4l2-ctl must not raise, only the missing webcam decides
        self.assertEqual(ws.main([str(TEMPLATE_PATH), str(out), "--by-id-dir", str(by_id)]), 1)
        self.assertTrue(out.exists())
        by_id2 = self.root / "dev2" / "by-id"
        self.assertEqual(ws.main([str(TEMPLATE_PATH), str(out), "--by-id-dir", str(by_id2)]), 1)


if __name__ == "__main__":
    unittest.main()

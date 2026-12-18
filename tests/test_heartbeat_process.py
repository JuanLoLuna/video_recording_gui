"""backend/heartbeat_process.py (no Qt, no DAQ): command, validation, state file, and a real --fake heartbeat."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import heartbeat_process as hp  # noqa: E402

# Sleeve's heartbeat.py for the integration test: SLEEVE_HEARTBEAT_PY, else a Sleeve checkout next to this repo.
SCRIPT = Path(os.environ.get("SLEEVE_HEARTBEAT_PY")
              or Path(__file__).resolve().parents[1].parent / "Sleeve" / "sync-service" / "heartbeat.py")


class CommandAndValidation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.script = Path(self.tmp.name) / "heartbeat.py"
        self.script.write_text("")
        self.s = hp.HeartbeatSettings(script_path=str(self.script), out_dir=self.tmp.name)

    def test_defaults_valid(self):
        self.assertEqual(hp.validate(self.s), [])

    def test_command_one_line(self):
        c = hp.build_command(self.s)
        self.assertEqual(c[0], sys.executable)
        self.assertEqual(c[c.index("--line") + 1], "Dev1/port0/line0")
        self.assertEqual(c[c.index("--lines-available") + 1], "1")
        self.assertEqual(c[c.index("--min-interval") + 1], "8.0")
        self.assertNotIn("--line2", c)
        self.assertNotIn("--fake", c)

    def test_command_three_lines_fake(self):
        self.s.lines_available, self.s.line2, self.s.line3, self.s.fake = 3, "port0/line1", "port0/line2", True
        c = hp.build_command(self.s)
        self.assertEqual(c[c.index("--line2") + 1], "Dev1/port0/line1")
        self.assertEqual(c[c.index("--line3") + 1], "Dev1/port0/line2")
        self.assertIn("--fake", c)

    def test_errors(self):
        self.s.min_interval_s, self.s.max_interval_s = 12, 8
        self.s.lines_available = 2
        self.s.script_path = "/nonexistent/heartbeat.py"
        errs = " | ".join(hp.validate(self.s))
        self.assertIn("not found", errs)
        self.assertIn("larger than maximum", errs)
        self.assertIn("line 2 is required", errs)

    def test_settings_roundtrip(self):
        self.s.line2, self.s.fake = "port0/line1", True
        self.assertEqual(hp.HeartbeatSettings.from_dict(self.s.to_dict()), self.s)
        self.assertEqual(hp.HeartbeatSettings.from_dict({"bogus": 1, "device": "Dev2"}).device, "Dev2")


class StateFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctl = hp.HeartbeatController(Path(self.tmp.name) / "sub" / "state.json")

    def _state(self, pid):
        return hp.HeartbeatState(pid=pid, argv=["x"], settings={}, out_dir=self.tmp.name,
                                 console_log=str(Path(self.tmp.name) / "c.txt"), started_wall_iso="t")

    def test_roundtrip_alive(self):
        self.ctl._write_state(self._state(os.getpid()))
        self.assertEqual(self.ctl.running().pid, os.getpid())

    def test_stale_pid_removed(self):
        self.ctl._write_state(self._state(4242))
        with mock.patch.object(hp, "pid_alive", return_value=False):
            self.assertIsNone(self.ctl.running())
        self.assertFalse(self.ctl.state_path.exists())

    def test_corrupt_state_is_none(self):
        self.ctl.state_path.parent.mkdir(parents=True)
        self.ctl.state_path.write_text("{not json")
        self.assertIsNone(self.ctl.running())

    def test_windows_stop_path_mocked(self):
        self.ctl._write_state(self._state(4242))
        alive = iter([True, True, False, False])
        with mock.patch.object(hp, "_IS_WINDOWS", True), \
                mock.patch.object(hp, "_win_heartbeat_mutex_exists", return_value=True), \
                mock.patch.object(hp, "_win_set_stop_event", return_value=True) as ev, \
                mock.patch.object(hp, "pid_alive", side_effect=lambda p: next(alive, False)):
            r = self.ctl.stop(timeout_s=2)
        ev.assert_called_once()
        self.assertTrue(r.stopped)
        self.assertFalse(self.ctl.state_path.exists())

    def test_windows_reused_pid_is_not_a_heartbeat(self):
        # the pid is alive but no heartbeat holds the mutex: a reused pid, so the state file is stale
        self.ctl._write_state(self._state(os.getpid()))
        with mock.patch.object(hp, "_IS_WINDOWS", True), \
                mock.patch.object(hp, "pid_alive", return_value=True), \
                mock.patch.object(hp, "_win_heartbeat_mutex_exists", return_value=False):
            self.assertIsNone(self.ctl.running())
        self.assertFalse(self.ctl.state_path.exists())


@unittest.skipUnless(SCRIPT.is_file() and sys.platform != "win32", "needs heartbeat.py (POSIX SIGTERM path)")
class RealHeartbeat(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctl = hp.HeartbeatController(Path(self.tmp.name) / "state.json")
        self.s = hp.HeartbeatSettings(script_path=str(SCRIPT), out_dir=str(Path(self.tmp.name) / "logs"),
                                      min_interval_s=0.3, max_interval_s=0.5, fake=True,
                                      device="DevX", led_line="port0/line4")
        self.addCleanup(lambda: self.ctl.stop(timeout_s=5, force=True))

    def test_start_find_stop(self):
        st = self.ctl.start(self.s)
        self.assertEqual(self.ctl.running().pid, st.pid)
        # a second controller (restarted GUI) finds it through the state file
        self.assertEqual(hp.HeartbeatController(self.ctl.state_path).running().pid, st.pid)
        path = self.ctl.log_path()
        self.assertTrue(path and path.name.startswith("heartbeat_") and path.suffix == ".jsonl")
        time.sleep(1.0)
        h = hp.read_header(path)
        self.assertEqual(h["rec"], "header")
        self.assertEqual(h["sink"]["line"], "DevX/port0/line4")
        self.assertEqual(h["config"]["min_interval_s"], 0.3)
        self.assertEqual(h["config"]["max_interval_s"], 0.5)
        self.assertEqual(h["config"]["lines_available"], 1)
        r = self.ctl.stop(timeout_s=10)
        self.assertTrue(r.stopped, r.message)
        self.assertTrue(r.stop_record, r.message)
        self.assertEqual(json.loads(path.read_text().splitlines()[-1])["rec"], "stop")
        self.assertIsNone(self.ctl.running())

    def test_second_start_refused(self):
        self.ctl.start(self.s)
        with self.assertRaises(hp.HeartbeatError) as cm:
            self.ctl.start(self.s)
        self.assertIn("already running", str(cm.exception))

    def test_bad_args_exit_reported(self):
        self.s.script_path = str(Path(self.tmp.name) / "fail.py")
        Path(self.s.script_path).write_text("import sys; print('boom'); sys.exit(3)\n")
        with self.assertRaises(hp.HeartbeatError) as cm:
            self.ctl.start(self.s)
        self.assertIn("code 3", str(cm.exception))
        self.assertIn("boom", str(cm.exception))
        self.assertIsNone(self.ctl.running())


if __name__ == "__main__":
    unittest.main()

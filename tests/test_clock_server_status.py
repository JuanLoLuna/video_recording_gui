"""clock_server_status with a mocked subprocess (no PowerShell needed)."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import clock_server_status as cs

BASE = {"running": True, "pid": 4321, "started": "2026-12-01T09:00:00+00:00", "build": "b1", "port_ok": True,
        "clients": [{"address": "192.168.1.20", "connections": 2}, {"address": "192.168.1.21", "connections": 1}],
        "task_registered": True, "task_state": "Running", "leftovers": [], "log_file": "C:\\x\\log.txt",
        "log_tail": ["a", "b", "c", "d", "e", "f", "g"], "healthy": True}


def completed(d, code=0, raw=None):
    return mock.Mock(stdout=raw if raw is not None else json.dumps(d), returncode=code)


class Parse(unittest.TestCase):
    def test_green(self):
        r = cs.parse_status(json.dumps(BASE), 0)
        self.assertEqual(r.level, "green")
        for part in ("up since", "pid 4321", "2 clients", "192.168.1.20", "192.168.1.21", "task Running"):
            self.assertIn(part, r.text)
        self.assertIn("C:\\x\\log.txt", r.tooltip)
        self.assertIn("g", r.tooltip.splitlines()[-1])
        self.assertNotIn("\na\n", r.tooltip + "\n")      # only the last few lines

    def test_orange_reasons(self):
        r = cs.parse_status(json.dumps(dict(BASE, port_ok=False, healthy=False)), 1)
        self.assertEqual(r.level, "orange")
        self.assertIn("port not ok", r.text)
        r = cs.parse_status(json.dumps(dict(BASE, leftovers=[{"pid": 9}], healthy=False)), 1)
        self.assertIn("1 leftover process", r.text)
        r = cs.parse_status(json.dumps(dict(BASE, task_registered=False, task_state=None, healthy=False)), 1)
        self.assertIn("task not registered", r.text)

    def test_single_client_object_and_no_clients(self):
        r = cs.parse_status(json.dumps(dict(BASE, clients={"address": "1.2.3.4", "connections": 1})), 0)
        self.assertIn("1 client (1.2.3.4)", r.text)
        self.assertIn("no clients", cs.parse_status(json.dumps(dict(BASE, clients=[])), 0).text)

    def test_healthy_with_no_device_is_orange(self):
        # At least one device is expected during a session: a healthy server with none is orange.
        r = cs.parse_status(json.dumps(dict(BASE, clients=[])), 0)
        self.assertEqual(r.level, "orange")
        self.assertIn("no device connected (at least one expected)", r.text)
        one = cs.parse_status(json.dumps(dict(BASE, clients=[{"address": "1.2.3.4"}])), 0)
        self.assertEqual(one.level, "green")

    def test_red(self):
        r = cs.parse_status(json.dumps(dict(BASE, running=False, healthy=False)), 1)
        self.assertEqual(r.level, "red")
        self.assertIn("NOT running", r.text)

    def test_bad_json_grey(self):
        r = cs.parse_status("garbage", 0)
        self.assertEqual(r.level, "grey")
        self.assertIn("bad JSON", r.text)


class ClientCount(unittest.TestCase):
    def count(self, **over):
        return cs.client_count(cs.parse_status(json.dumps(dict(BASE, **over)), 0))

    def test_counts_running_clients(self):
        self.assertEqual(self.count(clients=[]), 0)
        self.assertEqual(self.count(clients=[{"address": "a"}]), 1)
        self.assertEqual(self.count(clients=[{"address": "a"}, {"address": "b"}, {"address": "c"}]), 3)

    def test_single_dict_and_non_dict_entries(self):
        self.assertEqual(self.count(clients={"address": "a"}), 1)
        self.assertEqual(self.count(clients=[{"address": "a"}, "junk", 7, None]), 1)

    def test_none_when_not_running_or_no_data(self):
        self.assertIsNone(self.count(running=False))
        self.assertIsNone(cs.client_count(cs.ClockServerStatus("grey", "checking…")))
        self.assertIsNone(cs.client_count(cs.parse_status("not json", 1)))
        self.assertIsNone(cs.client_count(cs.run_status("x", platform="linux")))


class Run(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.script = str(Path(t.name) / "sleeve-clock.ps1")
        Path(self.script).write_text("")

    def run_(self, **kw):
        return cs.run_status(self.script, platform="win32", **kw)

    def test_command_and_green(self):
        with mock.patch("subprocess.run", return_value=completed(BASE)) as m:
            r = self.run_()
        self.assertEqual(r.level, "green")
        cmd = m.call_args[0][0]
        self.assertEqual(cmd[:6], ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", self.script])
        self.assertEqual(cmd[6:], ["status", "-Json"])
        self.assertEqual(m.call_args[1]["timeout"], 10.0)

    def test_exit_1_json_is_orange_or_red(self):
        with mock.patch("subprocess.run", return_value=completed(dict(BASE, port_ok=False, healthy=False), 1)):
            self.assertEqual(self.run_().level, "orange")
        with mock.patch("subprocess.run", return_value=completed(dict(BASE, running=False, healthy=False), 1)):
            self.assertEqual(self.run_().level, "red")

    def test_grey_cases(self):
        self.assertIn("not Windows", cs.run_status(self.script, platform="linux").text)
        self.assertIn("not set", cs.run_status("", platform="win32").text)
        self.assertIn("not found", cs.run_status(self.script + ".missing", platform="win32").text)
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            self.assertIn("powershell not found", self.run_().text)
        with mock.patch("subprocess.run", side_effect=subprocess.TimeoutExpired("powershell", 10)):
            self.assertIn("timed out", self.run_().text)
        with mock.patch("subprocess.run", return_value=completed(None, 0, raw="")):
            self.assertIn("bad JSON", self.run_().text)

    def test_default_script_path(self):
        p = cs.default_script_path("/r/Sleeve/sync-service/heartbeat.py")
        self.assertEqual(Path(p), Path("/r/Sleeve/zoom-scrape/sleeve-clock.ps1"))
        self.assertEqual(cs.default_script_path(""), "")


if __name__ == "__main__":
    unittest.main()

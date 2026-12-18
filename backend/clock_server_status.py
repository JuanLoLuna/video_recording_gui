"""Status of Sleeve's clock server (server.exe) via ``sleeve-clock.ps1 status -Json`` (no Qt).
Tests: tests/test_clock_server_status.py.  Level: green healthy, orange running but not healthy,
red not running, grey status not available (reason in the text)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

GREY, GREEN, ORANGE, RED = "grey", "green", "orange", "red"
TIMEOUT_S = 10.0


@dataclass
class ClockServerStatus:
    level: str
    text: str
    tooltip: str = ""
    data: dict = field(default_factory=dict)


def default_script_path(heartbeat_py: str) -> str:
    """<Sleeve root>/zoom-scrape/sleeve-clock.ps1 for <Sleeve root>/sync-service/heartbeat.py ('' if unset)."""
    if not heartbeat_py:
        return ""
    root = os.path.dirname(os.path.dirname(os.path.abspath(heartbeat_py)))
    return os.path.join(root, "zoom-scrape", "sleeve-clock.ps1")


def _clock(iso) -> str:
    try:
        d = datetime.fromisoformat(str(iso))
        return (d.astimezone() if d.tzinfo else d).strftime("%H:%M:%S")
    except (ValueError, TypeError):
        return "?"


def _as_list(v) -> list:
    if v is None or v == "":
        return []
    return v if isinstance(v, list) else [v]


def _client_dicts(d: dict) -> list:
    return [c for c in _as_list(d.get("clients")) if isinstance(c, dict)]


def client_count(status: "ClockServerStatus") -> Optional[int]:
    """Number of devices connected to the clock server; None when unknown (not running or no status data)."""
    d = status.data
    if not d or not d.get("running"):
        return None
    return len(_client_dicts(d))


def _grey(why: str) -> ClockServerStatus:
    return ClockServerStatus(GREY, "Clock server: status not available (%s)" % why)


def run_status(script_path: str, timeout_s: float = TIMEOUT_S, platform: Optional[str] = None) -> ClockServerStatus:
    """Blocking (up to timeout_s): call from a worker thread."""
    if (platform or sys.platform) != "win32":
        return _grey("not Windows")
    if not script_path:
        return _grey("sleeve-clock.ps1 path not set")
    if not os.path.isfile(script_path):
        return _grey("sleeve-clock.ps1 not found: %s" % script_path)
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path, "status", "-Json"]
    kw = {}
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, **kw)
    except FileNotFoundError:
        return _grey("powershell not found")
    except subprocess.TimeoutExpired:
        return _grey("timed out after %g s" % timeout_s)
    except OSError as exc:
        return _grey("could not run powershell: %s" % exc)
    return parse_status(p.stdout, p.returncode)


def parse_status(stdout: str, returncode: int = 0) -> ClockServerStatus:
    try:
        d = json.loads((stdout or "").lstrip("﻿"))   # Windows PowerShell may prefix a byte-order mark
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except (ValueError, TypeError):
        return _grey("bad JSON from sleeve-clock.ps1 (exit code %s)" % returncode)
    tail = [str(x) for x in _as_list(d.get("log_tail"))][-5:]
    tip = ["Clock server status (sleeve-clock.ps1 status -Json), exit code %s" % returncode,
           "log file: %s" % (d.get("log_file") or "-")] + (["last log lines:"] + tail if tail else [])
    tooltip = "\n".join(tip)
    if not d.get("running"):
        return ClockServerStatus(RED, "Clock server: NOT running", tooltip, d)
    clients = _client_dicts(d)
    addrs = [str(c.get("address", "?")) for c in clients]
    parts = ["Clock server: up since %s (pid %s)" % (_clock(d.get("started")), d.get("pid", "?")),
             ("%d client%s (%s)" % (len(addrs), "" if len(addrs) == 1 else "s", ", ".join(addrs)))
             if addrs else "no clients",
             "task %s" % (d.get("task_state") or "not registered")]
    problems = []
    if not d.get("port_ok"):
        problems.append("port not ok")
    left = _as_list(d.get("leftovers"))
    if left:
        problems.append("%d leftover process%s" % (len(left), "" if len(left) == 1 else "es"))
    if d.get("task_registered") is False or not d.get("task_state"):
        problems.append("task not registered")
    healthy = bool(d.get("healthy")) and returncode == 0
    if healthy and not clients:
        # At least one device (a phone or the camera computer) is expected during a session (Juan, 2026-12-01).
        return ClockServerStatus(ORANGE, " · ".join(parts) + " · no device connected (at least one expected)",
                                 tooltip, d)
    if healthy:
        return ClockServerStatus(GREEN, " · ".join(parts), tooltip, d)
    if not problems:
        problems.append("not healthy")
    return ClockServerStatus(ORANGE, " · ".join(parts) + " · NOT healthy: " + ", ".join(problems), tooltip, d)

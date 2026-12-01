"""Qt-free logic for the heartbeat strip and settings of the main window (tests: tests/test_heartbeat_status.py)."""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from backend.heartbeat_process import HeartbeatSettings

DEFAULT_SETTINGS_PATH = Path.home() / ".sleeve" / "heartbeat_gui_settings.json"

GREY, GREEN, ORANGE, RED = "grey", "green", "orange", "red"


def _fmt_s(v) -> str:
    try:
        return "%g" % float(v)
    except (TypeError, ValueError):
        return "?"


def started_clock(started_wall_iso: str) -> str:
    """HH:MM:SS local time of the start (the ISO string is UTC); '?' if unreadable."""
    try:
        return datetime.fromisoformat(started_wall_iso).astimezone().strftime("%H:%M:%S")
    except (ValueError, TypeError):
        return "?"


def running_text(state, header: Optional[dict], log_path=None, found_earlier: bool = False) -> str:
    """One line for a running heartbeat.  The line and intervals come from the log header (what heartbeat.py
    actually runs with); until the header is readable the settings in the state file are shown, marked 'unconfirmed'."""
    header = header or {}
    line = (header.get("sink") or {}).get("line")
    cfg = header.get("config") or {}
    lo, hi = cfg.get("min_interval_s"), cfg.get("max_interval_s")
    parts = ["Heartbeat: running since %s (pid %d)" % (started_clock(state.started_wall_iso), state.pid)]
    if line is not None and lo is not None and hi is not None:
        parts.append("line %s" % line)
        parts.append("%s-%s s" % (_fmt_s(lo), _fmt_s(hi)))
    else:
        s = state.settings or {}
        parts.append("line %s/%s, %s-%s s (not yet confirmed by the log)"
                     % (s.get("device", "?"), s.get("led_line", "?"),
                        _fmt_s(s.get("min_interval_s")), _fmt_s(s.get("max_interval_s"))))
    if log_path:
        parts.append(os.path.basename(str(log_path)))
    text = " · ".join(parts)
    if found_earlier:
        text += " (found running, started by an earlier GUI session)"
    return text


def status_for(busy: Optional[str], state, header: Optional[dict] = None, log_path=None,
               error: str = "", found_earlier: bool = False) -> tuple[str, str]:
    """(colour, text).  busy is None, 'starting' or 'stopping'."""
    if busy == "starting":
        return ORANGE, "Heartbeat: starting…"
    if busy == "stopping":
        return ORANGE, "Heartbeat: stopping…"
    if error:
        first = error.strip().splitlines()[0] if error.strip() else error
        return RED, "Heartbeat error: %s" % first
    if state is not None:
        return GREEN, running_text(state, header, log_path, found_earlier)
    return GREY, "Heartbeat: stopped"


def stop_summary(result) -> str:
    """Plain sentence about a StopResult."""
    if not result.stopped:
        return result.message
    if result.stop_record is True:
        return "Heartbeat stopped; the log ends with a stop record."
    if result.stop_record is False:
        return "Heartbeat stopped, but the log has NO stop record (%s)." % (result.log_path or "log not found")
    return "Heartbeat stopped; no log file was found to check for a stop record."


# ---------------------------------------------------------------- settings file
def settings_from_fields(d: dict) -> HeartbeatSettings:
    """Settings from the widget values; lines 2 and 3 are dropped beyond 'lines available'."""
    s = HeartbeatSettings.from_dict(d)
    if s.lines_available < 2:
        s.line2 = ""
    if s.lines_available < 3:
        s.line3 = ""
    return s


def load_settings(path=None) -> HeartbeatSettings:
    try:
        d = json.loads(Path(path or DEFAULT_SETTINGS_PATH).read_text(encoding="utf-8"))
        return HeartbeatSettings.from_dict(d if isinstance(d, dict) else None)
    except (OSError, ValueError):
        return HeartbeatSettings()


def save_settings(s: HeartbeatSettings, path=None) -> None:
    p = Path(path or DEFAULT_SETTINGS_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(s.to_dict(), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)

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


def _ago(s: float) -> str:
    s = max(0.0, float(s))
    if s < 90:
        return "%d s" % round(s)
    if s < 5400:
        return "%d min" % round(s / 60)
    return "%.1f h" % (s / 3600)


def max_interval_s(state, header: Optional[dict]) -> Optional[float]:
    """The maximum pulse interval: from the log header, else from the settings in the state file."""
    for v in (((header or {}).get("config") or {}).get("max_interval_s"),
              (getattr(state, "settings", None) or {}).get("max_interval_s")):
        try:
            return float(v)
        except (TypeError, ValueError):
            pass
    return None


def pulse_text(summary, max_interval: Optional[float]) -> tuple[str, bool]:
    """(' · N pulses · last 3 s ago[ · K errors (last: ...)]', needs_attention) for a running heartbeat.
    Attention (orange): errors > 0, or no pulse for more than 2 x max interval + 5 s."""
    if summary is None:
        return "", False
    attention = False
    text = " · %d pulse%s" % (summary.pulses, "" if summary.pulses == 1 else "s")
    ago = summary.seconds_since_last_pulse
    if ago is None:
        text += " · no pulse yet"
    else:
        text += " · last %s ago" % _ago(ago)
        if max_interval is not None and ago > 2 * max_interval + 5:
            text += " · no pulse for %s" % _ago(ago)
            attention = True
    if summary.errors > 0:
        text += " · %d error%s (last: %s)" % (summary.errors, "" if summary.errors == 1 else "s",
                                              summary.last_error or "?")
        attention = True
    if summary.line3_state == "down":
        text += " · line 3 down"
        attention = True
    return text, attention


ERROR_TAIL_LINES = 6


def error_text(error: str) -> str:
    """The error as shown in the heartbeat strip: its first line, plus the last lines of the heartbeat's console
    (start errors carry them after "Console tail:"), so the reason is visible where the heartbeat is shown."""
    lines = [ln.strip() for ln in error.strip().splitlines()]
    if not lines:
        return "Heartbeat error"
    tail = [ln for ln in lines[1:] if ln and ln != "Console tail:"][-ERROR_TAIL_LINES:]
    return "\n".join(["Heartbeat error: %s" % error_first_line(error)] + ["    " + ln for ln in tail])


def error_first_line(error: str) -> str:
    """One line for the window's top status line (the details stay in the heartbeat strip)."""
    lines = error.strip().splitlines()
    first = lines[0].strip() if lines else "error"
    return first[: -len("Console tail:")].rstrip() if first.endswith("Console tail:") else first


def status_for(busy: Optional[str], state, header: Optional[dict] = None, log_path=None,
               error: str = "", found_earlier: bool = False, summary=None) -> tuple[str, str]:
    """(colour, text).  busy is None, 'starting' or 'stopping'.  summary: HeartbeatLogSummary or None."""
    if busy == "starting":
        return ORANGE, "Heartbeat: starting…"
    if busy == "stopping":
        return ORANGE, "Heartbeat: stopping…"
    if error:
        return RED, error_text(error)
    if state is not None:
        text = running_text(state, header, log_path, found_earlier)
        extra, attention = pulse_text(summary, max_interval_s(state, header))
        if extra:
            # keep the "(found running ...)" note last
            note = " (found running, started by an earlier GUI session)"
            text = (text[:-len(note)] + extra + note) if text.endswith(note) else text + extra
        return (ORANGE if attention else GREEN), text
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


CLOCK_KEY = "clock_script_path"     # GUI-only field in the same file (heartbeat.py does not use it)


def load_clock_script_path(path=None) -> str:
    try:
        d = json.loads(Path(path or DEFAULT_SETTINGS_PATH).read_text(encoding="utf-8"))
        v = d.get(CLOCK_KEY) if isinstance(d, dict) else ""
        return v if isinstance(v, str) else ""
    except (OSError, ValueError):
        return ""


def save_settings(s: HeartbeatSettings, path=None, clock_script_path: Optional[str] = None) -> None:
    """clock_script_path None keeps the value already in the file."""
    p = Path(path or DEFAULT_SETTINGS_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    d = s.to_dict()
    d[CLOCK_KEY] = load_clock_script_path(p) if clock_script_path is None else clock_script_path
    tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def save_clock_script_path(value: str, path=None) -> None:
    """Change only the clock script field of the settings file (other fields kept as they are)."""
    p = Path(path or DEFAULT_SETTINGS_PATH)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        d = d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        d = {}
    d[CLOCK_KEY] = value
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)

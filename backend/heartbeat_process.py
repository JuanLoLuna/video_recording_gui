"""Start / stop / find Sleeve's heartbeat (sync-service/heartbeat.py) as a detached process (no Qt).

The heartbeat pulses an NI DAQ line that drives an LED and logs every pulse to a jsonl file.  It must keep
running when the GUI closes or crashes, so it is launched detached and a state file (default
~/.sleeve/heartbeat_state.json) lets a restarted GUI find it again.  Tests: tests/test_heartbeat_process.py.

Windows: heartbeat.py holds the mutex ``Local\\SleeveHeartbeat`` (a second copy exits with code 3) and
waits on the manual-reset event ``Local\\SleeveHeartbeatStop``; setting it makes it write its "stop"
record and exit 0.  POSIX: SIGTERM does the same.  All Windows ctypes calls are in small ``_win_*``
functions so tests can mock them."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

STOP_EVENT_NAME = "Local\\SleeveHeartbeatStop"
MUTEX_NAME = "Local\\SleeveHeartbeat"
EXIT_ALREADY_RUNNING = 3
EXIT_BAD_ARGS = 2
DEFAULT_STATE_PATH = Path.home() / ".sleeve" / "heartbeat_state.json"
_IS_WINDOWS = sys.platform == "win32"
_LOG_RE = re.compile(r"^log\s+(.+?)\s*$", re.MULTILINE)


class HeartbeatError(RuntimeError):
    pass


@dataclass
class HeartbeatSettings:
    script_path: str = ""
    python_exe: str = field(default_factory=lambda: sys.executable)
    device: str = "Dev1"
    led_line: str = "port0/line0"
    lines_available: int = 1
    line2: str = ""
    line3: str = ""
    min_interval_s: float = 8.0
    max_interval_s: float = 12.0
    out_dir: str = ""
    fake: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "HeartbeatSettings":
        d = d or {}
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names and v is not None})


@dataclass
class HeartbeatState:
    pid: int
    argv: list
    settings: dict
    out_dir: str
    console_log: str
    started_wall_iso: str

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "HeartbeatState":
        return cls(pid=int(d["pid"]), argv=list(d.get("argv", [])), settings=dict(d.get("settings", {})),
                   out_dir=str(d.get("out_dir", "")), console_log=str(d.get("console_log", "")),
                   started_wall_iso=str(d.get("started_wall_iso", "")))


@dataclass
class StopResult:
    stopped: bool            # the process is gone
    forced: bool = False     # it had to be killed (force=True)
    stop_record: Optional[bool] = None   # last jsonl record is "stop" (None = no log found)
    log_path: str = ""
    message: str = ""


# ---------------------------------------------------------------- settings -> command line
def validate(s: HeartbeatSettings) -> list[str]:
    errs = []
    if not s.script_path or not os.path.isfile(s.script_path):
        errs.append("heartbeat.py not found: %r" % (s.script_path,))
    if not s.python_exe or not os.path.exists(s.python_exe):
        errs.append("Python executable not found: %r" % (s.python_exe,))
    if not s.device.strip():
        errs.append("DAQ device name is empty (for example Dev1)")
    if not s.led_line.strip():
        errs.append("LED line is empty (for example port0/line0)")
    if s.lines_available not in (1, 2, 3):
        errs.append("lines available must be 1, 2 or 3")
    if s.lines_available >= 2 and not s.line2.strip():
        errs.append("line 2 is required when 2 or more lines are available")
    if s.lines_available >= 3 and not s.line3.strip():
        errs.append("line 3 is required when 3 lines are available")
    if s.min_interval_s <= 0:
        errs.append("minimum interval must be greater than 0 s")
    if s.min_interval_s > s.max_interval_s:
        errs.append("minimum interval (%g s) is larger than maximum interval (%g s)"
                    % (s.min_interval_s, s.max_interval_s))
    if not s.out_dir:
        errs.append("log folder is not set")
    return errs


def build_command(s: HeartbeatSettings) -> list[str]:
    cmd = [s.python_exe, "-u", str(s.script_path), "--line", "%s/%s" % (s.device, s.led_line),
           "--lines-available", str(s.lines_available)]
    if s.lines_available >= 2 and s.line2:
        cmd += ["--line2", "%s/%s" % (s.device, s.line2)]
    if s.lines_available >= 3 and s.line3:
        cmd += ["--line3", "%s/%s" % (s.device, s.line3)]
    cmd += ["--min-interval", repr(float(s.min_interval_s)), "--max-interval", repr(float(s.max_interval_s)),
            "--out", str(s.out_dir)]
    if s.fake:
        cmd.append("--fake")
    return cmd


# ---------------------------------------------------------------- OS calls (mock these in tests)
def _k32():
    """kernel32 with argument/return types set (64-bit handles must not be truncated to int)."""
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.GetExitCodeProcess.restype = wintypes.BOOL
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.OpenEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.OpenMutexW.restype = wintypes.HANDLE
    k.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k.SetEvent.restype = wintypes.BOOL
    k.SetEvent.argtypes = [wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _win_pid_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes
    k32 = _k32()
    h = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259                    # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _win_heartbeat_mutex_exists() -> bool:
    """True while some heartbeat.py holds its single-copy mutex (guards against a reused pid)."""
    k32 = _k32()
    h = k32.OpenMutexW(0x00100000, False, MUTEX_NAME)   # SYNCHRONIZE
    if not h:
        return False
    k32.CloseHandle(h)
    return True


def _win_set_stop_event() -> bool:
    """True when the named stop event existed and was set."""
    k32 = _k32()
    h = k32.OpenEventW(0x0002, False, STOP_EVENT_NAME)   # EVENT_MODIFY_STATE
    if not h:
        return False
    try:
        return bool(k32.SetEvent(h))
    finally:
        k32.CloseHandle(h)


def _win_kill(pid: int) -> None:
    k32 = _k32()
    h = k32.OpenProcess(0x0001, False, pid)         # PROCESS_TERMINATE
    if h:
        k32.TerminateProcess(h, 1)
        k32.CloseHandle(h)


def heartbeat_alive(pid: int) -> bool:
    """The state file's pid is alive and, on Windows, a heartbeat holds its mutex (a reused pid is not one)."""
    if not pid_alive(pid):
        return False
    return _win_heartbeat_mutex_exists() if _IS_WINDOWS else True


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if _IS_WINDOWS:
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie child of this process counts as gone
    try:
        with open("/proc/%d/stat" % pid) as f:
            if f.read().rsplit(")", 1)[1].split()[0] == "Z":
                return False
    except (OSError, IndexError):
        pass
    return True


def _request_stop(pid: int) -> bool:
    if _IS_WINDOWS:
        return _win_set_stop_event()
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except ProcessLookupError:
        return False


def _kill(pid: int) -> None:
    if _IS_WINDOWS:
        _win_kill(pid)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


# ---------------------------------------------------------------- log files
def read_header(path) -> dict:
    """The first record (rec "header") of a heartbeat jsonl, {} if not readable."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            rec = json.loads(f.readline())
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def last_record(path) -> dict:
    try:
        with open(path, "rb") as f:
            lines = [ln for ln in f.read().splitlines() if ln.strip()]
        return json.loads(lines[-1]) if lines else {}
    except (OSError, ValueError, IndexError):
        return {}


def _tail(path, n=8) -> str:
    try:
        return "\n".join(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


def _logs_in(out_dir) -> list[Path]:
    try:
        return sorted(Path(out_dir).glob("heartbeat_*.jsonl"), key=lambda p: (p.stat().st_mtime, p.name))
    except OSError:
        return []


# ---------------------------------------------------------------- controller
class HeartbeatController:
    def __init__(self, state_path=None):
        self.state_path = Path(state_path) if state_path else DEFAULT_STATE_PATH

    # -- state file
    def _read_state(self) -> Optional[HeartbeatState]:
        try:
            return HeartbeatState.from_dict(json.loads(self.state_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _write_state(self, st: HeartbeatState) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(st.to_dict(), indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.state_path)

    def _remove_state(self) -> None:
        try:
            self.state_path.unlink()
        except OSError:
            pass

    def running(self) -> Optional[HeartbeatState]:
        """The heartbeat this state file points to if its process is alive; a stale state file is deleted."""
        st = self._read_state()
        if st is None:
            self._remove_state() if self.state_path.exists() else None
            return None
        if heartbeat_alive(st.pid):
            return st
        self._remove_state()
        return None

    def log_path(self) -> Optional[Path]:
        """The jsonl of the running (or last started) heartbeat: from its console log, else the newest in out_dir."""
        st = self._read_state()
        if st is None:
            return None
        found = None
        try:
            found = _LOG_RE.findall(Path(st.console_log).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
        if found:
            return Path(found[-1])        # last one: a suspend rollover prints a new "  log" line, regex needs ^log
        try:
            t0 = datetime.fromisoformat(st.started_wall_iso).timestamp() - 2.0
        except ValueError:
            t0 = 0.0
        logs = [p for p in _logs_in(st.out_dir) if p.stat().st_mtime >= t0]   # not an older run's log
        return logs[-1] if logs else None

    # -- start
    def start(self, settings: HeartbeatSettings, wait_s: float = 3.0) -> HeartbeatState:
        errs = validate(settings)
        if errs:
            raise HeartbeatError("; ".join(errs))
        cur = self.running()
        if cur is not None:
            raise HeartbeatError("a heartbeat is already running (pid %d)" % cur.pid)
        out_dir = Path(settings.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        console = out_dir / ("heartbeat_console_%s.txt" % stamp)
        argv = build_command(settings)
        env = dict(os.environ, PYTHONUNBUFFERED="1")
        with open(console, "ab") as out:
            proc = self._popen(argv, out, env)
        st = HeartbeatState(pid=proc.pid, argv=argv, settings=settings.to_dict(), out_dir=str(out_dir),
                            console_log=str(console),
                            started_wall_iso=datetime.now(timezone.utc).isoformat())
        self._write_state(st)          # at once: a GUI that crashes during the wait below can still find it
        deadline = time.monotonic() + wait_s
        while True:
            code = proc.poll()
            if code is not None:
                self._remove_state()
                raise HeartbeatError(self._exit_message(code, console))
            if _LOG_RE.search(_tail(console, 50)):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        return st

    @staticmethod
    def _popen(argv, out, env):
        kw = dict(stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, close_fds=True, env=env)
        if _IS_WINDOWS:
            base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            try:
                return subprocess.Popen(argv, creationflags=base | 0x01000000, **kw)  # CREATE_BREAKAWAY_FROM_JOB
            except PermissionError:      # the parent's job does not allow breakaway
                return subprocess.Popen(argv, creationflags=base, **kw)
        return subprocess.Popen(argv, start_new_session=True, **kw)

    @staticmethod
    def _exit_message(code, console) -> str:
        why = {EXIT_ALREADY_RUNNING: "another heartbeat is already running",
               EXIT_BAD_ARGS: "the DAQ line could not be opened or the arguments are bad"}.get(code, "it stopped")
        return "heartbeat exited with code %s (%s). Console tail:\n%s" % (code, why, _tail(console))

    # -- stop
    def stop(self, timeout_s: float = 15.0, force: bool = False) -> StopResult:
        st = self.running()
        if st is None:
            return StopResult(stopped=True, message="no heartbeat was running")
        log = self.log_path()
        sent = _request_stop(st.pid)
        deadline = time.monotonic() + timeout_s
        while pid_alive(st.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        forced = False
        if pid_alive(st.pid):
            if not force:
                return StopResult(stopped=False, log_path=str(log or ""),
                                  message="heartbeat (pid %d) did not exit within %g s%s"
                                          % (st.pid, timeout_s, "" if sent else " (stop request could not be sent)"))
            _kill(st.pid)
            forced = True
            t_end = time.monotonic() + 5
            while pid_alive(st.pid) and time.monotonic() < t_end:
                time.sleep(0.05)
            if pid_alive(st.pid):
                return StopResult(stopped=False, forced=True, log_path=str(log or ""),
                                  message="heartbeat (pid %d) could not be killed" % st.pid)
        self._remove_state()
        rec = last_record(log) if log else {}
        has_stop = (rec.get("rec") == "stop") if log else None
        return StopResult(stopped=True, forced=forced, stop_record=has_stop, log_path=str(log or ""),
                          message="stopped" + (" (killed)" if forced else "")
                                  + ("" if has_stop else "; WARNING: the log has no stop record"))

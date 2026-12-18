"""Pure logic for satellite_window.py (no Qt, no thalamus): settings, status colour, clock-log tail fit,
label choice, result formatting.  Tests: tests/test_window_logic.py (system python3)."""
from __future__ import annotations

import collections
import csv
import itertools
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import clock_logger  # noqa: E402
import preview_logic as _pl  # noqa: E402
import status_panel_logic as sp  # noqa: E402

SETTINGS_PATH = _HERE / "configs" / "window.local.json"
DEFAULT_CERTS = _HERE / "certs"
DEFAULTS = {
    "network": "cable",
    "satellite_address_cable": "192.168.50.10",
    "satellite_address_router": "",
    "satellite_address": "192.168.50.10",      # always derived: the chosen network's address
    "output_dir": "C:/thalamus_recordings/satellite",
    "serial": "ACA0382F",
    "satellite_node_prefix": "webcam",   # satellite camera nodes are <prefix>1, <prefix>2, ... ("thorcam" for the Thorlabs cameras)
    "expected_fps": 30,
    "clock_log_port": 50061,
    "clock_label": "",
    "receiver_address": "localhost:50070",
    "certs_dir": "",
    "start_receiver": True,
    "show_thalamus_window": False,
    "start_clock_server": True,
    "receiver_config_template": "configs/receiver.json",
    "clock_server_port": 50050,
    "preview_max_fps": 1,
    "preview_enabled": True,
    "details_open": False,            # the "Details" section at the bottom of the window is open
}
NETWORKS = ("cable", "router")
NETWORK_NAMES = {"cable": "Cable", "router": "Router (Wi-Fi)"}
CABLE_PREFIX = "192.168.50."
CONNECTION_KEYS = ("network", "satellite_address_cable", "satellite_address_router", "satellite_address")
PREFERRED_LABEL = "router"
CLOCK_TAIL_S = 120          # seconds of clock-log rows kept for the fit
STALE_CLOCK_S = 10.0        # newest clock sample older than this -> orange
STALL_S = 3.0               # recording file not growing for longer than this -> orange
ANALOG_TAIL_LINES = 1000    # requested from the satellite (?tail=N): 120 s at 1/s with margin
PING_TAIL_LINES = 1500      # 120 s at 5/s with margin
GREEN, ORANGE, RED, GREY = sp.GREEN, sp.ORANGE, sp.RED, sp.GREY


# ---------------------------------------------------------------- settings
def load_settings(path: Path | str = SETTINGS_PATH) -> tuple[dict, Optional[str]]:
    """Settings with defaults for missing keys. Creates the file with defaults when absent.
    Returns (settings, warning); a broken file gives the defaults and a warning (file left alone)."""
    path = Path(path)
    if not path.exists():
        settings = dict(DEFAULTS)
        try:
            save_settings(settings, path)
        except OSError as exc:
            return settings, "could not create %s: %s" % (path, exc)
        return settings, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("top level is not an object")
    except (OSError, ValueError) as exc:
        return dict(DEFAULTS), "settings file %s unusable (%s); using defaults" % (path, exc)
    return normalize_settings(data), None


def normalize_settings(data: dict) -> dict:
    """Defaults for missing keys, migration of a file that only has satellite_address (starts with
    192.168.50. -> network cable with that cable address, else network router with that router address),
    and satellite_address derived from the chosen network."""
    merged = {**DEFAULTS, **data}
    if merged.get("network") not in NETWORKS or "network" not in data:
        legacy = data.get("satellite_address")
        if "network" not in data and isinstance(legacy, str) and legacy.strip():
            legacy = legacy.strip()
            net = "cable" if legacy.startswith(CABLE_PREFIX) else "router"
            merged["network"] = net
            if "satellite_address_" + net not in data:
                merged["satellite_address_" + net] = legacy
        elif merged.get("network") not in NETWORKS:
            merged["network"] = DEFAULTS["network"]
    merged["satellite_address"] = merged["satellite_address_" + merged["network"]]
    merged["cameras"] = camera_list(merged)
    merged["serial"] = merged["cameras"][0]["serial"]   # old code paths read the first camera's serial
    return merged


def node_prefix(settings: dict) -> str:
    """Prefix of the satellite camera node names (setting satellite_node_prefix, default "webcam")."""
    return str(settings.get("satellite_node_prefix") or "").strip() or DEFAULTS["satellite_node_prefix"]


def camera_list(settings: dict) -> list[dict]:
    """The cameras to record, in order: [{"serial": str, "satellite_node": "webcamN"}, ...].
    Uses settings["cameras"] when it holds at least one usable entry (a missing satellite_node becomes
    <satellite_node_prefix><position>); otherwise ONE camera from the old "serial" key on <prefix>1."""
    prefix = node_prefix(settings)
    out = []
    raw = settings.get("cameras")
    if isinstance(raw, list):
        for i, c in enumerate(raw, 1):
            if isinstance(c, dict) and str(c.get("serial") or "").strip():
                node = str(c.get("satellite_node") or "").strip() or "%s%d" % (prefix, i)
                out.append({"serial": str(c["serial"]).strip(), "satellite_node": node})
    if not out:
        out = [{"serial": str(settings.get("serial") or DEFAULTS["serial"]), "satellite_node": prefix + "1"}]
    return out


def save_settings(settings: dict, path: Path | str = SETTINGS_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def update_settings(updates: dict, path: Path | str = SETTINGS_PATH) -> Optional[str]:
    """Change several keys in ONE atomic write (temp file + replace), keeping everything else the user wrote
    (the file is re-read, not rebuilt from memory). Returns a warning text when it could not be saved."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else dict(DEFAULTS)
        if not isinstance(data, dict):
            raise ValueError("top level is not an object")
        data.update(updates)
        save_settings(data, path)
    except (OSError, ValueError) as exc:
        return "could not save %s to %s: %s" % (", ".join(updates), path, exc)
    return None


def update_setting(key: str, value, path: Path | str = SETTINGS_PATH) -> Optional[str]:
    """Change one key in the settings file (see update_settings)."""
    return update_settings({key: value}, path)


# ---------------------------------------------------------------- settings dialog logic
_HOST_LABEL = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def validate_address(text: str) -> Optional[str]:
    """None when text is a plausible IPv4 address or hostname, else a short error text."""
    t = (text or "").strip()
    if not t:
        return "address is empty"
    if re.fullmatch(r"[0-9.]+", t):
        parts = t.split(".")
        if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 and len(p) <= 3 for p in parts):
            return "not a valid IPv4 address (four numbers 0-255, e.g. 192.168.0.130)"
        return None
    if len(t) > 253 or not all(_HOST_LABEL.match(p) for p in t.split(".")):
        return "not a valid address or host name (no spaces, no port, no http://)"
    return None


def validate_output_dir(text: str, create: bool = False) -> Optional[str]:
    """None when recordings can be written to the folder, else a short error text.
    create=False (typing in the dialog): nothing is created; the nearest existing parent folder must be
    writable (a small temp file is created and deleted there).
    create=True (OK pressed): the folder is created (os.makedirs) when missing, then checked the same way."""
    t = (text or "").strip()
    if not t:
        return "folder is empty"
    if not os.path.isabs(t):
        return "give the full path (e.g. C:/thalamus_recordings/satellite)"
    p = Path(t)
    if p.exists() and not p.is_dir():
        return "%s is a file, not a folder" % t
    if create and not p.exists():
        try:
            os.makedirs(p, exist_ok=True)
        except OSError as exc:
            return "cannot create folder: %s" % (exc.strerror or exc)
    probe = p
    while not probe.exists():
        if probe.parent == probe:
            return "folder not found (drive missing?)"
        probe = probe.parent
    if not probe.is_dir():
        return "%s is a file, not a folder" % probe
    try:
        fd, name = tempfile.mkstemp(prefix=".write_test_", dir=str(probe))
        os.close(fd)
        os.remove(name)
    except OSError as exc:
        return "folder is not writable: %s" % (exc.strerror or exc)
    return None


MAX_CAMERAS = 4


def parse_serials(text: str) -> list[str]:
    """Serials typed in the Settings dialog: separated by commas, semicolons or white space; empty pieces dropped."""
    return [t for t in re.split(r"[,;\s]+", text or "") if t]


def validate_serials(text: str) -> Optional[str]:
    """None when the camera serials are usable, else a short message: 1 to 4 serials, each 6 to 12 letters or
    digits (A-Z, a-z, 0-9), no duplicates (upper and lower case count as the same)."""
    serials = parse_serials(text)
    if not serials:
        return "enter at least one serial"
    if len(serials) > MAX_CAMERAS:
        return "at most %d cameras (got %d)" % (MAX_CAMERAS, len(serials))
    for s in serials:
        if not re.fullmatch(r"[A-Za-z0-9]+", s):
            return "%r is not a serial (letters or digits only)" % s
        if not 6 <= len(s) <= 12:
            return "%r: a serial has 6 to 12 letters or digits" % s
    lower = [s.lower() for s in serials]
    dup = sorted({s for s in serials if lower.count(s.lower()) > 1}, key=str.lower)
    if dup:
        return "duplicate serial %s" % ", ".join(dup)
    return None


def cameras_from_serials(serials: list[str], prefix: str = DEFAULTS["satellite_node_prefix"]) -> list[dict]:
    return [{"serial": s, "satellite_node": "%s%d" % (prefix, i)} for i, s in enumerate(serials, 1)]


def settings_updates(current: dict, network: str, address_cable: str, address_router: str,
                     output_dir: str, serials: Optional[list] = None, certs_dir: Optional[str] = None) -> dict:
    """Keys of the Settings dialog that differ from `current` (normalised settings), ready for
    update_settings. When any connection key changes, all four are included (satellite_address derived).
    `serials` (validated list) gives "cameras" (<satellite_node_prefix><i> nodes) and "serial" (= the first), only when the
    cameras differ from camera_list(current). `certs_dir` (text of the dialog; None = not given) gives "certs_dir",
    stored as "" when it is the default folder."""
    if network not in NETWORKS:
        raise ValueError("unknown network %r" % network)
    cable, router, folder = address_cable.strip(), address_router.strip(), output_dir.strip()
    new = {"network": network, "satellite_address_cable": cable, "satellite_address_router": router,
           "satellite_address": cable if network == "cable" else router}
    out = {}
    if any(new[k] != current.get(k) for k in CONNECTION_KEYS):
        out.update(new)
    if folder != current.get("output_dir"):
        out["output_dir"] = folder
    if serials is not None:
        cams = cameras_from_serials(list(serials), node_prefix(current))
        if cams != camera_list(current):
            out["cameras"] = cams
            out["serial"] = cams[0]["serial"]
    if certs_dir is not None:
        stored = certs_setting_value(certs_dir)
        if stored != (current.get("certs_dir") or ""):
            out["certs_dir"] = stored
    return out


def restart_plan(old_address: str, new_address: str, receiver_started_here: bool,
                 receiver_running: bool = True, cameras_changed: bool = False, certs_changed: bool = False) -> dict:
    """What a change of satellite address, of the camera list or of the certificates folder needs.  Keys:
    address_changed; regenerate_config (rewrite the receiver config, always when the address or the cameras
    changed); restart_receiver (receiver Thalamus was started by this window: stop it, start it with the new
    config, reconnect); warn_not_started_here (a receiver is running but was not started by this window: it
    keeps the old address until the user restarts it)."""
    addr = old_address != new_address
    changed = addr or cameras_changed or certs_changed
    return {"address_changed": addr, "regenerate_config": changed,
            "restart_receiver": changed and receiver_started_here,
            "warn_not_started_here": changed and not receiver_started_here and receiver_running}


RESTART_WARNING = "receiver Thalamus was not started by this window: restart it to use the new satellite address, cameras or certificates folder"


def clock_log_url(settings: dict) -> str:
    return "http://%s:%d/" % (settings["satellite_address"], int(settings["clock_log_port"]))


def certs_dir(settings: dict) -> Path:
    return Path(settings["certs_dir"]) if settings.get("certs_dir") else DEFAULT_CERTS


# Same names as receiver_service.CERT_FILES (a test keeps them equal; this module may not import thalamus).
CERT_FILE_NAMES = ("ca.pem", "thalamus.internal.pem", "thalamus.internal-key.pem")


def missing_certs(folder) -> Optional[list]:
    """Names of the certificate files that are not in `folder`; None when the folder itself is not found."""
    p = Path(folder)
    if not p.is_dir():
        return None
    return [n for n in CERT_FILE_NAMES if not (p / n).is_file()]


def certs_problem(folder) -> Optional[str]:
    """None when all three files are in `folder`, else a plain message (folder not found / files missing)."""
    missing = missing_certs(folder)
    if missing is None:
        return "Certificates folder not found: %s. Choose the right folder in Settings." % folder
    if missing:
        return ("Certificates missing in %s: %s. Copy them there, or choose the right folder in Settings."
                % (folder, ", ".join(missing)))
    return None


def validate_certs_dir(text: str) -> Optional[str]:
    """Error text (blocks OK) when the typed certificates folder is a relative path; "" = the default folder.
    Missing files are only a warning: see certs_problem."""
    t = (text or "").strip()
    if t and not os.path.isabs(t):
        return "give the full path (e.g. C:/thalamus/certs)"
    return None


def certs_setting_value(text: str) -> str:
    """What to store for the typed folder: "" for empty or the default folder, else the trimmed text."""
    t = (text or "").strip()
    return "" if not t or Path(t) == DEFAULT_CERTS else t


# ---------------------------------------------------------------- clock log tail
def choose_label(labels: list[str], wanted: str = "", network: str = "") -> str:
    """Configured label if given; else the only one; else the label named like the network chosen in Settings
    ("cable"/"router", the names the satellite camera computer window gives its clock logger); else 'router' if
    present, else the first (sorted). A clock log can hold a stale label from an earlier logger the same day."""
    if wanted:
        return wanted
    labels = sorted(labels)
    if not labels:
        raise ValueError("the clock log lists no labels (no <label>_analog.csv)")
    if len(labels) == 1:
        return labels[0]
    if network and network in labels:
        return network
    return PREFERRED_LABEL if PREFERRED_LABEL in labels else labels[0]


def stop_clock_label(configured: str, clock_result: Optional[dict]) -> Optional[str]:
    """Label for the recording's sync at Stop: the configured one, else the one the status line last used,
    else None (receiver_service then accepts only a clock log with a single label)."""
    if configured:
        return configured
    if clock_result and clock_result.get("label"):
        return clock_result["label"]
    return None


def labels_from_listing(text: str) -> list[str]:
    suffix = "_analog.csv"
    return sorted(n[:-len(suffix)] for n in text.split() if n.endswith(suffix))


def http_lines(url: str, timeout: float = 2.0) -> Iterable[str]:
    """Stream a text file line by line (nothing is kept in memory)."""
    with urllib.request.urlopen(url, timeout=timeout) as r:
        for raw in r:
            yield raw.decode("utf-8", "replace")


def fetch_tail(get_lines: Callable[[str], Iterable[str]], url: str, max_lines: int) -> list[dict]:
    """CSV rows (dicts) of the last max_lines lines of a served CSV; the header is read once."""
    it = iter(get_lines(url))
    try:
        header = next(it)
    except StopIteration:
        return []
    tail = collections.deque(it, maxlen=max_lines)
    return list(csv.DictReader(itertools.chain([header], tail)))


def _num(row: dict, key: str) -> Optional[int]:
    v = row.get(key)
    if v is None or str(v).strip() == "":
        return None
    try:
        return int(v)
    except ValueError:
        return None


def last_seconds(analog: list[dict], ping: list[dict], seconds: float = CLOCK_TAIL_S):
    """Keep complete rows within `seconds` of the newest sample (satellite steady clock)."""
    a = [r for r in analog if None not in (_num(r, "client_mono_ns"), _num(r, "server_wall_ns"),
                                           _num(r, "server_steady_ns"))]
    p = [r for r in ping if _num(r, "t1") is not None and _num(r, "t4") is not None]
    newest = max([_num(r, "client_mono_ns") for r in a] + [_num(r, "t4") for r in p], default=None)
    if newest is None:
        return [], [], None
    lim = newest - int(seconds * 1e9)
    return ([r for r in a if _num(r, "client_mono_ns") >= lim],
            [r for r in p if _num(r, "t1") >= lim], newest)


class ClockMonitor:
    """Fetches the tail of the satellite clock log and fits the clock mapping. poll() never raises."""

    def __init__(self, base_url: str, label: str = "", *, network: str = "",
                 get_lines: Callable[[str], Iterable[str]] = http_lines,
                 now_ns: Callable[[], int] = time.perf_counter_ns,
                 tail_s: float = CLOCK_TAIL_S):
        self.base = base_url if base_url.endswith("/") else base_url + "/"
        self.wanted, self.network = label, network
        self.get_lines, self.now_ns, self.tail_s = get_lines, now_ns, tail_s

    def poll(self) -> dict:
        label = self.wanted
        try:
            if not label:
                label = choose_label(labels_from_listing("".join(self.get_lines(self.base))), network=self.network)
            analog = fetch_tail(self.get_lines, "%s%s_analog.csv?tail=%d" % (self.base, label, ANALOG_TAIL_LINES), ANALOG_TAIL_LINES)
            ping = fetch_tail(self.get_lines, "%s%s_ping.csv?tail=%d" % (self.base, label, PING_TAIL_LINES), PING_TAIL_LINES)
        except Exception as exc:  # network, 404, parsing
            return {"ok": False, "label": label or None, "reachable": False,
                    "error": "clock log unreachable: %s" % _short(exc)}
        try:
            a, p, newest = last_seconds(analog, ping, self.tail_s)
            fit = clock_logger.fit_mapping(a, p)
        except Exception as exc:
            return {"ok": False, "label": label, "reachable": True, "error": _short(exc)}
        mapped_newest = clock_logger.map_client_to_server(fit, [newest])[0]
        return {"ok": True, "label": label, "reachable": True, "error": None,
                "uncertainty_ms": fit["uncertainty_ms"], "method": fit["method"],
                "drift_ppm": fit["drift_ppm"], "age_s": (self.now_ns() - mapped_newest) / 1e9,
                "n_rows": fit["n_rows"]}


def _short(exc: Exception, n: int = 120) -> str:
    s = "%s: %s" % (type(exc).__name__, exc) if str(exc) else type(exc).__name__
    return s if len(s) <= n else s[:n - 1] + "…"


# ---------------------------------------------------------------- recording growth
class GrowthTracker:
    """Rate (bytes/s over ~5 s) and time since the file last grew. Feed it (size, now) per poll."""

    def __init__(self, window_s: float = 5.0):
        self.window_s = window_s
        self.reset()

    def reset(self) -> None:
        self.samples: collections.deque = collections.deque()
        self.last_size: Optional[int] = None
        self.last_change_t: Optional[float] = None
        self.first_t: Optional[float] = None

    def update(self, size: Optional[int], now: float) -> None:
        if self.first_t is None:
            self.first_t = now
        if size is not None:
            if self.last_size is None or size != self.last_size:
                self.last_change_t = now
            self.last_size = size
            self.samples.append((now, size))
        while self.samples and now - self.samples[0][0] > self.window_s:
            self.samples.popleft()

    @property
    def rate_bps(self) -> Optional[float]:
        if len(self.samples) < 2:
            return None
        (t0, s0), (t1, s1) = self.samples[0], self.samples[-1]
        return max(0.0, (s1 - s0) / (t1 - t0)) if t1 > t0 else None

    def stalled_s(self, now: float) -> float:
        ref = self.last_change_t if self.last_change_t is not None else self.first_t
        return 0.0 if ref is None else now - ref


# ---------------------------------------------------------------- status line
def fmt_rate(bps: Optional[float]) -> str:
    if bps is None:
        return "– MB/s"
    return "%.1f MB/s" % (bps / 1e6) if bps >= 1e6 else "%.0f kB/s" % (bps / 1e3)


fmt_elapsed = sp.fmt_elapsed


def decide_status(s: dict) -> tuple[str, str]:
    """(level, text) from a status dict. Keys (all optional):
    busy None|'starting'|'stopping'; network ('cable'|'router', shown as "network: cable"); receiver_connected; recording; elapsed_s; rate_bps; stalled_s;
    clock None (not fetched yet) or the ClockMonitor.poll() dict;
    stream (preview worker: {running, fps, age_s, arriving}; replaces camera_on);
    step (what the setup worker is doing, e.g. "starting receiver…": orange); camera_on True/False/None;
    clock_server_note ("clock server: started here"); service_errors (list of short texts: red).
    red = not synced / receiver not reachable / clock log unreachable;
    orange = busy, clock not checked yet, clock sample older than 10 s, or recording file not growing > 3 s."""
    level = GREEN
    parts = []

    def worse(new):
        nonlocal level
        if new == RED or (new == ORANGE and level == GREEN):
            level = new

    clock = s.get("clock")
    if clock is None:
        worse(ORANGE)
        parts.append("checking clock…")
    elif not clock.get("ok"):
        worse(RED)
        parts.append("NOT synced" if clock.get("reachable") else "clock log unreachable")
    else:
        txt = "Synced ±%.1f ms" % clock["uncertainty_ms"]
        if clock.get("label"):
            txt += " (%s)" % clock["label"]
        if clock["age_s"] > STALE_CLOCK_S:
            worse(ORANGE)
            txt += " – clock log %d s old" % round(clock["age_s"])
        parts.append(txt)

    if s.get("network"):
        parts.append("network: %s" % s["network"])

    if s.get("receiver_connected"):
        parts.append("receiver connected")
    elif s.get("step"):  # the setup worker is bringing it up
        worse(ORANGE)
        parts.append("receiver not connected yet")
    else:
        worse(RED)
        parts.append("receiver not reachable")

    st = s.get("stream")
    if s.get("receiver_connected") and st is not None:      # frames really arriving (preview worker)
        if st.get("cameras"):                                # several cameras: name each one that stalls
            if st["arriving"]:
                parts.append("frames %s/s" % "/".join("%.0f" % c["fps"] for c in st["cameras"]))
            else:
                worse(ORANGE)
                for c in st["cameras"]:
                    if not c["arriving"]:
                        what = ("no frames for %d s" % round(c["age_s"])) if c["age_s"] is not None else "no frames"
                        if not st.get("running"):
                            what += " (camera off)"
                        parts.append("%s: %s" % (c["label"], what))
        elif st["arriving"]:
            parts.append("frames %.0f/s" % st["fps"])
        else:
            worse(ORANGE)
            parts.append("camera on, no frames" if st.get("running") else "camera off, no frames")
    elif s.get("receiver_connected") and s.get("camera_on") is not None:
        if s["camera_on"]:
            parts.append("camera on")
        else:
            worse(ORANGE)
            parts.append("camera off")
    if s.get("clock_server_note"):
        parts.append(s["clock_server_note"])
    for err in s.get("service_errors") or []:
        worse(RED)
        parts.append(err)
    if s.get("step"):
        worse(ORANGE)
        parts.append(s["step"])

    busy = s.get("busy")
    if busy == "starting":
        worse(ORANGE)
        parts.append("starting…")
    elif busy == "stopping":
        worse(ORANGE)
        parts.append("stopping… (converting video)")
    elif s.get("recording"):
        txt = "recording %s · %s" % (fmt_elapsed(s.get("elapsed_s") or 0), fmt_rate(s.get("rate_bps")))
        if (s.get("stalled_s") or 0) > STALL_S:
            worse(ORANGE)
            txt += " · file not growing"
        parts.append(txt)
    else:
        parts.append("idle")
    return level, " · ".join(parts)


# ---------------------------------------------------------------- status panel (rows + overall line + details)
def _service_short(state: Optional[dict]) -> str:
    """"stopped" from "clock server: stopped" (the part after the service name)."""
    text = (state or {}).get("text") or ""
    return text.split(": ", 1)[1] if ": " in text else text


def _clock_server_row(state: Optional[dict]) -> tuple[str, str, str]:
    st = (state or {}).get("state")
    if st == "started":
        return "Clock server", GREEN, "started by this window"
    if st == "found":
        return "Clock server", GREEN, "already running"
    if st == "starting":
        return "Clock server", ORANGE, "starting…"
    if st == "error":
        return "Clock server", RED, _service_short(state) or "problem"
    if st == "off":
        return "Clock server", GREY, "not running"
    return "Clock server", GREY, "not checked yet"


def _receiver_row(connected: bool, state: Optional[dict], step: Optional[str]) -> tuple[str, str, str]:
    st = (state or {}).get("state")
    if connected:
        return "Receiver", GREEN, "connected" + (" · started by this window" if st == "started" else "")
    if st == "error":
        return "Receiver", RED, _service_short(state) or "problem"
    if step:
        return "Receiver", ORANGE, step
    if st == "starting":
        return "Receiver", ORANGE, "starting…"
    return "Receiver", RED, "not reachable"


def _camera_row(c: dict, multi: bool, connected: bool, camera_on: Optional[bool]) -> tuple[str, str, str]:
    """One camera: c = {index, serial, fps, age_s, error, measured (False = preview off: no frame rate)}."""
    label, head = "Camera %d" % c["index"], "sat%s" % c["serial"]
    if not connected:
        return label, GREY, "%s · waiting for the receiver" % head
    if c.get("measured"):
        limit = _pl.MULTI_NO_FRAMES_S if multi else _pl.NO_FRAMES_S
        age = c.get("age_s")
        if age is not None and age <= limit:
            return label, GREEN, "%s · %.1f frames/s" % (head, c.get("fps") or 0.0)
        why = c.get("error") or (("no frames for %d s" % round(age)) if age is not None else "no frames yet")
        if camera_on is False:
            why += " (camera off)"
        return label, ORANGE, "%s · %s" % (head, why)
    if camera_on is True:
        return label, GREEN, "%s · on · preview off" % head
    if camera_on is False:
        return label, ORANGE, "%s · off" % head
    return label, GREY, "%s · not known yet" % head


def _recording_row(s: dict) -> tuple[str, str, str]:
    busy = s.get("busy")
    if busy == "starting":
        return "Recording", ORANGE, "starting…"
    if busy == "stopping":
        return "Recording", ORANGE, "stopping · converting video"
    if s.get("recording"):
        txt = "%s · %s" % (fmt_elapsed(s.get("elapsed_s") or 0), fmt_rate(s.get("rate_bps")))
        if (s.get("stalled_s") or 0) > STALL_S:
            return "Recording", ORANGE, txt + " · file not growing"
        return "Recording", GREEN, txt
    return "Recording", GREY, "not recording"


def status_rows(s: dict) -> list[tuple[str, str, str]]:
    """The rows of the laptop window's status panel: [(label, level, text)], levels green/orange/red/grey.
    Keys of s (all optional): clock (None = not fetched yet, else ClockMonitor.poll() dict); network
    ('cable'|'router'); satellite_address; receiver_connected; step; service_states {"receiver": ..,
    "clock": ..} (window_processes.Service.ensure dicts); cameras [{index, serial, fps, age_s, error,
    measured}] (measured False when the preview is off); camera_on; busy None|'starting'|'stopping';
    recording; elapsed_s; rate_bps; stalled_s; notice (level, text); settings_warning; result (level, text).
    Rules: Sync green "±x ms (label)", orange while checking or when the clock log is older than 10 s, red
    when not synced or the log is unreachable; Network follows the clock log (red = satellite not answering);
    Receiver green connected / orange being set up / red not reachable; Clock server green found or started,
    red error; a camera is green with frames arriving, orange without (or off), grey while the receiver is
    not connected; Recording green (orange when the file stalls 3 s), orange starting/stopping, grey idle."""
    rows: list[tuple[str, str, str]] = []
    clock = s.get("clock")
    if clock is None:
        rows.append(("Sync", ORANGE, "checking the clock…"))
    elif not clock.get("ok"):
        rows.append(("Sync", RED, "NOT synced" if clock.get("reachable") else "clock log unreachable"))
    else:
        txt, level = "±%.1f ms" % clock["uncertainty_ms"], GREEN
        if clock.get("label"):
            txt += " (%s)" % clock["label"]
        if clock["age_s"] > STALE_CLOCK_S:
            level, txt = ORANGE, txt + " · clock log %d s old" % round(clock["age_s"])
        rows.append(("Sync", level, txt))
    net = s.get("network")
    if net:
        name = NETWORK_NAMES.get(net, net)
        txt = name + (" · %s" % s["satellite_address"] if s.get("satellite_address") else "")
        if clock is None:
            rows.append(("Network", GREY, txt))
        elif clock.get("reachable"):
            rows.append(("Network", GREEN, txt))
        else:
            rows.append(("Network", RED, txt + " · satellite not answering"))
    states = s.get("service_states") or {}
    connected = bool(s.get("receiver_connected"))
    rows.append(_receiver_row(connected, states.get("receiver"), s.get("step")))
    rows.append(_clock_server_row(states.get("clock")))
    cams = s.get("cameras") or []
    for c in cams:
        rows.append(_camera_row(c, len(cams) > 1, connected, s.get("camera_on")))
    rows.append(_recording_row(s))
    if s.get("notice"):
        rows.append(("Notice", s["notice"][0], s["notice"][1]))
    if s.get("settings_warning"):
        rows.append(("Settings", ORANGE, "not saved (see Details)"))
    if s.get("result"):
        rows.append(("Last recording", s["result"][0], s["result"][1]))
    return rows


def overall_status(rows: list, recording: bool, busy: Optional[str] = None) -> tuple[str, str]:
    """(level, text) of the big line: "Starting recording…" / "Stopping…" while busy, else the first red or
    orange row as "label: text", else "All good — ready to record" ("Recording — all good" while recording)."""
    if busy == "starting":
        return ORANGE, "Starting recording…"
    if busy == "stopping":
        return ORANGE, "Stopping… converting the video"
    problems = [r for r in rows if r[0] != "Last recording"]
    return sp.overall_line(problems, "Recording — all good" if recording else "All good — ready to record")


def detail_items(s: dict) -> list[tuple[str, Optional[str]]]:
    """(label, message) candidates for the Details section, most important first (see sp.detail_lines)."""
    items: list = [("Settings", s.get("settings_warning"))]
    for key, label in (("receiver", "Receiver"), ("clock", "Clock server")):
        st = (s.get("service_states") or {}).get(key) or {}
        if st.get("state") == "error":
            items.append((label, st.get("error")))
    if not s.get("receiver_connected"):
        items.append(("Receiver", s.get("receiver_error")))
    items.append(("Clock log", (s.get("clock") or {}).get("error")))
    for c in s.get("cameras") or []:
        if c.get("measured") and c.get("error"):
            items.append(("Camera %d" % c["index"], c["error"]))
    return items


# ---------------------------------------------------------------- results
def read_json_file(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def stop_result_line(result: dict, read_json: Callable[[str], dict] = read_json_file) -> tuple[str, str]:
    """One line for a ReceiverService.stop result: (level, text). The sync verdict is in the manifest."""
    if not result.get("ok"):
        return RED, "Stop failed: %s" % (result.get("error") or "unknown error")
    sync = {}
    if result.get("manifest"):
        try:
            sync = read_json(result["manifest"]).get("sync") or {}
        except Exception as exc:
            sync = {"synced": False, "reason": "manifest unreadable (%s)" % _short(exc, 60)}
    level = GREEN
    cams = result.get("cameras") or []
    if len(cams) > 1:
        cam_parts, level = _camera_results(cams)
        parts = [" · ".join(cam_parts)]
    else:
        parts = ["%s frames" % result["frames"] if result.get("frames") is not None else "frames unknown"]
    if sync.get("synced"):
        u = sync.get("uncertainty_ms")
        parts.append("synced ±%.1f ms" % u if u is not None else "synced")
    else:
        level = ORANGE
        parts.append("NOT synced: %s" % (sync.get("reason") or "no sync information"))
    if len(cams) > 1:
        pass   # mp4 and stream verdict are listed per camera above
    elif result.get("mp4_ok") is False:
        level = ORANGE
        parts.append("mp4 failed: %s" % (result.get("mp4_error") or "unknown"))
    if len(cams) <= 1 and result.get("verdict") not in (None, "ok", "OK", "pass", "PASS"):
        level = ORANGE if level == GREEN else level
        parts.append("stream check: %s" % result["verdict"])
    parts.append(str(result.get("output_dir") or "?"))
    return level, "Saved: " + " · ".join(parts)


def _camera_results(cams: list) -> tuple[list, str]:
    """["cam1 952 frames 15.00 fps ok", "cam2 ... mp4 FAILED: x"], level; ok = stream verdict ok and mp4 ok."""
    out, level = [], GREEN
    for i, c in enumerate(cams, 1):
        fps = c.get("fps")
        txt = "cam%d %s frames %s" % (i, c["frames"] if c.get("frames") is not None else "?",
                                      "%.2f fps" % fps if isinstance(fps, (int, float)) else "fps unknown")
        verdict = c.get("verdict")
        if verdict in (None, "ok", "OK", "pass", "PASS"):
            txt += " ok" if verdict is not None else " (no verdict)"
        else:
            level = ORANGE
            txt += " stream check: %s" % verdict
        if c.get("mp4_ok") is False:
            level = ORANGE
            txt += " · mp4 FAILED: %s" % (c.get("mp4_error") or "unknown")
        out.append(txt)
    return out, level


def start_result_line(result: dict) -> tuple[str, str]:
    if not result.get("ok"):
        return RED, "Start failed: %s" % (result.get("error") or "unknown error")
    warn = result.get("warnings") or []
    return (ORANGE, "Started with warning: %s" % warn[0]) if warn else (GREEN, "Started: %s" % result.get("stem", ""))

"""Pure logic of the satellite camera-computer window (no Qt, no thalamus, no network; tests:
tests/test_camera_pc_logic.py): settings, child command lines, `ip -4 -br addr` parsing, clock-log rows
-> "answering / no answer" text, the colour decision, and the webcam exposure setting (repair, v4l2 controls)."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import status_panel_logic as sp  # noqa: E402

SETTINGS_PATH = _HERE / "configs" / "camera_pc.local.json"
LOGS_DIR = _HERE / "logs"
GREEN, ORANGE, RED, GREY = sp.GREEN, sp.ORANGE, sp.RED, sp.GREY

DEFAULT_SETTINGS = {
    "laptop_address_cable": "192.168.50.20",
    "laptop_address_router": "",
    "use_cable": True,               # ping the laptop over the cable (Settings: on/off; the address is kept when off)
    "use_router": True,              # ping the laptop over the router (only when its address is set)
    "camera_nodes": [],              # camera nodes to switch on; [] = every camera node (THORCAM, WEBCAM, FFMPEG) in the config
    "satellite_config": "configs/satellite_webcam.json",   # relative to satellite/; "configs/satellite_thorcam.json" = Thorlabs cameras
    "webcam_controls": {"exposure_dynamic_framerate": 0},   # other v4l2-ctl controls set on every WEBCAM (exposure, gain and sharpness: webcam_exposure)
    # Exposure of both webcams (one setting). Fixed (default): measured on both C920, fixed 312 (31.2 ms) runs at a true
    # 30.0 frames/s, automatic at 29.93. Sharpness (used in both modes): below 128 both C920 lose 2 frames every 2.73 s
    # (measured 2026-12-15 at 0, 64 and 96; not at 128 and 160).
    "webcam_exposure": {"mode": "fixed", "exposure_time_absolute": 312, "gain": 128, "sharpness": 128},
    "thalamus_port": 50050,
    "clock_log_port": 50061,
    "certs_dir": "~/certs",
    "clock_log_dir": "~/clock_log",
    "show_thalamus_window": False,
    "preview_enabled": True,         # pictures of the cameras inside the window ("Preview: on/off" button)
    "preview_mode": "smooth",        # "smooth" = every frame decoded, colour; "keyframes" = about 1 grey picture per second
    "preview_fps": 30,               # "smooth": pictures per second per camera (30 or more = every frame)
    "preview_max_fps": 1,            # "keyframes": keyframes decoded per second per camera; 0 = no pictures at all (both modes)
    "details_open": False,           # the "Details" section at the bottom of the window is open
}
LABELS = ("cable", "router")        # clock-logger labels, one per laptop address setting
PREVIEW_WIDTH = 960                 # picture width in px when the window opens (one picture per camera, side by side)
PREVIEW_MAX_WIDTH = 1280            # a larger window shows larger pictures, up to the cameras' own width
PREVIEW_EVERY_FRAME_FPS = 30.0      # preview_fps from here on: no rate limit, every decoded frame is shown
NO_FRAMES_WARN_S = 3.0              # previews on, camera Running, no frames for longer than this: orange
ANSWER_MAX_AGE_S = 10.0             # newest row older than this: "no answer for N s"


# ---------------------------------------------------------------- settings
def load_settings(path: Path = SETTINGS_PATH) -> tuple[dict, Optional[str]]:
    """Settings with defaults filled in (missing keys added, unknown keys kept). First run: the file is
    created. A damaged file is NOT overwritten: defaults are used and a warning is returned."""
    path = Path(path)
    s = dict(DEFAULT_SETTINGS)
    warning = None
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
            s.update(data)
            if set(DEFAULT_SETTINGS) - set(data):   # migration: add the new keys to the file
                warning = save_settings(s, path)
        except (OSError, ValueError) as exc:
            return s, "settings file %s unreadable (%s); using defaults, file left as it is" % (path, exc)
    else:
        warning = save_settings(s, path)
    return s, warning


# ---------------------------------------------------------------- webcam exposure
EXPOSURE_STEPS = (312, 156, 78, 39, 19, 9, 5, 3)   # exposure_time_absolute (0.1 ms) the C920 accepts and that fit 30 frames/s
GAIN_RANGE = (0, 255)
SHARPNESS_RANGE = (0, 255)
SHARPNESS_MIN_SAFE = 128            # below this the C920 loses frames on a regular rhythm
DEFAULT_EXPOSURE = DEFAULT_SETTINGS["webcam_exposure"]
EXPOSURE_KEYS = ("auto_exposure", "exposure_time_absolute", "gain", "sharpness")   # controls owned by webcam_exposure


def webcam_exposure(settings: dict) -> dict:
    """The webcam_exposure setting, repaired: a missing, partial or bad value falls back to the default of that
    field (mode "fixed", 312, gain 128, sharpness 128); never raises."""
    raw = settings.get("webcam_exposure") if isinstance(settings, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_EXPOSURE)
    if raw.get("mode") in ("fixed", "auto"):
        out["mode"] = raw["mode"]
    e = raw.get("exposure_time_absolute")
    if isinstance(e, int) and not isinstance(e, bool) and e in EXPOSURE_STEPS:
        out["exposure_time_absolute"] = e
    for key, (lo, hi) in (("gain", GAIN_RANGE), ("sharpness", SHARPNESS_RANGE)):
        v = raw.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
            out[key] = v
    return out


def webcam_controls(settings: dict) -> dict:
    """The final v4l2-ctl controls for every webcam, in the order they are applied: the setting webcam_controls
    without the controls webcam_exposure owns (EXPOSURE_KEYS), then those from webcam_exposure (fixed: auto_exposure 1
    (manual) before exposure_time_absolute and gain; auto: auto_exposure 3 only; sharpness in both)."""
    base = settings.get("webcam_controls") if isinstance(settings, dict) else None
    base = base if isinstance(base, dict) else DEFAULT_SETTINGS["webcam_controls"]
    out = {k: v for k, v in base.items() if k not in EXPOSURE_KEYS}
    e = webcam_exposure(settings)
    if e["mode"] == "auto":
        out["auto_exposure"] = 3
    else:
        out["auto_exposure"] = 1
        out["exposure_time_absolute"] = e["exposure_time_absolute"]
        out["gain"] = e["gain"]
    out["sharpness"] = e["sharpness"]
    return out


def exposure_label(step: int) -> str:
    """312 -> "31.2 ms (default)", 156 -> "15.6 ms" (exposure_time_absolute is in 0.1 ms)."""
    return "%g ms%s" % (step / 10, " (default)" if step == DEFAULT_EXPOSURE["exposure_time_absolute"] else "")


def exposure_status(exposure: dict) -> str:
    """One line for the Settings dialog: the current mode."""
    e = webcam_exposure({"webcam_exposure": exposure})
    if e["mode"] == "auto":
        return "Exposure mode: automatic (the webcams choose), sharpness %d" % e["sharpness"]
    return "Exposure mode: fixed, %g ms, gain %d, sharpness %d" % (
        e["exposure_time_absolute"] / 10, e["gain"], e["sharpness"])


def sharpness_warning(sharpness: int) -> str:
    """Text for the Settings dialog when this sharpness makes the webcams lose frames, else ""."""
    if sharpness >= SHARPNESS_MIN_SAFE:
        return ""
    return "Below %d the webcams lose frames (2 every 2.7 s)." % SHARPNESS_MIN_SAFE


def save_settings(settings: dict, path: Path = SETTINGS_PATH) -> Optional[str]:
    """Atomic write (temp file + rename). Returns a warning text on failure, else None."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        return None
    except OSError as exc:
        return "could not save %s: %s" % (path, exc)


def expand(p: str) -> Path:
    return Path(os.path.expanduser(str(p)))


def laptop_servers(settings: dict) -> list[tuple[str, str]]:
    """[(label, laptop address)] for every connection switched on (use_cable / use_router, default on) with a
    non-empty laptop address (cable first)."""
    return [(lab, str(settings.get("laptop_address_" + lab, "")).strip()) for lab in LABELS
            if settings.get("use_" + lab, True) and str(settings.get("laptop_address_" + lab, "")).strip()]


def validate_connections(use_cable: bool, cable: str, use_router: bool, router: str) -> list[str]:
    """Problems with the Settings dialog's connections ([] = OK): at least one switched on, and every connection
    that is on needs a plausible IPv4 address or host name."""
    out = []
    if not use_cable and not use_router:
        out.append("switch on at least one connection (cable or router)")
    for name, on, addr in (("Cable", use_cable, cable), ("Router", use_router, router)):
        a = addr.strip()
        if not on:
            continue
        if not a:
            out.append("%s: give the laptop's address" % name)
        elif not re.fullmatch(r"(\d{1,3}(\.\d{1,3}){3})|([A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?)", a) or (
                re.fullmatch(r"[\d.]+", a) and not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", a)) or (
                re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", a) and any(int(x) > 255 for x in a.split("."))):
            out.append("%s: %r is not an IPv4 address or host name" % (name, a))
    return out


def served_labels(index_html: str) -> list[str]:
    """Labels the clock logger serves, from its index page ("<label>_ping.csv" links), in page order."""
    out = []
    for lab in re.findall(r"([A-Za-z0-9_.-]+?)_ping\.csv", index_html or ""):
        if lab not in out:
            out.append(lab)
    return out


def labels_to_poll(configured: list[tuple[str, str]], served: list[str]) -> list[tuple[str, str]]:
    """Configured (label, address) pairs, plus every label the running logger serves that is not configured
    (a logger started by hand, e.g. label "laptop"); those show "started outside this window" as the address."""
    out = list(configured)
    known = {lab for lab, _ in configured}
    out += [(lab, "(logger started outside this window)") for lab in served if lab not in known]
    return out


def keep_laptop_rows(laptops: list[dict], configured_labels: set) -> list[dict]:
    """Rows to show: every configured laptop address, plus a label the logger serves but this window's settings do
    not name ONLY while it answers. The clock log keeps a day's files, so an earlier logger's names (e.g. "laptop"
    started by hand, an old "router") would otherwise show as stale orange rows (2026-11-30)."""
    return [l for l in laptops if l.get("label") in configured_labels or l.get("answering")]


# ---------------------------------------------------------------- child command lines
def thalamus_command(launch_script: Path) -> list[str]:
    return ["bash", str(launch_script)]


def thalamus_env(settings: dict, python: str = sys.executable, base: Optional[dict] = None,
                 config: Optional[Path] = None) -> dict:
    """Env of the camera Thalamus child: THALAMUS_PYTHON (launch_satellite.sh otherwise picks an old venv),
    THALAMUS_PORT and THALAMUS_CERTS from the settings; QT_QPA_PLATFORM=offscreen unless the Thalamus window
    is wanted (then it is removed, since this process may have set it).  config: THALAMUS_CONFIG (the resolved
    webcam config); None = launch_satellite.sh's own default."""
    env = dict(os.environ if base is None else base)
    if config is not None:
        env["THALAMUS_CONFIG"] = str(config)
    env["THALAMUS_PYTHON"] = str(python)
    env["THALAMUS_PORT"] = str(int(settings["thalamus_port"]))
    env["THALAMUS_CERTS"] = str(expand(settings["certs_dir"]))
    if settings.get("show_thalamus_window"):
        env.pop("QT_QPA_PLATFORM", None)
    else:
        env["QT_QPA_PLATFORM"] = "offscreen"
    return env


def clock_logger_command(python: str, script: Path, settings: dict) -> list[str]:
    cmd = [str(python), str(script)]
    for label, addr in laptop_servers(settings):
        cmd += ["--server", "%s=%s:%d" % (label, addr, 50050)]
    cmd += ["--out", str(expand(settings["clock_log_dir"])), "--duration-s", "0",
            "--serve-port", str(int(settings["clock_log_port"]))]
    return cmd


# ---------------------------------------------------------------- this computer's addresses
def parse_ip_br_addr(text: str) -> list[tuple[str, list[str]]]:
    """`ip -4 -br addr` -> [(interface, ["192.168.50.10/24", ...])], loopback and address-less lines skipped.
    Line: "enp3s0  UP  192.168.50.10/24 10.0.0.5/24"."""
    out = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] == "lo":
            continue
        addrs = [p for p in parts[2:] if "." in p and p[0].isdigit()]
        if addrs:
            out.append((parts[0], addrs))
    return out


def local_addresses() -> list[tuple[str, list[str]]]:
    res = subprocess.run(["ip", "-4", "-br", "addr"], capture_output=True, text=True, timeout=5)
    return parse_ip_br_addr(res.stdout)


def addresses_text(addrs: list[tuple[str, list[str]]]) -> str:
    if not addrs:
        return "this computer: no IPv4 address found"
    return "this computer's address (type it into the laptop window): " + "; ".join(
        "%s %s" % (iface, ", ".join(a.split("/")[0] for a in lst)) for iface, lst in addrs)


# ---------------------------------------------------------------- clock log -> answering text
def parse_ping_tail(csv_text: str) -> Optional[dict]:
    """Last data row of <label>_ping.csv text (header + rows) -> {t1_ns, t4_ns, rtt_ms}; None if no row.
    rtt_ns is blank when the server sends no CLK1 trailer (Sleeve server.exe): then t4 - t1 is used."""
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    for r in reversed(rows):
        try:
            t1, t4 = int(r["t1"]), int(r["t4"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            rtt_ns = float(r["rtt_ns"])
        except (KeyError, TypeError, ValueError):
            rtt_ns = float(t4 - t1)
        return {"t1_ns": t1, "t4_ns": t4, "rtt_ms": rtt_ns / 1e6}
    return None


def laptop_state(label: str, address: str, row: Optional[dict], now_mono_ns: int,
                 error: Optional[str] = None, max_age_s: float = ANSWER_MAX_AGE_S) -> dict:
    """{label, address, answering (bool), text, short}. row: parse_ping_tail result; now_mono_ns: this
    computer's time.monotonic_ns() (the logger stamps rows with the same clock).  `short` is the value for
    the status panel ("answering · 1.2 ms", "no answer for 40 s", ...)."""
    name = "laptop (%s) %s" % (label, address)
    out = {"label": label, "address": address}
    if error is not None:
        return {**out, "answering": False, "text": "%s: clock log not readable (%s)" % (name, error),
                "short": "clock log not readable"}
    if row is None:
        return {**out, "answering": False, "text": "%s: no ping recorded yet" % name, "short": "no ping recorded yet"}
    age = max(0.0, (now_mono_ns - row["t4_ns"]) / 1e9)
    if age <= max_age_s:
        return {**out, "answering": True, "text": "%s: answering, round trip %.1f ms" % (name, row["rtt_ms"]),
                "short": "answering · %.1f ms" % row["rtt_ms"]}
    return {**out, "answering": False, "text": "%s: no answer for %.0f s" % (name, age),
            "short": "no answer for %.0f s" % age}


# ---------------------------------------------------------------- cameras
CAMERA_NODE_TYPES = ("THORCAM", "WEBCAM", "FFMPEG")
SATELLITE_CONFIG = _HERE / "configs" / "satellite_webcam.json"      # default of the satellite_config setting


def satellite_config_path(settings: dict) -> Path:
    """The satellite Thalamus config chosen by the satellite_config setting (relative to satellite/)."""
    p = Path(os.path.expanduser(str(settings.get("satellite_config") or DEFAULT_SETTINGS["satellite_config"])))
    return p if p.is_absolute() else _HERE / p


def camera_node_names(config: dict) -> list[str]:
    """Names of the camera nodes (types THORCAM, WEBCAM, FFMPEG) in a satellite Thalamus config, in file order."""
    return [n["name"] for n in config.get("nodes", []) if n.get("type") in CAMERA_NODE_TYPES and n.get("name")]


thorcam_nodes = camera_node_names      # old name


def camera_nodes(settings: dict, config: Optional[dict]) -> list[str]:
    """Camera nodes this window switches on: the camera_nodes setting if set, else every camera node in the
    config, else ["thorcam1"] (old single-camera setting camera_node is honoured too)."""
    if settings.get("camera_nodes"):
        return [str(n) for n in settings["camera_nodes"]]
    found = camera_node_names(config or {})
    if found:
        return found
    return [str(settings.get("camera_node") or "thorcam1")]


def cameras_on(states: dict) -> Optional[bool]:
    """All cameras on -> True; any known off -> False; any not known yet (None) or no cameras -> None."""
    vals = list(states.values())
    if not vals or any(v is None for v in vals):
        return None if not any(v is False for v in vals) else False
    return all(vals)


def camera_lines(nodes: list[str], states: dict) -> list[str]:
    out = []
    for n in nodes:
        v = states.get(n)
        out.append("camera node %s: %s" % (n, "not known yet" if v is None else ("running" if v else "off")))
    return out


# ---------------------------------------------------------------- status colour
def decide_status(thalamus_state: str, camera_on: Optional[bool], laptops: list[dict],
                  has_servers: bool = True, thalamus_error: Optional[str] = None,
                  logger_state: Optional[str] = None) -> tuple[str, str]:
    """(colour, one-line text).
    red:    Thalamus error, no laptop address, clock logger error, or (laptop addresses set and) no laptop answering
            once everything else is up.
    orange: anything starting or unknown yet (Thalamus starting, node not found/connecting yet, camera off,
            clock log not polled yet).
    green:  Thalamus up (found/started), camera on, at least one laptop answering."""
    if thalamus_state == "error":
        return RED, "camera Thalamus problem: " + (thalamus_error or "not running")
    if thalamus_state in ("starting", "unknown"):
        return ORANGE, "starting the camera Thalamus…"
    if thalamus_state == "off":
        return ORANGE, "camera Thalamus is not running"
    if camera_on is None:
        return ORANGE, "connecting to Thalamus, waiting for the camera nodes…"
    if not camera_on:
        return ORANGE, "a camera is off (switching on)"
    if not has_servers:
        return RED, "no laptop address set (Settings…)"
    if logger_state == "error":
        return RED, "clock logger problem"
    if logger_state in ("starting", "unknown", "off"):
        return ORANGE, "starting the clock logger…"
    if not laptops:
        return ORANGE, "waiting for the first clock-log reading…"
    if any(l["answering"] for l in laptops):
        names = ", ".join(l["label"] for l in laptops if l["answering"])
        return GREEN, "camera on, laptop answering (%s)" % names
    return RED, "camera on, but no laptop answering"



# ---------------------------------------------------------------- camera pictures
def preview_node(camera: str) -> str:
    """Thalamus node whose image stream is shown for a camera: the H264 converter of that camera."""
    return camera + "_h264"


def preview_mode_fps(settings: dict) -> tuple[str, float]:
    """(mode, pictures per second) for the preview workers; 0 = no pictures (preview_max_fps 0, or a bad number).
    "smooth" (also for an unknown mode) uses preview_fps, so the preview_max_fps 1 in settings files from before
    the smooth preview does not slow it down; "keyframes" uses preview_max_fps."""
    def number(key):
        try:
            return float(settings.get(key, DEFAULT_SETTINGS[key]) or 0)
        except (TypeError, ValueError):
            return 0.0
    keyframes = str(settings.get("preview_mode") or "").strip().lower() == "keyframes"
    old = number("preview_max_fps")
    if keyframes or old <= 0:
        return ("keyframes" if keyframes else "smooth"), max(old, 0.0)
    fps = number("preview_fps")
    return "smooth", 1000.0 if fps >= PREVIEW_EVERY_FRAME_FPS else max(fps, 0.0)


def preview_width(shown_px: float) -> int:
    """Width to decode a picture at when it is shown shown_px (device pixels) wide: the same, even, within limits."""
    return min(PREVIEW_MAX_WIDTH, max(160, int(round(shown_px / 2.0)) * 2))


def preview_caption(camera: str, fps: float, frame_age_s: Optional[float], error: Optional[str]) -> str:
    """Caption under a picture: "thorcam1 · 15.0 frames/s", else "thorcam1 · no frames for 7 s", else the
    worker's error text (error wins when there is one and no frame is arriving)."""
    if frame_age_s is not None and frame_age_s <= NO_FRAMES_WARN_S:
        return "%s · %.1f frames/s" % (camera, fps)
    if error:
        return "%s · %s" % (camera, error)
    if frame_age_s is None:
        return "%s · no frames yet" % camera
    return "%s · no frames for %.0f s" % (camera, frame_age_s)


def no_frames_gap(running: Optional[bool], preview_on: bool, frame_age_s: Optional[float],
                  waiting_s: float, limit_s: float = NO_FRAMES_WARN_S) -> Optional[float]:
    """Seconds without frames when previews are on, the camera is Running and the gap exceeds limit_s, else None."""
    if not preview_on or not running:
        return None
    gap = frame_age_s if frame_age_s is not None else waiting_s
    return gap if gap > limit_s else None


def no_frames_warning(camera: str, running: Optional[bool], preview_on: bool, frame_age_s: Optional[float],
                      waiting_s: float, limit_s: float = NO_FRAMES_WARN_S) -> Optional[str]:
    """"thorcam1: no frames for 7 s" when previews are on, the camera is Running and no frame came for more
    than limit_s; else None. frame_age_s: seconds since the newest frame (None = none yet, then waiting_s,
    the time the camera has been Running with the preview on, is used)."""
    gap = no_frames_gap(running, preview_on, frame_age_s, waiting_s, limit_s)
    return None if gap is None else "%s: no frames for %.0f s" % (camera, gap)


def with_frame_warnings(level: str, text: str, warnings: list[str]) -> tuple[str, str]:
    """Green status plus frame warnings -> orange with the warnings as text; red/orange stay as they are."""
    if warnings and level == GREEN:
        return ORANGE, "; ".join(warnings)
    return level, text


# ---------------------------------------------------------------- status panel (rows + overall line + details)
def iface_kind(name: str) -> str:
    """"Wi-Fi" for wl*/wlan*, "cable" for en*/eth*, else the interface name itself."""
    if name.startswith("wl"):
        return "Wi-Fi"
    if name.startswith(("en", "eth")):
        return "cable"
    return name


def addresses_compact(addrs: list[tuple[str, list[str]]]) -> str:
    """"cable 192.168.50.10 · Wi-Fi 10.102.204.48" from local_addresses(); "" when there is none."""
    return " · ".join("%s %s" % (iface_kind(i), ", ".join(a.split("/")[0] for a in lst)) for i, lst in addrs)


def _thalamus_row(state: dict, connected: bool) -> tuple[str, str, str]:
    st = (state or {}).get("state")
    if st in ("found", "started"):
        where = " · started by this window" if st == "started" else ""
        if connected:
            return "Camera Thalamus", GREEN, "running" + where
        return "Camera Thalamus", ORANGE, "running · connecting…"
    if st == "error":
        return "Camera Thalamus", RED, "problem (see Details)"
    if st == "off":
        return "Camera Thalamus", ORANGE, "not running"
    return "Camera Thalamus", ORANGE, "starting…"


def _logger_row(state: dict, has_servers: bool) -> tuple[str, str, str]:
    st = (state or {}).get("state")
    if not has_servers:
        return "Clock logger", GREY, "not started (no laptop address)"
    if st in ("found", "started"):
        return "Clock logger", GREEN, "running" + (" · started by this window" if st == "started" else "")
    if st == "error":
        return "Clock logger", RED, "problem (see Details)"
    if st == "off":
        return "Clock logger", ORANGE, "not running"
    return "Clock logger", ORANGE, "starting…"


def status_rows(thalamus: dict, logger: dict, nodes: list[str], camera_states: dict, connected: bool,
                laptops: list[dict], settings: dict, addresses: list, fps: Optional[dict] = None,
                gaps: Optional[dict] = None, note: Optional[str] = None,
                settings_warning: Optional[str] = None,
                webcam_problems: Optional[list] = None) -> list[tuple[str, str, str]]:
    """Rows [(label, level, text)] of the satellite window's status panel.
    thalamus/logger: window_processes.Service.ensure dicts; nodes: camera nodes; camera_states: node ->
    True/False/None; connected: control connection up; laptops: laptop_state dicts; fps: node -> frames/s for
    cameras whose preview shows frames; gaps: node -> seconds without frames (no_frames_gap) for cameras that
    stall; addresses: local_addresses().
    Rules: Camera Thalamus green running, orange starting/connecting, red error; a camera is green running
    (with its frame rate), orange off or without frames, grey while Thalamus is not connected; Clock logger
    green running, orange starting, red error, grey with no laptop address; a laptop is green answering,
    red not answering when none answers, orange when another one does; This computer green with addresses,
    orange without."""
    fps, gaps = fps or {}, gaps or {}
    rows = [_thalamus_row(thalamus, connected)]
    for i, n in enumerate(nodes, 1):
        label, on = "Camera %d" % i, camera_states.get(n)
        if not connected:
            rows.append((label, GREY, "%s · waiting for Thalamus" % n))
        elif on is None:
            rows.append((label, ORANGE, "%s · node not found yet (retrying)" % n))
        elif not on:
            rows.append((label, ORANGE, "%s · off" % n))
        elif n in gaps:
            rows.append((label, ORANGE, "%s · running · no frames for %.0f s" % (n, gaps[n])))
        elif n in fps:
            rows.append((label, GREEN, "%s · running · %.1f frames/s" % (n, fps[n])))
        else:
            rows.append((label, GREEN, "%s · running" % n))
    servers = laptop_servers(settings)
    rows.append(_logger_row(logger, bool(servers)))
    if not servers:
        rows.append(("Laptop", RED, "no address set (Settings…)"))
    answering = any(l["answering"] for l in laptops)
    logger_up = (logger or {}).get("state") in ("found", "started")
    for l in laptops or [{"label": lab, "address": addr, "answering": False, "short": "waiting for the first clock-log reading",
                          "pending": True} for lab, addr in servers]:
        addr = l.get("address") or ""
        where = "started outside this window" if addr.startswith("(") else addr
        text = " · ".join(p for p in (where, l["short"]) if p)
        if l["answering"]:
            level = GREEN
        elif l.get("pending") or not logger_up:
            level = GREY if l.get("pending") else ORANGE
        else:
            level = ORANGE if answering else RED
        rows.append(("Laptop (%s)" % l["label"], level, text))
    compact = addresses_compact(addresses)
    rows.append(("This computer", GREEN if compact else ORANGE, compact or "no IPv4 address found"))
    for prob in webcam_problems or []:
        rows.append(("Webcam", RED, prob))
    if note:
        rows.append(("Note", ORANGE, note))
    if settings_warning:
        rows.append(("Settings", ORANGE, "not saved (see Details)"))
    return rows


def overall_status(rows: list, n_cameras: int = 1) -> tuple[str, str]:
    """(level, text) of the big line: the first red or orange row as "label: text", else
    "All good — cameras on, laptop answering"."""
    return sp.overall_line(rows, "All good — %s on, laptop answering" % ("cameras" if n_cameras > 1 else "camera"))


def detail_items(thalamus: dict, logger: dict, control_error: Optional[str], clock_error: Optional[str],
                 settings_warning: Optional[str], webcam_errors: Optional[list] = None) -> list[tuple[str, Optional[str]]]:
    """(label, message) candidates for the Details section (see sp.detail_lines): errors, most important first."""
    return [("Camera Thalamus", (thalamus or {}).get("error")), ("Cameras", control_error),
            ("Webcams", "; ".join(webcam_errors) if webcam_errors else None),
            ("Clock logger", (logger or {}).get("error")), ("Clock log", clock_error),
            ("Settings", settings_warning)]

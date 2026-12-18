#!/usr/bin/env python3
"""Satellite camera computer window: one status line, nothing to start by hand.

Run on the SATELLITE camera computer (Ubuntu), e.g. from the desktop launcher or:

    satellite/camera_pc_window.sh [--screenshot PATH --quit-after SECONDS] [--fake]

On opening, workers (a) start the camera Thalamus (bash satellite/launch_satellite.sh) unless something
already answers on localhost:thalamus_port, (b) connect to it with the TLS certificates and switch every camera
node on (setting camera_nodes; [] = every THORCAM, WEBCAM or FFMPEG node in the config named by the setting
satellite_config, default configs/satellite_webcam.json = webcam1 and webcam2, the two Logitech C920 USB webcams;
configs/satellite_thorcam.json = the old Thorlabs cameras; one "Cameras: on/off" button for all), retrying until the nodes exist (when this window starts the Thalamus and the config has WEBCAM nodes, it first
resolves the serials in the config to /dev/videoN, writes configs/satellite_webcam.local.json, sets the v4l2 controls
of setting webcam_controls plus the exposure (setting webcam_exposure: fixed 31.2 ms / gain 128 by default, or automatic; sharpness 128;
cl.webcam_controls() builds the list) on each webcam found (satellite/webcam_setup.py) and starts Thalamus with that file; a
webcam that is not plugged in shows red with its serial and the other one still starts), (c) start satellite/clock_logger.py unless
something already answers on localhost:clock_log_port.  Status is polled every ~3 s: Thalamus, camera node,
and for each laptop address whether the laptop answers (newest ping row of the local clock log), plus this
computer's IPv4 addresses.  On close only the children this window started are stopped.

Settings: satellite/configs/camera_pc.local.json (git-ignored, created with defaults on the first run);
"Settings..." switches the cable and router connections on/off (use_cable, use_router), edits their laptop addresses and,
when the config has WEBCAM nodes, sets the webcam exposure (one setting for both webcams: exposure step, gain, "Use
automatic" / "Back to fixed" buttons).  Exposure changes are applied to the webcams live (300 ms after the last change, in a
worker thread, also while Thalamus streams) so the preview shows the effect; OK saves, Cancel applies the old values again;
OK with only exposure changes does not restart the clock logger.  A v4l2-ctl failure shows under Details ("Webcams").  Logs: satellite/logs/camera_thalamus.log, clock_logger.log.

--fake: nothing is started or contacted; canned values are shown (for screenshots).
Pictures: every frame of each camera, in colour, decoded at the width it is shown at (preview_mode "smooth", preview_fps 30);
preview_mode "keyframes" = about one grey picture per second, for a computer with little processor to spare.
Threads: as in satellite_window.py: the GUI thread never blocks; workers put results on a queue drained by a
0.5 s QTimer; a second, fast QTimer only draws a new picture when there is one.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parent), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import camera_pc_logic as cl  # noqa: E402
import preview as pv  # noqa: E402
import status_panel_logic as sp  # noqa: E402
import webcam_setup as ws  # noqa: E402
import window_processes as wp  # noqa: E402

TICK_MS = 500
PICTURE_TICK_MS = 10      # looks for a new picture this often (30 frames/s arrive every 33 ms); no new one = no work
POLL_S = 3.0
CAMERA_RETRY_S = 10.0
CLOCK_HTTP_TIMEOUT_S = 2.0
TITLE = "Satellite camera computer"
ICON_PATH = _HERE / "icons" / "satellite_camera.png"     # also named in camera_pc_window.desktop


def _short(exc, n=160):
    s = "%s: %s" % (type(exc).__name__, exc)
    return s if len(s) <= n else s[:n - 1] + "…"


def fetch_ping_tail(port: int, label: str, tail: int = 3) -> str:
    url = "http://127.0.0.1:%d/%s_ping.csv?tail=%d" % (port, label, tail)
    with urllib.request.urlopen(url, timeout=CLOCK_HTTP_TIMEOUT_S) as r:
        return r.read().decode("utf-8", "replace")


class Controller:
    def __init__(self, settings: dict, settings_path: Path = cl.SETTINGS_PATH, fake: bool = False,
                 make_control=None):
        self.settings, self.settings_path, self.fake = settings, Path(settings_path), fake
        self.q: queue.Queue = queue.Queue()
        self.settings_warning = None
        self.note = None                       # orange one-off note (e.g. restart the clock logger yourself)
        self.camera_wanted = True
        self.camera_on = None                  # all cameras on (True), any off (False), not known yet (None)
        self.camera_states: dict = {}          # node -> True/False/None
        try:
            sat_cfg = json.loads(cl.satellite_config_path(settings).read_text(encoding="utf-8"))
        except Exception:
            sat_cfg = None
        self.sat_cfg = sat_cfg
        self.webcam_problems: list = []        # red "Webcam" rows: a webcam that is not plugged in
        self.webcam_errors: list = []          # v4l2-ctl failures (Details)
        self.run = subprocess.run              # v4l2-ctl runner (tests replace it)
        self.by_id_dir = ws.BY_ID_DIR
        self.exposure_lock = threading.Lock()  # one live v4l2-ctl run at a time; the newest request wins
        self.exposure_pending = cl.webcam_exposure(settings)
        self.camera_nodes = cl.camera_nodes(settings, sat_cfg)
        self.connected = False
        self.control_error = None
        self.states = {"thalamus": {"state": "unknown", "text": "camera Thalamus: not checked yet", "error": None},
                       "logger": {"state": "unknown", "text": "clock logger: not checked yet", "error": None}}
        self.laptops: list[dict] = []
        self.clock_error = None
        self.addresses: list = []
        self.step = None
        self.supervising = self.polling = False
        self.last_poll = -1e9
        self.last_camera_try = -1e9
        self.control = None
        self.views_off = False                 # View=False sent to every camera node on this connection
        self.previews: dict = {}               # camera -> PreviewWorker (made once connected)
        self.preview_since: dict = {}          # camera -> when it was first seen Running with preview on
        self.fake_pictures: dict = {}
        if fake:
            self._fill_fake()
            return
        import receiver_service as rs
        port = int(settings["thalamus_port"])
        self.control = (make_control or rs.ThalamusControl)("localhost:%d" % port, cl.expand(settings["certs_dir"]))
        self.make_services()

    # -- children
    def make_services(self):
        s, py = self.settings, sys.executable
        port, cport = int(s["thalamus_port"]), int(s["clock_log_port"])
        thal = wp.ManagedProcess(
            "camera Thalamus", cl.thalamus_command(_HERE / "launch_satellite.sh"), _HERE.parent,
            cl.LOGS_DIR / "camera_thalamus.log", env=cl.thalamus_env(s, py),
            before_start=self._prepare_webcams if ws.has_webcam_nodes(self.sat_cfg) else None)
        self.thal_svc = wp.Service("camera Thalamus", lambda: wp.port_open("127.0.0.1", port), thal)
        proc = self._logger_proc()
        self.svc_lock = threading.Lock()
        self.logger_svc = wp.Service("clock logger", lambda: wp.port_open("127.0.0.1", cport), proc,
                                     enabled=proc is not None)

    def _prepare_webcams(self):
        """Just before this window starts the camera Thalamus (never when it finds one running): resolve the
        webcam serials to /dev/videoN into configs/satellite_webcam.local.json, set the v4l2 controls, and make
        launch_satellite.sh use that file.  A webcam that is missing is reported (red row) and its node is not
        switched on; the other one still starts."""
        out = _HERE / "configs" / "satellite_webcam.local.json"
        try:
            problems, errors = ws.prepare(cl.satellite_config_path(self.settings), out,
                                          cl.webcam_controls(self.settings), self.by_id_dir, self.run)
            resolved = json.loads(out.read_text(encoding="utf-8"))
        except Exception as exc:
            problems, errors, resolved = ["webcam configuration failed: " + _short(exc)], [], None
        self.webcam_problems, self.webcam_errors = problems, errors
        if resolved is None:
            return
        missing = {n["name"] for n in resolved.get("nodes", []) if n.get("type") == "WEBCAM" and "Camera" not in n}
        if missing and not self.settings.get("camera_nodes"):
            self.camera_nodes = [n for n in self.camera_nodes if n not in missing]
        self.thal_svc.proc.env = cl.thalamus_env(self.settings, sys.executable, config=out)

    def apply_webcam_exposure_live(self, exposure: dict):
        """Settings dialog: set this exposure on the webcams now (worker thread; also while Thalamus streams), not
        saved.  --fake: nothing is executed.  A v4l2-ctl failure ends up in webcam_errors (Details)."""
        self.exposure_pending = cl.webcam_exposure({"webcam_exposure": exposure})
        if self.fake or not ws.has_webcam_nodes(self.sat_cfg):
            return
        self._spawn("webcam", self._exposure_job)

    def _exposure_job(self):
        with self.exposure_lock:
            controls = cl.webcam_controls(dict(self.settings, webcam_exposure=self.exposure_pending))
            _problems, errors = ws.apply_to_webcams(self.sat_cfg, controls, self.by_id_dir, self.run)
        return {"errors": errors}

    def _logger_proc(self):
        if not cl.laptop_servers(self.settings):    # clock_logger.py needs at least one --server
            return None
        return wp.ManagedProcess(
            "clock logger", cl.clock_logger_command(sys.executable, _HERE / "clock_logger.py", self.settings),
            _HERE.parent, cl.LOGS_DIR / "clock_logger.log")

    def _fill_fake(self):
        self.states = {"thalamus": {"state": "found", "text": "camera Thalamus: found running", "error": None},
                       "logger": {"state": "started", "text": "clock logger: started here", "error": None}}
        self.connected, self.camera_on = True, True
        self.camera_states = {n: True for n in self.camera_nodes}
        self.laptops = [
            {"label": "cable", "address": "192.168.50.20", "answering": True,
             "text": "laptop (cable) 192.168.50.20: answering, round trip 1.2 ms", "short": "answering · 1.2 ms"},
            {"label": "router", "address": "192.168.1.50", "answering": False,
             "text": "laptop (router) 192.168.1.50: no answer for 40 s", "short": "no answer for 40 s"}]
        self.addresses = [("enp3s0", ["192.168.50.10/24"]), ("wlp2s0", ["192.168.1.37/24"])]
        w, h = cl.PREVIEW_WIDTH, cl.PREVIEW_WIDTH * 4 // 5
        for i, n in enumerate(self.camera_nodes):    # synthetic grey gradients (a different slope per camera)
            row = lambda y: bytes((x * (i + 1) * 255 // (w * 2) + y * 120 // h) % 256 for x in range(w))
            self.fake_pictures[n] = (w, h, w, b"".join(row(y) for y in range(h)))

    # -- background jobs
    def _spawn(self, name, fn):
        def run():
            try:
                self.q.put((name, fn()))
            except Exception as exc:
                self.q.put((name, {"error": _short(exc)}))
        threading.Thread(target=run, daemon=True, name="campc-" + name).start()

    def tick(self, now=None):
        now = time.monotonic() if now is None else now
        self._drain()
        if self.fake or now - self.last_poll < POLL_S:
            return
        self.last_poll = now
        if not self.supervising:
            self.supervising = True
            self._spawn("supervise", self._supervise)
        if not self.polling:
            self.polling = True
            self._spawn("clock", self._poll_clock)

    # -- previews
    def _ensure_previews(self):
        """Once connected: one PreviewWorker per camera on <camera>_h264 (they follow reconnects themselves)."""
        if self.previews or self.fake or not self.connected:
            return
        mode, fps = cl.preview_mode_fps(self.settings)
        if fps <= 0:
            return
        on = bool(self.settings.get("preview_enabled", True))
        for n in self.camera_nodes:
            w = pv.PreviewWorker(self.control, cl.preview_node(n), fps, cl.PREVIEW_WIDTH, enabled=on, mode=mode)
            w.start()
            self.previews[n] = w

    @property
    def preview_available(self) -> bool:
        return self.fake or cl.preview_mode_fps(self.settings)[1] > 0

    @property
    def preview_on(self) -> bool:
        return bool(self.settings.get("preview_enabled", True)) and self.preview_available

    def set_preview(self, on: bool):
        """Preview button: off unsubscribes every image stream; the choice is saved (atomic)."""
        self.settings["preview_enabled"] = bool(on)
        for w in self.previews.values():
            w.set_enabled(on)
        self.preview_since.clear()
        if not self.fake:
            warn = cl.save_settings(self.settings, self.settings_path)
            if warn:
                self.settings_warning = warn

    def preview_snaps(self, now=None) -> dict:
        """camera -> {"enabled", "fps", "frame_age_s", "picture", "picture_seq", "error"} (None: no worker yet)."""
        if self.fake:
            on = self.preview_on
            return {n: {"enabled": on, "fps": 15.0, "frame_age_s": 0.05, "picture": self.fake_pictures[n],
                        "picture_format": "gray",
                        "picture_seq": 1, "error": None} for n in self.camera_nodes}
        return {n: (self.previews[n].snapshot() if n in self.previews else None) for n in self.camera_nodes}

    def latest_picture(self, n):
        """(picture_seq, picture, picture_format) of camera n, or None (no worker, or canned pictures)."""
        w = self.previews.get(n)
        return w.latest() if w is not None and self.preview_on else None

    def set_picture_width(self, n, shown_px):
        """Camera n is shown shown_px wide: decode its next pictures at that width (sharp, and no more work than needed)."""
        w = self.previews.get(n)
        if w is not None:
            w.set_width(cl.preview_width(shown_px))

    def _frame_gaps(self, snaps: dict, now: float) -> dict:
        """node -> seconds without frames, for cameras that are Running with the preview on and stall."""
        out = {}
        for n in self.camera_nodes:
            snap = snaps.get(n)
            running = self.camera_states.get(n)
            on = self.preview_on and snap is not None and snap["enabled"]
            if not (on and running):
                self.preview_since.pop(n, None)
                continue
            since = self.preview_since.setdefault(n, now)
            gap = cl.no_frames_gap(running, on, snap["frame_age_s"], now - since)
            if gap is not None:
                out[n] = gap
        return out

    def set_details_open(self, on: bool):
        """Details section opened/closed: remembered in the settings file (key details_open)."""
        self.settings["details_open"] = bool(on)
        if not self.fake:
            warn = cl.save_settings(self.settings, self.settings_path)
            if warn:
                self.settings_warning = warn

    def set_indicators_open(self, on: bool):
        """Indicator box opened/closed: remembered in the settings file (key indicators_open)."""
        self.settings["indicators_open"] = bool(on)
        if not self.fake:
            warn = cl.save_settings(self.settings, self.settings_path)
            if warn:
                self.settings_warning = warn

    def _drain(self):
        while True:
            try:
                name, res = self.q.get_nowait()
            except queue.Empty:
                return
            if name == "supervise":
                self.supervising = False
                self.states = res.get("states", self.states)
                self.connected = res.get("connected", False)
                self.camera_on = res.get("camera_on")
                self.camera_states = res.get("camera_states", {})
                self.control_error = res.get("error")
                self.step = res.get("step")
            elif name == "clock":
                self.polling = False
                self.laptops = res.get("laptops", [])
                self.clock_error = res.get("error")
                self.addresses = res.get("addresses", self.addresses)
            elif name == "webcam":
                self.webcam_errors = [res["error"]] if "error" in res else res.get("errors", [])
            elif name == "restart":
                self.note = res.get("note")

    def _supervise(self):
        now = time.monotonic()
        with self.svc_lock:   # never while Settings is swapping the clock logger (see apply_settings)
            states = {"thalamus": self.thal_svc.ensure(now), "logger": self.logger_svc.ensure(now)}
        out = {"states": states, "connected": False, "camera_on": None, "error": None, "step": None}
        if states["thalamus"]["state"] not in ("found", "started"):
            return out
        try:
            if not self.control.connected:
                self.control.connect()          # bounded by its own timeout; raises ServiceError
                self.views_off = False          # a new connection: switch the viewers off again
            out["connected"] = True
            if not self.views_off:
                self._hide_viewers()
            states, missing = {}, []
            retry = now - self.last_camera_try >= CAMERA_RETRY_S
            for node in self.camera_nodes:
                cam = self.control.get_node(node)
                if cam is None:
                    states[node] = None
                    missing.append(node)
                    continue
                on = bool(cam.get("Running"))
                if on != self.camera_wanted and retry:
                    self.control.set_node_property(node, "Running", self.camera_wanted)
                    on = self.camera_wanted
                states[node] = on
            if retry:
                self.last_camera_try = now
            out["camera_states"] = states
            out["camera_on"] = cl.cameras_on(states)
            if missing:
                out["error"] = "Thalamus has no node %s yet (retrying)" % ", ".join(repr(m) for m in missing)
        except Exception as exc:
            out["error"] = _short(exc, 200)
            try:
                self.control.close()
            except Exception:
                pass
        return out

    def _hide_viewers(self):
        """Once per connection: View = False on every camera node, so Thalamus opens no preview window of its own
        (the pictures are in this window). Runs in the supervise worker, never in the GUI thread. A node that is
        not there yet is retried at the next poll; any other failure is left to the next poll as well."""
        try:
            for node in self.camera_nodes:
                if self.control.get_node(node) is not None:
                    self.control.set_node_property(node, "View", False)
                else:
                    return
            self.views_off = True
        except Exception:
            pass

    def _poll_clock(self):
        s, laptops, err = self.settings, [], None
        served = []
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/" % int(s["clock_log_port"]),
                                        timeout=CLOCK_HTTP_TIMEOUT_S) as r:
                served = cl.served_labels(r.read().decode("utf-8", "replace"))
        except Exception:
            pass                       # logger not up yet: only the configured labels are shown
        for label, addr in cl.labels_to_poll(cl.laptop_servers(s), served):
            row, e = None, None
            try:
                row = cl.parse_ping_tail(fetch_ping_tail(int(s["clock_log_port"]), label))
            except urllib.error.HTTPError as exc:
                if exc.code != 404:      # 404: the logger has not written this label yet
                    e = _short(exc, 80)
            except Exception as exc:
                e = _short(exc, 80)
            laptops.append(cl.laptop_state(label, addr, row, time.monotonic_ns(), e))
        laptops = cl.keep_laptop_rows(laptops, {lab for lab, _ in cl.laptop_servers(s)})
        try:
            addrs = cl.local_addresses()
        except Exception as exc:
            addrs, err = [], "could not list addresses: " + _short(exc, 80)
        return {"laptops": laptops, "addresses": addrs, "error": err}

    def toggle_camera(self):
        self.camera_wanted = not bool(self.camera_on)
        self.last_camera_try = -1e9
        self.last_poll = -1e9

    def apply_settings(self, cable: str, router: str, use_cable: bool = True, use_router: bool = True,
                       webcam_exposure: Optional[dict] = None):
        """Settings dialog OK: save; restart the clock logger only if this window started it and a connection
        setting changed (an OK with only exposure changes leaves the logger alone).  webcam_exposure (already applied
        live by the dialog) is repaired and stored; None keeps the old one."""
        before = (self.settings.get("laptop_address_cable"), self.settings.get("laptop_address_router"),
               bool(self.settings.get("use_cable", True)), bool(self.settings.get("use_router", True)))
        if webcam_exposure is not None:
            self.settings["webcam_exposure"] = cl.webcam_exposure({"webcam_exposure": webcam_exposure})
            self.exposure_pending = dict(self.settings["webcam_exposure"])
        self.settings["laptop_address_cable"] = cable.strip()
        self.settings["laptop_address_router"] = router.strip()
        self.settings["use_cable"] = bool(use_cable)
        self.settings["use_router"] = bool(use_router)
        if self.fake:
            return
        self.settings_warning = cl.save_settings(self.settings, self.settings_path)
        svc = self.logger_svc
        external = self.states["logger"]["state"] == "found"
        if (cable.strip(), router.strip(), bool(use_cable), bool(use_router)) == before:
            pass                                    # nothing about the laptop connections changed
        elif not external:
            old = svc.proc

            def restart():
                # Swap in the new logger BEFORE stopping the old one, under the lock the supervise worker also
                # takes: otherwise supervise could see the old one die and restart it with the OLD command line
                # (2026-11-30: router address saved, logger kept running with --server cable only).
                with self.svc_lock:
                    svc.proc = self._logger_proc()  # new command line; t_start None: starts at the next poll
                    svc.enabled = svc.proc is not None
                    svc.last_error = None
                    if old is not None:
                        old.stop()
                return {"note": None}
            self._spawn("restart", restart)
            self.last_poll = -1e9
        else:
            self.note = "laptop addresses saved; the clock logger was not started by this window: restart it yourself"
        self.last_poll = -1e9

    def view(self):
        t, lg = self.states["thalamus"], self.states["logger"]
        self._ensure_previews()
        snaps = self.preview_snaps()
        now = time.monotonic()
        gaps = self._frame_gaps(snaps, now)
        fps = {n: s["fps"] for n, s in snaps.items()
               if s is not None and s["enabled"] and self.preview_on and s["frame_age_s"] is not None
               and s["frame_age_s"] <= cl.NO_FRAMES_WARN_S}
        rows = cl.status_rows(t, lg, self.camera_nodes, self.camera_states, self.connected, self.laptops,
                              self.settings, self.addresses, fps=fps, gaps=gaps, note=self.note,
                              settings_warning=self.settings_warning, webcam_problems=self.webcam_problems)
        level, text = cl.overall_status(rows, len(self.camera_nodes))
        details = sp.detail_lines(
            cl.detail_items(t, lg, self.control_error, self.clock_error, self.settings_warning,
                            self.webcam_errors), rows)
        return {"level": level, "text": text, "rows": rows, "details": details,
                "button": ("Cameras: on" if self.camera_on else "Cameras: off") if len(self.camera_nodes) > 1
                          else ("Camera: on" if self.camera_on else "Camera: off"),
                "note": self.note, "previews": snaps, "preview_on": self.preview_on,
                "preview_available": self.preview_available}

    def shutdown(self):
        """Stop only the children this window started."""
        if self.fake:
            return
        for w in self.previews.values():
            try:
                w.stop()
            except Exception:
                pass
        try:
            self.control.close()
        except Exception:
            pass
        for svc in (self.logger_svc, self.thal_svc):
            try:
                svc.shutdown()
            except Exception:
                pass


def _qt():
    """All Qt names from PyQt6 (QtWidgets + QtCore + QtGui) in one namespace. thalamus.qt does not re-export every
    widget the dialog needs (2026-11-30: clicking Settings... closed the window)."""
    from PyQt6 import QtWidgets, QtCore, QtGui

    class _Q:
        pass
    m = _Q()
    for mod in (QtGui, QtCore, QtWidgets):
        for k in dir(mod):
            if not k.startswith("_"):
                setattr(m, k, getattr(mod, k))
    return m


def build_window(ctrl: Controller):
    import status_widgets as sw
    q = _qt()
    W = sw.build(q)

    class SettingsDialog(q.QDialog):
        """Connections to the laptop's clock: each one on/off with its laptop address (kept when off); and, when the
        config has WEBCAM nodes, the webcam exposure and sharpness (applied live through ctrl, undone by Cancel)."""
        APPLY_DELAY_MS = 300

        def __init__(self, parent, s):
            super().__init__(parent)
            self.setWindowTitle("Settings")
            self.setMinimumWidth(440)
            v = q.QVBoxLayout(self)
            box = q.QGroupBox("Connections to the laptop")
            grid = q.QGridLayout(box)
            self.use_cable = q.QCheckBox("Cable")
            self.use_router = q.QCheckBox("Router (Wi-Fi)")
            self.cable = q.QLineEdit(s["laptop_address_cable"])
            self.router = q.QLineEdit(s["laptop_address_router"])
            self.cable.setPlaceholderText("e.g. 192.168.50.20")
            self.router.setPlaceholderText("e.g. 192.168.0.222")
            self.use_cable.setChecked(bool(s.get("use_cable", True)))
            self.use_router.setChecked(bool(s.get("use_router", True)))
            for r, (chk, edit) in enumerate(((self.use_cable, self.cable), (self.use_router, self.router))):
                chk.setMinimumWidth(130)
                grid.addWidget(chk, r, 0)
                grid.addWidget(q.QLabel("laptop address"), r, 1)
                grid.addWidget(edit, r, 2)
                chk.toggled.connect(self.check)
                edit.textChanged.connect(self.check)
            grid.setColumnStretch(2, 1)
            v.addWidget(box)
            hint = q.QLabel("A connection that is off is not pinged; its address is kept.")
            hint.setStyleSheet("color: #777;")
            v.addWidget(hint)
            self.has_exposure = ws.has_webcam_nodes(ctrl.sat_cfg)
            self.exposure_start = cl.webcam_exposure(s)      # what Cancel puts back
            self.exposure_sent = dict(self.exposure_start)   # what the webcams were last told
            self.exposure_mode = self.exposure_start["mode"]
            if self.has_exposure:
                self._build_exposure(v)
            self.error = q.QLabel("")
            self.error.setWordWrap(True)
            self.error.setStyleSheet("color: #d32f2f;")
            v.addWidget(self.error)
            self.bb = q.QDialogButtonBox(q.QDialogButtonBox.StandardButton.Ok | q.QDialogButtonBox.StandardButton.Cancel)
            self.bb.accepted.connect(self.accept)
            self.bb.rejected.connect(self.reject)
            v.addWidget(self.bb)
            self.check()

        def _build_exposure(self, v):
            box = q.QGroupBox("Webcam exposure and sharpness")
            grid = q.QGridLayout(box)
            self.exposure_combo = q.QComboBox()
            for step in cl.EXPOSURE_STEPS:
                self.exposure_combo.addItem(cl.exposure_label(step), step)
            self.gain_slider = q.QSlider(q.Qt.Orientation.Horizontal)
            self.gain_spin = q.QSpinBox()
            self.sharp_slider = q.QSlider(q.Qt.Orientation.Horizontal)
            self.sharp_spin = q.QSpinBox()
            for w in (self.gain_slider, self.gain_spin):
                w.setRange(*cl.GAIN_RANGE)
            for w in (self.sharp_slider, self.sharp_spin):
                w.setRange(*cl.SHARPNESS_RANGE)
                w.setValue(self.exposure_start["sharpness"])
            self.exposure_combo.setCurrentIndex(
                max(0, self.exposure_combo.findData(self.exposure_start["exposure_time_absolute"])))
            self.gain_slider.setValue(self.exposure_start["gain"])
            self.gain_spin.setValue(self.exposure_start["gain"])
            grid.addWidget(q.QLabel("Exposure"), 0, 0)
            grid.addWidget(self.exposure_combo, 0, 1, 1, 2)
            grid.addWidget(q.QLabel("Gain"), 1, 0)
            grid.addWidget(self.gain_slider, 1, 1)
            grid.addWidget(self.gain_spin, 1, 2)
            grid.addWidget(q.QLabel("Sharpness"), 2, 0)
            grid.addWidget(self.sharp_slider, 2, 1)
            grid.addWidget(self.sharp_spin, 2, 2)
            self.sharp_warning = q.QLabel("")         # one line, always there: the dialog does not jump
            self.sharp_warning.setStyleSheet("color: #e65100;")
            grid.addWidget(self.sharp_warning, 3, 0, 1, 3)
            self.auto_btn = q.QPushButton("Use automatic exposure")
            self.fixed_btn = q.QPushButton("Back to defaults")
            self.fixed_btn.setToolTip("Fixed exposure %g ms, gain %d, sharpness %d" % (
                cl.DEFAULT_EXPOSURE["exposure_time_absolute"] / 10, cl.DEFAULT_EXPOSURE["gain"],
                cl.DEFAULT_EXPOSURE["sharpness"]))
            btns = q.QHBoxLayout()
            btns.addWidget(self.auto_btn)
            btns.addWidget(self.fixed_btn)
            grid.addLayout(btns, 4, 0, 1, 3)
            self.exposure_status = q.QLabel("")
            grid.addWidget(self.exposure_status, 5, 0, 1, 3)
            grid.setColumnStretch(1, 1)
            v.addWidget(box)
            hint = q.QLabel("Automatic exposure runs slightly below 30 frames/s (29.93); fixed 31.2 ms runs at 30.0.")
            hint.setWordWrap(True)
            hint.setStyleSheet("color: #777;")
            v.addWidget(hint)
            self.apply_timer = q.QTimer(self)
            self.apply_timer.setSingleShot(True)
            self.apply_timer.setInterval(self.APPLY_DELAY_MS)
            self.apply_timer.timeout.connect(self.send_exposure)
            self.exposure_combo.currentIndexChanged.connect(self.exposure_changed)
            self.gain_slider.valueChanged.connect(self.gain_spin.setValue)
            self.gain_spin.valueChanged.connect(self.gain_slider.setValue)
            self.gain_slider.valueChanged.connect(self.exposure_changed)
            self.sharp_slider.valueChanged.connect(self.sharp_spin.setValue)
            self.sharp_spin.valueChanged.connect(self.sharp_slider.setValue)
            self.sharp_slider.valueChanged.connect(self.exposure_changed)
            self.auto_btn.clicked.connect(lambda: self.set_exposure_mode("auto"))
            self.fixed_btn.clicked.connect(self.back_to_fixed)
            self.show_exposure_mode()

        def exposure(self) -> dict:
            """The exposure the dialog shows now (a webcam_exposure setting value)."""
            if not self.has_exposure:
                return dict(self.exposure_start)
            return {"mode": self.exposure_mode, "exposure_time_absolute": int(self.exposure_combo.currentData()),
                    "gain": int(self.gain_slider.value()), "sharpness": int(self.sharp_slider.value())}

        def show_exposure_mode(self):
            auto = self.exposure_mode == "auto"
            for w in (self.exposure_combo, self.gain_slider, self.gain_spin):
                w.setEnabled(not auto)
            self.auto_btn.setEnabled(not auto)
            self.exposure_status.setText(cl.exposure_status(self.exposure()))
            self.sharp_warning.setText(cl.sharpness_warning(self.exposure()["sharpness"]))

        def set_exposure_mode(self, mode):
            self.exposure_mode = mode
            self.exposure_changed()

        def back_to_fixed(self):
            self.exposure_mode = "fixed"
            self.exposure_combo.setCurrentIndex(self.exposure_combo.findData(cl.DEFAULT_EXPOSURE["exposure_time_absolute"]))
            self.gain_slider.setValue(cl.DEFAULT_EXPOSURE["gain"])
            self.sharp_slider.setValue(cl.DEFAULT_EXPOSURE["sharpness"])
            self.exposure_changed()      # (also when the values were already the default: the mode changed)

        def exposure_changed(self, *_):
            if not hasattr(self, "apply_timer"):
                return
            self.show_exposure_mode()
            self.apply_timer.start()               # debounce: a slider drag sends one request, not one per step

        def send_exposure(self):
            """Tell the webcams the dialog's exposure (worker thread in ctrl; this never blocks Qt)."""
            self.apply_timer.stop()
            e = self.exposure()
            if e != self.exposure_sent:
                self.exposure_sent = e
                ctrl.apply_webcam_exposure_live(e)

        def accept(self):
            if self.has_exposure:
                self.send_exposure()               # a change still waiting for the 300 ms is sent now
            super().accept()

        def reject(self):
            if self.has_exposure:
                self.apply_timer.stop()
                if self.exposure_sent != self.exposure_start:
                    self.exposure_sent = dict(self.exposure_start)
                    ctrl.apply_webcam_exposure_live(self.exposure_start)   # Cancel: the previous values again
            super().reject()

        def check(self, *_):
            if not hasattr(self, "bb"):          # signals fire while __init__ is still building the widgets
                return
            self.cable.setEnabled(self.use_cable.isChecked())
            self.router.setEnabled(self.use_router.isChecked())
            errs = cl.validate_connections(self.use_cable.isChecked(), self.cable.text(),
                                           self.use_router.isChecked(), self.router.text())
            self.error.setText("\n".join(errs))
            self.bb.button(q.QDialogButtonBox.StandardButton.Ok).setEnabled(not errs)

    class Window(q.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(TITLE)
            self.setMinimumWidth(520)
            self.shown = {}
            lay = q.QVBoxLayout(self)
            self.panel = W.StatusPanel(bool(ctrl.settings.get("indicators_open", True)), self.indicators_toggled)
            self.cam_btn = q.QPushButton()
            self.cam_btn.clicked.connect(ctrl.toggle_camera)
            self.set_btn = q.QPushButton("Settings…")
            self.set_btn.clicked.connect(self.open_settings)
            self.preview_btn = q.QPushButton()
            self.preview_btn.clicked.connect(self.toggle_preview)
            for b in (self.cam_btn, self.preview_btn, self.set_btn):
                b.setFixedHeight(sw.BUTTON_HEIGHT)
            self.preview_btn.setMinimumWidth(sw.SECONDARY_BUTTON_WIDTH)
            self.set_btn.setMinimumWidth(sw.SECONDARY_BUTTON_WIDTH)
            row = q.QHBoxLayout()
            row.addWidget(self.cam_btn, 2)
            row.addWidget(self.preview_btn, 1)
            row.addWidget(self.set_btn, 1)
            self.pics_holder = q.QWidget()
            pics = q.QHBoxLayout(self.pics_holder)
            pics.setContentsMargins(0, 0, 0, 0)
            self.pics, self.caps = {}, {}
            for n in ctrl.camera_nodes:      # one picture + caption per camera, side by side
                col = q.QVBoxLayout()
                pic = W.AspectLabel()        # keeps the picture's aspect ratio: no grey bars
                pic.setText("waiting for the camera…")
                cap = q.QLabel("")
                cap.setStyleSheet("color: #555;")
                col.addWidget(pic)
                col.addWidget(cap)
                col.addStretch(1)
                pics.addLayout(col, 1)
                self.pics[n], self.caps[n] = pic, cap
            self.details = W.DetailsSection(bool(ctrl.settings.get("details_open", False)), self.details_toggled)
            lay.addWidget(self.panel)
            lay.addLayout(row)
            lay.addWidget(self.pics_holder)
            lay.addStretch(1)
            lay.addWidget(self.details)
            self._pics_visible = None
            scr = q.QApplication.primaryScreen()
            self._avail = scr.availableGeometry() if scr else None
            self.timer = q.QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(TICK_MS)
            self.pic_timer = q.QTimer(self)
            self.pic_timer.setTimerType(q.Qt.TimerType.PreciseTimer)
            self.pic_timer.timeout.connect(self.draw_new_pictures)
            self.pic_timer.start(PICTURE_TICK_MS)
            self.refresh()
            self.fit()

        def fit(self):
            """Size the window to what it shows now: wide enough for the pictures side by side (PREVIEW_WIDTH each), as
            high as the layout needs at that width; never beyond the screen."""
            w = cl.PREVIEW_WIDTH * len(ctrl.camera_nodes) + 40 if self._pics_visible else 560
            w = max(w, self.layout().minimumSize().width())   # the open indicator box keeps one line per row
            if self._avail:
                w = min(w, self._avail.width() - 40)
            h = self.layout().totalHeightForWidth(w)
            if self._avail:
                h = min(h, self._avail.height() - 60)
            self.resize(w, h)

        def refresh(self):
            try:
                ctrl.tick()
                v = ctrl.view()
            except Exception as exc:  # the window must never crash
                v = {"level": cl.RED, "text": "internal error: %s" % _short(exc), "rows": [], "details": [],
                     "button": self.cam_btn.text() or "Camera: off"}
            self.panel.set_overall(v["level"], v["text"])
            self.panel.set_rows(v.get("rows") or [])
            self.details.set_lines(v.get("details") or [])
            self.cam_btn.setText(v["button"])
            self.show_previews(v)

        def indicators_toggled(self, on):
            ctrl.set_indicators_open(on)
            q.QTimer.singleShot(0, self.fit)

        def details_toggled(self, on):
            ctrl.set_details_open(on)
            q.QTimer.singleShot(0, self.fit)

        def toggle_preview(self):
            ctrl.set_preview(not ctrl.preview_on)
            self.shown = {}
            self.refresh()

        def show_previews(self, v):
            snaps = v.get("previews") or {}
            on = bool(v.get("preview_on"))
            self.preview_btn.setText("Preview: on" if on else "Preview: off")
            self.preview_btn.setEnabled(bool(v.get("preview_available", True)))
            if on != self._pics_visible:       # preview off collapses the picture area and shrinks the window
                first = self._pics_visible is None
                self._pics_visible = on
                self.pics_holder.setVisible(on)
                if not first:
                    q.QTimer.singleShot(0, self.fit)
            if not on:
                self.shown = {}
                return
            for n, pic in self.pics.items():
                snap = snaps.get(n)
                cap = self.caps[n]
                if snap is None or not snap["enabled"]:
                    cap.setText("")
                    self.shown.pop(n, None)
                    pic.set_picture(None)
                    pic.setText("waiting for the camera…")
                    continue
                cap.setText(cl.preview_caption(n, snap["fps"], snap["frame_age_s"], None))
                if snap["picture"] is None:
                    pic.set_picture(None)
                    pic.setText(cl.preview_caption(n, snap["fps"], snap["frame_age_s"], snap["error"]))
                    continue
                ctrl.set_picture_width(n, pic.width() * pic.devicePixelRatioF())
                self.draw_picture(n, snap["picture_seq"], snap["picture"], snap["picture_format"])

        def draw_new_pictures(self):
            """Fast timer: only pictures that are new; texts, captions and the empty state stay with refresh()."""
            if not self._pics_visible:
                return
            try:
                for n in self.pics:
                    new = ctrl.latest_picture(n)
                    if new is not None and new[1] is not None:
                        self.draw_picture(n, *new)
            except Exception as exc:      # the window must never crash
                ctrl.note = "picture: %s" % _short(exc)

        def draw_picture(self, n, seq, picture, fmt):
            if self.shown.get(n) == seq:
                return
            self.shown[n] = seq
            w, h, stride, data = picture
            F = q.QImage.Format
            img = q.QImage(data, w, h, stride, F.Format_RGB888 if fmt == "rgb888" else F.Format_Grayscale8)
            if abs(h / w - self.pics[n].ratio()) > 0.003:           # (h is rounded: no new layout for a fraction of a pixel)
                self.pics[n].set_ratio(h / w)
                if not self.isMaximized() and not self.isFullScreen():
                    q.QTimer.singleShot(0, self.fit)                # the first picture: no empty strip under it
            self.pics[n].set_picture(q.QPixmap.fromImage(img))      # copies the pixels

        def make_settings_dialog(self):
            return SettingsDialog(self, ctrl.settings)

        def open_settings(self):
            try:   # an exception in a Qt slot would end the whole program
                d = self.make_settings_dialog()
                if d.exec():
                    ctrl.apply_settings(d.cable.text(), d.router.text(),
                                        d.use_cable.isChecked(), d.use_router.isChecked(),
                                        d.exposure() if d.has_exposure else None)
                    self.refresh()
            except Exception as exc:
                q.QMessageBox.warning(self, "Settings", "Settings could not be opened or saved:\n%s" % _short(exc))

        def closeEvent(self, event):
            self.timer.stop()
            self.pic_timer.stop()
            event.accept()

    return Window()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=TITLE)
    ap.add_argument("--settings", default=str(cl.SETTINGS_PATH))
    ap.add_argument("--screenshot", help="save a screenshot of the window to this PNG after --quit-after s, then quit")
    ap.add_argument("--quit-after", type=float, default=0.0, help="quit after this many seconds (0 = run until closed)")
    ap.add_argument("--fake", action="store_true", help="start and contact nothing; show canned values")
    ap.add_argument("--screenshot-settings", metavar="PATH",
                    help="with --fake: open the Settings dialog, save a screenshot of it to PATH, then quit")
    a = ap.parse_args(argv)
    if a.fake and not os.environ.get("QT_QPA_PLATFORM") and a.screenshot:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    settings_path = Path(a.settings)
    if a.fake:
        settings, warning = dict(cl.DEFAULT_SETTINGS), None   # fake mode never writes the settings file
        settings["laptop_address_router"] = "192.168.1.50"
    else:
        settings, warning = cl.load_settings(settings_path)
    q = _qt()
    app = q.QApplication(sys.argv[:1])
    app.setWindowIcon(q.QIcon(str(ICON_PATH)))    # title bar and dock (a missing file just means no icon)
    ctrl = Controller(settings, settings_path, fake=a.fake)
    ctrl.settings_warning = warning
    win = build_window(ctrl)
    win.show()
    if a.screenshot_settings:
        def shot_settings():
            d = win.make_settings_dialog()
            d.show()
            q.QTimer.singleShot(300, lambda: (d.grab().save(a.screenshot_settings),
                                              print("screenshot:", a.screenshot_settings), app.quit()))
        q.QTimer.singleShot(500, shot_settings)
    elif a.screenshot or a.quit_after:
        def finish():
            if a.screenshot:
                win.grab().save(a.screenshot)
                print("screenshot:", a.screenshot)
                print("status:", ctrl.view()["text"])
            app.quit()
        q.QTimer.singleShot(int((a.quit_after or 3.0) * 1000), finish)
    rc = app.exec()
    ctrl.shutdown()
    sys.stdout.flush()
    os._exit(rc)  # ThalamusThread's worker thread is not a daemon and blocks a normal exit


if __name__ == "__main__":
    sys.exit(main())

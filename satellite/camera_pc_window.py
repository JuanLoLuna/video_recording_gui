#!/usr/bin/env python3
"""Satellite camera computer window: one status line, nothing to start by hand.

Run on the SATELLITE camera computer (Ubuntu), e.g. from the desktop launcher or:

    satellite/camera_pc_window.sh [--screenshot PATH --quit-after SECONDS] [--fake]

On opening, workers (a) start the camera Thalamus (bash satellite/launch_satellite.sh) unless something
already answers on localhost:thalamus_port, (b) connect to it with the TLS certificates and switch every camera
node on (setting camera_nodes; [] = every THORCAM node in configs/satellite_thorcam.json, today thorcam1 and
thorcam2; one "Cameras: on/off" button for all), retrying until the nodes exist, (c) start satellite/clock_logger.py unless
something already answers on localhost:clock_log_port.  Status is polled every ~3 s: Thalamus, camera node,
and for each laptop address whether the laptop answers (newest ping row of the local clock log), plus this
computer's IPv4 addresses.  On close only the children this window started are stopped.

Settings: satellite/configs/camera_pc.local.json (git-ignored, created with defaults on the first run);
"Settings..." edits the two laptop addresses.  Logs: satellite/logs/camera_thalamus.log, clock_logger.log.

--fake: nothing is started or contacted; canned values are shown (for screenshots).
Threads: as in satellite_window.py: the GUI thread never blocks; workers put results on a queue drained by a
0.5 s QTimer.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parent), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import camera_pc_logic as cl  # noqa: E402
import preview as pv  # noqa: E402
import window_processes as wp  # noqa: E402

TICK_MS = 500
POLL_S = 3.0
CAMERA_RETRY_S = 10.0
CLOCK_HTTP_TIMEOUT_S = 2.0
COLORS = {cl.GREEN: "#2e9e44", cl.ORANGE: "#e08a00", cl.RED: "#d32f2f"}
TITLE = "Satellite camera computer"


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
            sat_cfg = json.loads(cl.SATELLITE_CONFIG.read_text(encoding="utf-8"))
        except Exception:
            sat_cfg = None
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
            cl.LOGS_DIR / "camera_thalamus.log", env=cl.thalamus_env(s, py))
        self.thal_svc = wp.Service("camera Thalamus", lambda: wp.port_open("127.0.0.1", port), thal)
        proc = self._logger_proc()
        self.svc_lock = threading.Lock()
        self.logger_svc = wp.Service("clock logger", lambda: wp.port_open("127.0.0.1", cport), proc,
                                     enabled=proc is not None)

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
            {"label": "cable", "answering": True,
             "text": "laptop (cable) 192.168.50.20: answering, round trip 1.2 ms"},
            {"label": "router", "answering": False, "text": "laptop (router) 192.168.1.50: no answer for 40 s"}]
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
        fps = float(self.settings.get("preview_max_fps", 1) or 0)
        if fps <= 0:
            return
        on = bool(self.settings.get("preview_enabled", True))
        for n in self.camera_nodes:
            w = pv.PreviewWorker(self.control, cl.preview_node(n), fps, cl.PREVIEW_WIDTH, enabled=on)
            w.start()
            self.previews[n] = w

    @property
    def preview_available(self) -> bool:
        return self.fake or float(self.settings.get("preview_max_fps", 1) or 0) > 0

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
                        "picture_seq": 1, "error": None} for n in self.camera_nodes}
        return {n: (self.previews[n].snapshot() if n in self.previews else None) for n in self.camera_nodes}

    def _frame_warnings(self, snaps: dict, now: float) -> list[str]:
        out = []
        for n in self.camera_nodes:
            snap = snaps.get(n)
            running = self.camera_states.get(n)
            on = self.preview_on and snap is not None and snap["enabled"]
            if not (on and running):
                self.preview_since.pop(n, None)
                continue
            since = self.preview_since.setdefault(n, now)
            w = cl.no_frames_warning(n, running, on, snap["frame_age_s"], now - since)
            if w:
                out.append(w)
        return out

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
            out["connected"] = True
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
        try:
            addrs = cl.local_addresses()
        except Exception as exc:
            addrs, err = [], "could not list addresses: " + _short(exc, 80)
        return {"laptops": laptops, "addresses": addrs, "error": err}

    def toggle_camera(self):
        self.camera_wanted = not bool(self.camera_on)
        self.last_camera_try = -1e9
        self.last_poll = -1e9

    def apply_settings(self, cable: str, router: str):
        """Settings dialog OK: save; restart the clock logger only if this window started it."""
        self.settings["laptop_address_cable"] = cable.strip()
        self.settings["laptop_address_router"] = router.strip()
        if self.fake:
            return
        self.settings_warning = cl.save_settings(self.settings, self.settings_path)
        svc = self.logger_svc
        external = self.states["logger"]["state"] == "found"
        if not external:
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
        level, text = cl.decide_status(
            t["state"], self.camera_on, self.laptops,
            has_servers=bool(cl.laptop_servers(self.settings)), thalamus_error=t.get("error"),
            logger_state=lg["state"])
        if len(self.camera_nodes) > 1:
            text = text.replace("camera on,", "cameras on,", 1)
        self._ensure_previews()
        snaps = self.preview_snaps()
        level, text = cl.with_frame_warnings(level, text, self._frame_warnings(snaps, time.monotonic()))
        if self.note and level == cl.GREEN:
            level = cl.ORANGE
        cams = cl.camera_lines(self.camera_nodes, self.camera_states)
        if self.control_error:
            cams[-1] += " (%s)" % self.control_error
        lines = [t["text"] + (" (%s)" % t["error"] if t.get("error") else "")] + cams + [
                 lg["text"] + (" (%s)" % lg["error"] if lg.get("error") else "")]
        lines += [l["text"] for l in self.laptops] or (
            ["no laptop address set (Settings…)"] if not cl.laptop_servers(self.settings) else [])
        lines.append(cl.addresses_text(self.addresses))
        for extra in (self.note, self.settings_warning, self.clock_error):
            if extra:
                lines.append(extra)
        return {"level": level, "text": text, "detail": "\n".join(lines),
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
    q = _qt()

    class SettingsDialog(q.QDialog):
        def __init__(self, parent, s):
            super().__init__(parent)
            self.setWindowTitle("Settings")
            form = q.QFormLayout(self)
            self.cable = q.QLineEdit(s["laptop_address_cable"])
            self.router = q.QLineEdit(s["laptop_address_router"])
            form.addRow("Laptop address (cable)", self.cable)
            form.addRow("Laptop address (router, may be empty)", self.router)
            bb = q.QDialogButtonBox(q.QDialogButtonBox.StandardButton.Ok | q.QDialogButtonBox.StandardButton.Cancel)
            bb.accepted.connect(self.accept)
            bb.rejected.connect(self.reject)
            form.addRow(bb)

    class Window(q.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(TITLE)
            self.setMinimumWidth(520)
            self.shown = {}
            lay = q.QVBoxLayout(self)
            self.status = q.QLabel()
            self.status.setWordWrap(True)
            self.status.setTextFormat(q.Qt.TextFormat.RichText)
            f = self.status.font()
            f.setPointSize(15)
            self.status.setFont(f)
            self.detail = q.QLabel()
            self.detail.setWordWrap(True)
            self.detail.setStyleSheet("color: #555;")
            self.cam_btn = q.QPushButton()
            self.cam_btn.setMinimumHeight(36)
            self.cam_btn.clicked.connect(ctrl.toggle_camera)
            self.set_btn = q.QPushButton("Settings…")
            self.set_btn.clicked.connect(self.open_settings)
            self.preview_btn = q.QPushButton()
            self.preview_btn.setMinimumHeight(36)
            self.preview_btn.clicked.connect(self.toggle_preview)
            row = q.QHBoxLayout()
            row.addWidget(self.cam_btn, 1)
            row.addWidget(self.preview_btn)
            row.addWidget(self.set_btn)
            lay.addWidget(self.status)
            lay.addWidget(self.detail)
            pics = q.QHBoxLayout()
            self.pics, self.caps = {}, {}
            for n in ctrl.camera_nodes:      # one picture + caption per camera, side by side
                col = q.QVBoxLayout()
                pic = q.QLabel("preview off")
                pic.setAlignment(q.Qt.AlignmentFlag.AlignCenter)
                pic.setMinimumSize(200, 160)     # may shrink on a small screen; 480x384 is the normal size
                pic.setSizePolicy(q.QSizePolicy.Policy.Ignored, q.QSizePolicy.Policy.Ignored)
                pic.setStyleSheet("background: #bdbdbd; color: #555; font-size: 18px;")
                cap = q.QLabel("")
                cap.setStyleSheet("color: #555;")
                col.addWidget(pic, 1)
                col.addWidget(cap)
                pics.addLayout(col, 1)
                self.pics[n], self.caps[n] = pic, cap
            lay.addLayout(pics, 1)
            lay.addLayout(row)
            if ctrl.camera_nodes:
                scr = q.QApplication.primaryScreen()
                avail = scr.availableGeometry() if scr else None
                w = 480 * len(ctrl.camera_nodes) + 40
                h = 384 + 330
                if avail:
                    w, h = min(w, avail.width() - 40), min(h, avail.height() - 60)
                self.resize(w, h)
            self.timer = q.QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(TICK_MS)
            self.refresh()

        def refresh(self):
            try:
                ctrl.tick()
                v = ctrl.view()
            except Exception as exc:  # the window must never crash
                v = {"level": cl.RED, "text": "internal error: %s" % _short(exc), "detail": "",
                     "button": self.cam_btn.text() or "Camera: off"}
            self.status.setText('<span style="color:%s">●</span> %s' % (COLORS[v["level"]], v["text"]))
            self.detail.setText(v["detail"])
            self.cam_btn.setText(v["button"])
            self.show_previews(v)

        def toggle_preview(self):
            ctrl.set_preview(not ctrl.preview_on)
            self.shown = {}
            self.refresh()

        def show_previews(self, v):
            snaps = v.get("previews") or {}
            on = bool(v.get("preview_on"))
            self.preview_btn.setText("Preview: on" if on else "Preview: off")
            self.preview_btn.setEnabled(bool(v.get("preview_available", True)))
            for n, pic in self.pics.items():
                snap = snaps.get(n)
                cap = self.caps[n]
                if not on or snap is None or not snap["enabled"]:
                    cap.setText("")
                    self.shown.pop(n, None)
                    pic.setPixmap(q.QPixmap())
                    pic.setText("preview off" if not on else "waiting for the camera…")
                    continue
                cap.setText(cl.preview_caption(n, snap["fps"], snap["frame_age_s"], snap["error"]))
                if snap["picture"] is None:
                    pic.setText(cap.text())
                    continue
                key = (snap["picture_seq"], pic.size().width(), pic.size().height())
                if self.shown.get(n) == key:
                    continue
                self.shown[n] = key
                w, h, stride, data = snap["picture"]
                img = q.QImage(data, w, h, stride, q.QImage.Format.Format_Grayscale8).copy()
                pic.setPixmap(q.QPixmap.fromImage(img).scaled(
                    pic.size(), q.Qt.AspectRatioMode.KeepAspectRatio, q.Qt.TransformationMode.SmoothTransformation))

        def make_settings_dialog(self):
            return SettingsDialog(self, ctrl.settings)

        def open_settings(self):
            try:   # an exception in a Qt slot would end the whole program
                d = self.make_settings_dialog()
                if d.exec():
                    ctrl.apply_settings(d.cable.text(), d.router.text())
                    self.refresh()
            except Exception as exc:
                q.QMessageBox.warning(self, "Settings", "Settings could not be opened or saved:\n%s" % _short(exc))

        def closeEvent(self, event):
            self.timer.stop()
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

#!/usr/bin/env python3
"""Satellite cameras window (phase 1): one status line, one Start/Stop button.

Run on the receiving Windows laptop, inside the Thalamus conda env; nothing else needs starting by hand:

    python satellite\\satellite_window.py [--screenshot PATH --quit-after SECONDS]

On opening, a worker (a) starts the receiver Thalamus like launch_receiver.bat unless something already
answers on receiver_address (its config is generated from receiver_config_template with satellite_address
as the Address of every REMOTE node, written to configs/receiver.window.local.json; cwd and logs in
satellite/logs/), (b) switches the camera node sat_cam1 on, (c) starts satellite\\clock_server.py unless
something already answers on clock_server_port (e.g. Sleeve server.exe).  A child that dies shows red with
the last log lines and is restarted by a later poll (at most once per 30 s).  On close only the children
this window started are stopped.  Start/Stop call receiver_service.ReceiverService in a worker
thread; the status line is polled every 2 s (receiver) and 10 s (satellite clock log).

Settings dialog ("Settings..." button; disabled while recording or busy): choose the connection
("Cable" or "Router (Wi-Fi)", each with its own satellite address), the recordings folder and the
certificates folder (each with a Browse button; the certificates folder shows the default satellite/certs
when the setting is empty).  Missing certificate files (ca.pem, thalamus.internal.pem,
thalamus.internal-key.pem) show as an orange warning in the dialog and do not block OK; a relative
certificates path does.  Without the files the window does not start the receiver Thalamus: the receiver
row and the status line say which files are missing, and it starts by itself once they are there.  A changed
certificates folder is used at once (receiver command line and connection) and restarts a receiver started
by this window, like a new address.  The dialog checks the address (IPv4 or host name) and that the folder can be written
(it is created on OK when missing); OK stays disabled while something is invalid.  On OK all changed keys
are saved in one atomic write to the file below (other keys are kept) and applied at once, no restart:
the next recording uses the new folder; a new satellite address is used by the clock-log fetch
immediately, the receiver config is regenerated, and a receiver Thalamus started by this window is stopped
and started again with it (in a worker; the window reconnects).  A receiver that was already running
(not started here) keeps the old address; the window says so in orange.  The same holds for the camera
serials: "Camera serials (in order)" takes 1 to 4 serials (6 to 12 letters or digits each, no duplicates, separated
by commas); camera i is satellite node <satellite_node_prefix><i> (webcam1, webcam2, ...; thorcam<i> for the Thorlabs cameras).  A changed list saves "cameras" and "serial" (= the
first) in the same atomic write and regenerates the receiver config and restarts the receiver exactly like
a new address (orange warning when the receiver was not started here).  Everything else below is
edited in the file only.  --screenshot-settings PATH opens the dialog, saves a picture of it and quits.

Settings: satellite/configs/window.local.json (git-ignored; created with these defaults on first run).
  network            "cable" or "router": which satellite address is used (shown in the status line) "cable"
  satellite_address_cable   satellite IP on the cable link                                  "192.168.50.10"
  satellite_address_router  satellite IP or host name on the router (Wi-Fi), e.g. 192.168.0.130  ""
  satellite_address  DERIVED, do not edit: the chosen network's address; where clock_logger serves its
                     clock log.  A file that has only satellite_address is migrated on load: starting
                     with 192.168.50. -> network cable and that cable address, else network router
                     and that router address.
  clock_log_port     port of that clock log server                                      50061
  clock_label        clock-log label to use; "" = the only one, and if several are listed
                     "router" when present else the first (the label is shown in the status line)
  output_dir         folder that receives the finished recordings                        "C:/thalamus_recordings/satellite"
  serial             satellite camera serial, used in file names (sat<serial>); with "cameras" it is
                     kept equal to the first camera's serial                                "ACA0382F"
  satellite_node_prefix  names of the satellite camera nodes: <prefix>1, <prefix>2, ...; "thorcam" for the
                     Thorlabs cameras                                                    "webcam"
  cameras            list of {"serial": "...", "satellite_node": "webcamN"}, one entry per camera, ONE
                     recording with all of them (camera i = receiver nodes sat_cam<i> / sat_cam<i>_preview).
                     Missing = one camera built from "serial" on <prefix>1.  The picture and frames/s still
                     show camera 1.
  expected_fps       frame rate the stream check compares against                        30
  receiver_address   gRPC address of the receiver Thalamus on this laptop                "localhost:50070"
  certs_dir          folder with ca.pem, thalamus.internal.pem, thalamus.internal-key.pem;
                     "" = satellite/certs (in Settings: "Certificates folder")
  start_receiver     start the receiver Thalamus here when nothing answers on receiver_address   true
  show_thalamus_window  show the receiver Thalamus's own window (troubleshooting); false = it runs
                     off screen (Qt offscreen platform), messages only in satellite/logs/receiver.log  false
  start_clock_server start satellite/clock_server.py when nothing answers on clock_server_port  true
  receiver_config_template  receiver Thalamus config to copy (relative to satellite/)            "configs/receiver.json"
  preview_enabled    picture on/off (the "Preview" button changes it; off = image stream not subscribed)   true
  preview_max_fps    keyframes decoded per second for the picture (0 = no preview); the picture comes
                     from the H264 node sat_cam1 over the receiver connection, 640 px wide, grey   1
  clock_server_port  laptop port of the clock service (Sleeve server.exe uses 50050)            50050

Window layout: one big overall line (coloured dot + the main problem, or "All good — ready to record";
while recording a red "● REC hh:mm:ss", the Record button is red "■ Stop recording" and the window title starts
with "● REC "), then one row per item (Sync, Network, Receiver, Clock server, one per camera, Recording;
rows from window_logic.status_rows), the buttons (all 40 px high), the pictures (hidden when Preview is off),
and at the bottom a collapsible "Details" section (setting details_open, default false) with one
"label: message" line per error.  Layout widgets: status_widgets.py; texts and colours: status_panel_logic.py.

Colours: green = synced, receiver connected, (recording and file growing); orange = busy, or clock log's
newest sample older than 10 s, or the recording file has not grown for 3 s; red = not synced, clock log
unreachable, or receiver not reachable.

Threads: the GUI thread only reads in-memory state, stats one file and drains a queue (never blocks more
than a few ms).  Connecting to Thalamus, Start, Stop and the clock-log fetch each run in a plain
threading.Thread and put their result in a queue that a 0.5 s QTimer drains (no Qt signals needed).
"""
from __future__ import annotations

import argparse
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _p in (str(_HERE.parent), str(_HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import window_logic as wl  # noqa: E402
import window_processes as wp  # noqa: E402
import preview as pv  # noqa: E402
import preview_logic as pl  # noqa: E402
import status_panel_logic as sp  # noqa: E402

TICK_MS = 500
RECEIVER_POLL_S = 2.0
CLOCK_POLL_S = 10.0
COLORS = {wl.GREEN: "#2e9e44", wl.ORANGE: "#e08a00", wl.RED: "#d32f2f"}


class Controller:
    """All state and background work; the Qt window only displays `view()` and calls the actions."""

    def __init__(self, settings: dict, make_control=None, make_service=None):
        import receiver_service as rs
        self.rs = rs
        self.settings = settings
        self.control = (make_control or rs.ThalamusControl)(settings["receiver_address"], wl.certs_dir(settings))
        self.make_service = make_service or self._default_service
        self.service = self.make_service()
        self.clock = wl.ClockMonitor(wl.clock_log_url(settings), settings["clock_label"], network=settings.get("network", ""))
        self.q: queue.Queue = queue.Queue()
        self.busy = None             # None | "starting" | "stopping"
        self.supervising = False
        self.fetching = False
        self.step = None             # what the setup worker is doing right now
        self.camera_on = None
        self.last_camera_try = -1e9
        self.service_states: dict = {}
        self.make_services()
        self.settings_path = wl.SETTINGS_PATH
        self.previews: list = []     # one PreviewWorker per camera node (sat_cam1, sat_cam2, ...)
        self._make_previews(start=False)
        self.last_receiver_poll = -1e9
        self.last_clock_poll = -1e9
        self.receiver_error = None
        self.connected = False
        self.recording = False
        self.rec_t0 = None           # monotonic time recording began (ours, or first seen)
        self.out_file = None         # storage "Output File" stem while recording
        self.rec_file = None         # cached Path of the growing file
        self.growth = wl.GrowthTracker()
        self.clock_result = None
        self.result_line = None      # (level, text) of the last start/stop
        self.close_after_stop = False
        self.settings_warning = None
        self.notice = None           # (level, text) shown under the status line (e.g. restart hint)
        self.restarting = False      # the receiver is being restarted for a new satellite address
        self.clock_gen = 0           # bumped when the clock-log address changes (old results are dropped)

    def camera_nodes(self) -> list:
        """Receiver nodes of the cameras, in order: sat_cam1, sat_cam2, ..."""
        return [self.rs.camera_node_name(i) for i in range(1, len(wl.camera_list(self.settings)) + 1)]

    @property
    def preview(self):
        """The first camera's worker (None when previews are disabled by preview_max_fps = 0)."""
        return self.previews[0] if self.previews else None

    def _make_previews(self, start: bool) -> None:
        """(Re)create the workers for the current cameras; the old ones are stopped first."""
        for w in self.previews:
            w.stop()
        fps = float(self.settings.get("preview_max_fps", 1) or 0)
        on = bool(self.settings.get("preview_enabled", True))
        self.previews = ([pv.PreviewWorker(self.control, n, fps, enabled=on) for n in self.camera_nodes()]
                         if fps > 0 else [])
        if start:
            for w in self.previews:
                w.start()

    def can_change_settings(self) -> bool:
        return self.busy is None and not self.recording and not self.restarting

    def receiver_started_here(self) -> bool:
        p = self.recv_svc.proc
        return p is not None and p.alive

    def apply_settings(self, updates: dict) -> None:
        """Apply saved settings live (GUI thread, cheap; the receiver restart runs in a worker)."""
        if not updates:
            return
        old_address = self.settings["satellite_address"]
        old_cameras = wl.camera_list(self.settings)
        old_certs = wl.certs_dir(self.settings)
        self.settings.update(updates)           # make_services' closures hold this same dict
        new_address = self.settings["satellite_address"]
        self.notice = None
        if "network" in updates:
            self.settings["satellite_address"] = new_address = self.settings[
                "satellite_address_" + self.settings["network"]]
        running = self.connected or self.service_states.get("receiver", {}).get("state") in ("found", "started")
        plan = wl.restart_plan(old_address, new_address, self.receiver_started_here(), running,
                               cameras_changed=wl.camera_list(self.settings) != old_cameras,
                               certs_changed=wl.certs_dir(self.settings) != old_certs)
        if wl.certs_dir(self.settings) != old_certs:
            # the command line was built once: give the receiver process and the gRPC client the new folder
            self.control.certs_dir = wl.certs_dir(self.settings)
            if self.recv_svc.proc is not None:
                self.recv_svc.proc.argv = self._receiver_argv()
        if not plan["regenerate_config"]:
            return
        if wl.camera_list(self.settings) != old_cameras:
            self._make_previews(start=True)     # new camera count/nodes: workers are cheap, threads daemon
            # The recording service holds its own camera list: rebuild it, or Stop processes only the old cameras
            # (2026-11-30: two cameras recorded, but only camera 1 got its mp4 / stream check / sync CSV).
            self.service = self.make_service()
        if plan["address_changed"]:
            url = wl.clock_log_url(self.settings)
            self.clock = wl.ClockMonitor(url, self.settings["clock_label"], network=self.settings.get("network", ""))
            self.clock_gen += 1
            self.clock_result = None
            self.last_clock_poll = -1e9
            if hasattr(self.service, "clock_log_url"):
                self.service.clock_log_url = url
        if plan["restart_receiver"]:
            self.restarting = True
            self.step = "restarting receiver for the new satellite address or cameras…"
            self._spawn("restart", self._restart_receiver)
        elif plan["warn_not_started_here"]:
            self.notice = (wl.ORANGE, wl.RESTART_WARNING)

    def _restart_receiver(self):
        """Worker: stop our receiver Thalamus, drop the connection, start it again with the new config."""
        deadline = time.monotonic() + 40.0
        while self.supervising and time.monotonic() < deadline:   # let a running supervise finish
            time.sleep(0.2)
        proc = self.recv_svc.proc
        if proc is not None:
            proc.stop()
        try:
            self.control.close()
        except Exception:
            pass
        if proc is not None:
            proc.proc, proc.t_start = None, None      # a deliberate stop is not a crash
        self.recv_svc.last_error = None
        self.camera_on = None
        self.last_camera_try = -1e9
        return self._supervise()   # starts it (config rewritten by before_start); later polls connect

    def set_preview(self, on: bool):
        """Preview button: off unsubscribes the image stream completely; the choice is remembered."""
        if not self.preview:
            return
        for w in self.previews:
            w.set_enabled(on)
        self.settings["preview_enabled"] = bool(on)
        warn = wl.update_setting("preview_enabled", bool(on), self.settings_path)
        if warn:
            self.settings_warning = warn

    def set_details_open(self, on: bool):
        """Details section opened/closed: remembered in the settings file (key details_open)."""
        self.settings["details_open"] = bool(on)
        warn = wl.update_setting("details_open", bool(on), self.settings_path)
        if warn:
            self.settings_warning = warn

    def set_indicators_open(self, on: bool):
        """Indicator box opened/closed: remembered in the settings file (key indicators_open)."""
        self.settings["indicators_open"] = bool(on)
        warn = wl.update_setting("indicators_open", bool(on), self.settings_path)
        if warn:
            self.settings_warning = warn

    def start(self):
        for w in self.previews:
            w.start()

    def _receiver_argv(self) -> list:
        port = wp.split_address(self.settings["receiver_address"])[1]
        return wp.receiver_command(sys.executable, _HERE / "configs" / "receiver.window.local.json",
                                   wl.certs_dir(self.settings), port)

    def make_services(self):
        s = self.settings
        py = sys.executable
        logs = _HERE / "logs"
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        host, port = wp.split_address(s["receiver_address"])
        template, config_out = wp.resolve(s["receiver_config_template"]), _HERE / "configs" / "receiver.window.local.json"

        def write_config():
            import json
            wp.write_json(config_out, wp.generate_receiver_config(
                json.loads(template.read_text(encoding="utf-8")), s["satellite_address"],
                cameras=wl.camera_list(s)))

        local = host in wp.LOCAL_HOSTS
        recv_proc = wp.ManagedProcess(
            "receiver", self._receiver_argv(), logs, logs / "receiver.log",
            before_start=write_config, env=wp.receiver_env(bool(s["show_thalamus_window"])),
            creationflags=0 if s["show_thalamus_window"] else no_window) if (s["start_receiver"] and local) else None
        self.recv_svc = wp.Service("receiver", lambda: wp.port_open(host, port), recv_proc,
                                   enabled=recv_proc is not None)
        cport = int(s["clock_server_port"])
        clock_proc = wp.ManagedProcess(
            "clock server", wp.clock_server_command(py, _HERE / "clock_server.py", cport), logs,
            logs / "clock_server.log", creationflags=no_window) if s["start_clock_server"] else None
        self.clock_svc = wp.Service("clock server", lambda: wp.port_open("127.0.0.1", cport), clock_proc,
                                    enabled=clock_proc is not None)

    def _default_service(self):
        s = self.settings
        return self.rs.ReceiverService(
            self.control, expected_fps=float(s["expected_fps"]),
            cameras=[{"serial": c["serial"], "node": self.rs.camera_node_name(i)}
                     for i, c in enumerate(wl.camera_list(s), 1)],
            clock_log_url=wl.clock_log_url(s), clock_label=s["clock_label"] or None,
            log=lambda m: None)

    # -- background jobs
    def _spawn(self, name, fn):
        def run():
            try:
                self.q.put((name, fn()))
            except Exception as exc:  # never lose a result, never kill the thread silently
                self.q.put((name, {"ok": False, "error": wl._short(exc)}))
        threading.Thread(target=run, daemon=True, name="satwin-" + name).start()

    def start_recording(self):
        if self.busy:
            return
        self.busy = "starting"
        out = self.settings["output_dir"]
        self._spawn("start", lambda: self.service.start(out))

    def stop_recording(self):
        if self.busy == "stopping":
            return
        self.busy = "stopping"
        out = self.settings["output_dir"]
        if hasattr(self.service, "clock_label"):
            # Sync at Stop with the same clock-log label the status line uses (it may pick one of several).
            self.service.clock_label = wl.stop_clock_label(self.settings.get("clock_label", ""), self.clock_result)
        self._spawn("stop", lambda: self.service.stop(out))

    def toggle(self):
        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    # -- periodic work (called from the GUI tick; all cheap)
    def tick(self, now=None):
        now = time.monotonic() if now is None else now
        self._drain(now)
        if now - self.last_receiver_poll >= RECEIVER_POLL_S:
            self.last_receiver_poll = now
            self._poll_receiver(now)
            if not self.supervising and self.busy is None and not self.restarting:
                self.supervising = True
                self._spawn("supervise", self._supervise)
        if now - self.last_clock_poll >= CLOCK_POLL_S and not self.fetching:
            self.last_clock_poll = now
            self.fetching = True
            mon, gen = self.clock, self.clock_gen
            self._spawn("clock", lambda: (gen, mon.poll()))

    def _drain(self, now):
        while True:
            try:
                name, res = self.q.get_nowait()
            except queue.Empty:
                return
            if name == "clock":
                self.fetching = False
                gen, res = res
                if gen == self.clock_gen:
                    self.clock_result = res
            elif name == "restart":
                self.restarting = False
                self.supervising = False
                self.step = None
                if res.get("error"):
                    self.receiver_error = res["error"]
            elif name == "supervise":
                self.supervising = False
                self.step = None
                if res.get("error"):
                    self.receiver_error = res["error"]
            elif name == "start":
                self.busy = None
                self.result_line = wl.start_result_line(res)
                if res.get("ok"):
                    self.rec_t0 = now
                    self.growth.reset()
                    self.rec_file = None
            elif name == "stop":
                self.busy = None
                self.result_line = wl.stop_result_line(res)
                if not res.get("ok"):
                    self.close_after_stop = False  # stop failed: keep the window open
                self.rec_t0 = None
                self.rec_file = None
                self.growth.reset()
                self.recording = False

    def _poll_receiver(self, now):
        c = self.control
        try:
            self.connected = bool(c.connected)
            storage = c.get_node(self.rs.STORAGE_NODE) if self.connected else None
        except Exception as exc:  # Thalamus went away: drop the connection, reconnect below
            self.receiver_error = wl._short(exc)
            self.connected = False
            storage = None
            try:
                c.close()
            except Exception:
                pass
        if self.connected and storage is None:
            self.receiver_error = "Thalamus has no node %r" % self.rs.STORAGE_NODE
        elif self.connected:
            self.receiver_error = None
        running = bool(storage and storage.get("Running"))
        if self.busy is None:
            self.recording = running
        if running:
            if self.rec_t0 is None:
                self.rec_t0 = now
            self.out_file = storage.get("Output File")
            self.growth.update(self._file_size(), now)
        else:
            self.rec_t0 = None if self.busy is None else self.rec_t0
            if self.busy is None:
                self.growth.reset()
                self.rec_file = None
        try:
            cams = [c.get_node(n) for n in self.camera_nodes()] if self.connected else [None]
            self.camera_on = None if any(cam is None for cam in cams) else all(bool(cam.get("Running")) for cam in cams)
        except Exception:
            self.camera_on = None

    def _supervise(self):
        """Worker: keep the clock server and receiver Thalamus up, connect, switch the camera on."""
        now = time.monotonic()
        step = None
        # Certificates missing: do not start the receiver (it would fail with an unclear error) and do not
        # try to connect; the message shows in the receiver row and the overall line, and a later poll
        # carries on by itself once the files are there.  Only when this window would start or connect.
        problem = None
        if not self.control.connected and (self.recv_svc.enabled or self.recv_svc.probe()):
            problem = wl.certs_problem(wl.certs_dir(self.settings))
        states = {"clock": self.clock_svc.ensure(now),
                  "receiver": ({"state": "error", "text": "receiver: " + problem, "error": problem}
                               if problem else self.recv_svc.ensure(now))}
        self.service_states = states
        if problem:
            self.step = None
            return {"error": problem}
        if any(st["state"] == "starting" for st in states.values()):
            step = " · ".join(st["text"] for st in states.values() if st["state"] == "starting")
        self.step = step
        err = None
        if states["receiver"]["state"] in ("found", "started"):
            try:
                if not self.control.connected:
                    self.step = "connecting to receiver…"
                    self.control.connect()   # bounded by its own 15 s timeout; raises ServiceError
                off = []
                for name in self.camera_nodes():
                    cam = self.control.get_node(name)
                    if cam is None:
                        err = "Thalamus has no node %r" % name
                        break
                    if not cam.get("Running"):
                        off.append(name)
                if err is None and off and now - self.last_camera_try >= 30.0:
                    self.last_camera_try = now
                    self.step = "switching camera on…"
                    for name in off:
                        self.control.set_node_property(name, "Running", True)
            except Exception as exc:
                err = wl._short(exc, 200)
        return {"error": err}

    def _file_size(self):
        try:
            if self.rec_file is None and self.out_file:
                p = Path(self.out_file)
                recs = self.rs.find_recordings(p.parent, p.name)
                self.rec_file = recs[-1] if recs else None
            return self.rec_file.stat().st_size if self.rec_file else None
        except OSError:
            self.rec_file = None
            return None

    # -- what to show
    def view(self, now=None):
        now = time.monotonic() if now is None else now
        recording = self.recording or self.busy == "stopping"
        states = dict(self.service_states)
        previews = list(self.previews)
        snaps = [w.snapshot() for w in previews]
        cams = wl.camera_list(self.settings)
        elapsed = (now - self.rec_t0) if self.rec_t0 is not None else 0
        previews_on = bool(snaps) and all(sn["enabled"] for sn in snaps)
        panel = {
            "busy": self.busy, "receiver_connected": self.connected, "recording": recording, "elapsed_s": elapsed,
            "rate_bps": self.growth.rate_bps, "stalled_s": self.growth.stalled_s(now),
            "clock": self.clock_result, "network": self.settings.get("network"),
            "satellite_address": self.settings.get("satellite_address"), "step": self.step,
            "camera_on": self.camera_on, "service_states": states, "notice": self.notice,
            "settings_warning": self.settings_warning, "result": self.result_line,
            "receiver_error": self.receiver_error,
            "cameras": [{"index": i, "serial": cams[i - 1]["serial"] if i <= len(cams) else "?",
                         "fps": sn["fps"], "age_s": sn["frame_age_s"], "error": sn["error"],
                         "measured": previews_on} for i, sn in enumerate(snaps, 1)]}
        if not snaps:      # previews disabled (preview_max_fps = 0): still one row per camera
            panel["cameras"] = [{"index": i, "serial": c["serial"], "measured": False}
                                for i, c in enumerate(cams, 1)]
        rows = wl.status_rows(panel)
        level, text = wl.overall_status(rows, recording, self.busy)
        details = sp.detail_lines(wl.detail_items(panel), rows)
        return {"level": level, "text": text, "rows": rows, "details": details,
                "recording": recording, "elapsed_s": elapsed,
                "badge": sp.rec_badge(elapsed) if recording else None,
                "title": sp.window_title("Satellite cameras", recording),
                "button": "■ Stop recording" if recording else "Start recording",
                "button_enabled": self.busy is None,
                "previews": [{"index": i, "serial": cams[i - 1]["serial"] if i <= len(cams) else "?", "snap": sn}
                             for i, sn in enumerate(snaps, 1)],
                "preview_on": previews_on,
                "settings_enabled": self.can_change_settings(), "notice": self.notice}

    def shutdown(self):
        """Stop only the children this window started (receiver Thalamus, clock server)."""
        for w in self.previews:
            w.stop()
        try:
            self.control.close()
        except Exception:
            pass
        for svc in (self.recv_svc, self.clock_svc):
            try:
                svc.shutdown()
            except Exception:
                pass


def _qt_widgets(*names):
    """Widget classes from thalamus.qt (the window's Qt), falling back to PyQt6.QtWidgets."""
    import thalamus.qt as tq
    out = []
    for n in names:
        cls = getattr(tq, n, None)
        if cls is None:
            from PyQt6 import QtWidgets
            cls = getattr(QtWidgets, n)
        out.append(cls)
    return out


def build_settings_dialog(settings: dict, parent=None):
    """The Settings dialog (Qt only; all checks are in window_logic). dialog.values() -> dict with
    network, address_cable, address_router, output_dir, serials (list), certs_dir (text)."""
    (QDialog, QVBoxLayout, QHBoxLayout, QRadioButton, QLineEdit, QPushButton, QLabel, QGroupBox,
     QDialogButtonBox, QFileDialog) = _qt_widgets(
        "QDialog", "QVBoxLayout", "QHBoxLayout", "QRadioButton", "QLineEdit", "QPushButton", "QLabel",
        "QGroupBox", "QDialogButtonBox", "QFileDialog")

    class SettingsDialog(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.setWindowTitle("Settings")
            self.setMinimumWidth(520)
            lay = QVBoxLayout(self)
            box = QGroupBox("Connection to the satellite")
            bl = QVBoxLayout(box)
            self.radio, self.addr = {}, {}
            for net, placeholder in (("cable", "e.g. 192.168.50.10"), ("router", "e.g. 192.168.0.130")):
                row = QHBoxLayout()
                r = QRadioButton(wl.NETWORK_NAMES[net])
                r.setMinimumWidth(130)
                e = QLineEdit(settings.get("satellite_address_" + net, ""))
                e.setPlaceholderText(placeholder)
                r.toggled.connect(self.check)
                e.textChanged.connect(self.check)
                row.addWidget(r)
                row.addWidget(QLabel("satellite address"))
                row.addWidget(e, 1)
                bl.addLayout(row)
                self.radio[net], self.addr[net] = r, e
            self.radio[settings.get("network") if settings.get("network") in wl.NETWORKS else "cable"].setChecked(True)
            lay.addWidget(box)
            box2 = QGroupBox("Recordings folder")
            fl = QHBoxLayout(box2)
            self.folder = QLineEdit(str(settings.get("output_dir", "")))
            self.folder.textChanged.connect(self.check)
            browse = QPushButton("Browse…")
            browse.clicked.connect(self.browse)
            fl.addWidget(self.folder, 1)
            fl.addWidget(browse)
            lay.addWidget(box2)
            boxc = QGroupBox("Certificates folder")
            cfl = QVBoxLayout(boxc)
            crow = QHBoxLayout()
            self.certs = QLineEdit(str(wl.certs_dir(settings)))     # shows the effective folder
            self.certs.textChanged.connect(self.check)
            cbrowse = QPushButton("Browse…")
            cbrowse.clicked.connect(self.browse_certs)
            crow.addWidget(self.certs, 1)
            crow.addWidget(cbrowse)
            cfl.addLayout(crow)
            self.certs_warning = QLabel("")        # missing files: orange, does not block OK
            self.certs_warning.setWordWrap(True)
            self.certs_warning.setStyleSheet("color: #e08a00;")
            cfl.addWidget(self.certs_warning)
            lay.addWidget(boxc)
            box3 = QGroupBox("Cameras")
            cl = QVBoxLayout(box3)
            row3 = QHBoxLayout()
            row3.addWidget(QLabel("Camera serials (in order)"))
            self.serials = QLineEdit(", ".join(c["serial"] for c in wl.camera_list(settings)))
            self.serials.setPlaceholderText("e.g. ACA0382F, 5D87D76F")
            self.serials.textChanged.connect(self.check)
            row3.addWidget(self.serials, 1)
            cl.addLayout(row3)
            pre = wl.node_prefix(settings)
            hint = QLabel("camera 1 = satellite node %s1, camera 2 = %s2, ..." % (pre, pre))
            hint.setStyleSheet("color: #777;")
            cl.addWidget(hint)
            lay.addWidget(box3)
            self.error = QLabel("")
            self.error.setWordWrap(True)
            self.error.setStyleSheet("color: #d32f2f;")
            lay.addWidget(self.error)
            self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            self.buttons.accepted.connect(self.try_accept)
            self.buttons.rejected.connect(self.reject)
            lay.addWidget(self.buttons)
            self.check()

        def network(self):
            return "router" if self.radio["router"].isChecked() else "cable"

        def values(self) -> dict:
            return {"network": self.network(), "address_cable": self.addr["cable"].text().strip(),
                    "address_router": self.addr["router"].text().strip(), "output_dir": self.folder.text().strip(),
                    "serials": wl.parse_serials(self.serials.text()),
                    "certs_dir": self.certs.text().strip()}

        def problems(self, create=False) -> list:
            out = []
            for net in wl.NETWORKS:
                text = self.addr[net].text()
                if net == self.network() or text.strip():
                    err = wl.validate_address(text)
                    if err:
                        out.append("%s address: %s" % (wl.NETWORK_NAMES[net], err))
            err = wl.validate_output_dir(self.folder.text(), create=create)
            if err:
                out.append("Recordings folder: %s" % err)
            err = wl.validate_certs_dir(self.certs.text())
            if err:
                out.append("Certificates folder: %s" % err)
            err = wl.validate_serials(self.serials.text())
            if err:
                out.append("Camera serials: %s" % err)
            return out

        def certs_warning_text(self) -> str:
            """Missing certificate files in the typed folder (empty = the default folder); "" when fine or relative."""
            text = self.certs.text().strip()
            if wl.validate_certs_dir(text):
                return ""
            return wl.certs_problem(text or wl.DEFAULT_CERTS) or ""

        def check(self, *_):
            if not hasattr(self, "buttons"):   # signals fire while __init__ is still building the widgets
                return
            errs = self.problems()
            self.certs_warning.setText(self.certs_warning_text())
            self.error.setText("\n".join(errs))
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not errs)

        def browse(self):
            d = QFileDialog.getExistingDirectory(self, "Recordings folder", self.folder.text())
            if d:
                self.folder.setText(d)

        def browse_certs(self):
            d = QFileDialog.getExistingDirectory(self, "Certificates folder", self.certs.text())
            if d:
                self.certs.setText(d)

        def try_accept(self):
            errs = self.problems(create=True)   # creates the folder when missing
            if errs:
                self.error.setText("\n".join(errs))
                return
            self.accept()

    return SettingsDialog()


class _LazyQt:
    """Qt names from thalamus.qt (the window's Qt), falling back to PyQt6 QtWidgets/QtCore/QtGui."""

    def __getattr__(self, name):
        import thalamus.qt as tq
        obj = getattr(tq, name, None)
        if obj is None:
            from PyQt6 import QtWidgets, QtCore, QtGui
            for mod in (QtWidgets, QtCore, QtGui):
                obj = getattr(mod, name, None)
                if obj is not None:
                    break
            else:
                raise AttributeError(name)
        setattr(self, name, obj)
        return obj


def build_window(ctrl: Controller, settings_path: Path):
    import status_widgets as sw
    q = _LazyQt()
    W = sw.build(q)
    Qt = q.Qt
    BTN_H = sw.BUTTON_HEIGHT

    class Window(q.QWidget):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("Satellite cameras")
            lay = q.QVBoxLayout(self)
            self.panel = W.StatusPanel(bool(ctrl.settings.get("indicators_open", True)), self.indicators_toggled)
            self.boxes: list = []                 # [{"col", "pic": AspectLabel, "cap": QLabel, "seq": key}] per camera
            self.pics = q.QHBoxLayout()           # pictures side by side
            self.pics.setAlignment(Qt.AlignmentFlag.AlignLeft)
            self.pics.setContentsMargins(0, 0, 0, 0)
            self.pics_holder = q.QWidget()
            self.pics_holder.setLayout(self.pics)
            self.button = q.QPushButton()
            self.button.clicked.connect(ctrl.toggle)
            self.preview_btn = q.QPushButton()
            self.preview_btn.setEnabled(bool(ctrl.previews))
            self.preview_btn.clicked.connect(self.toggle_preview)
            self.settings_btn = q.QPushButton("Settings…")
            self.settings_btn.clicked.connect(self.open_settings)
            for b in (self.button, self.preview_btn, self.settings_btn):
                b.setFixedHeight(BTN_H)
            self.preview_btn.setMinimumWidth(sw.SECONDARY_BUTTON_WIDTH)
            self.settings_btn.setMinimumWidth(sw.SECONDARY_BUTTON_WIDTH)
            self.button.setMinimumWidth(220)
            row = q.QHBoxLayout()
            row.addWidget(self.button, 2)
            row.addWidget(self.preview_btn, 1)
            row.addWidget(self.settings_btn, 1)
            self.details = W.DetailsSection(bool(ctrl.settings.get("details_open", False)), self.details_toggled)
            lay.addWidget(self.panel)
            lay.addLayout(row)
            lay.addWidget(self.pics_holder)
            lay.addStretch(1)
            lay.addWidget(self.details)
            self._pics_visible = None
            self._rec_style = None
            self.timer = q.QTimer(self)
            self.timer.timeout.connect(self.refresh)
            self.timer.start(TICK_MS)
            self.refresh()

        def refresh(self):
            try:
                ctrl.tick()
                v = ctrl.view()
            except Exception as exc:  # the window must never crash
                v = {"level": wl.RED, "text": "internal error: %s" % wl._short(exc), "rows": [], "details": [],
                     "badge": None, "recording": False, "title": "Satellite cameras",
                     "button": self.button.text() or "Start recording", "button_enabled": True,
                     "previews": [], "preview_on": False, "settings_enabled": False}
            self.panel.set_overall(v["level"], v["text"], v.get("badge"))
            self.panel.set_rows(v.get("rows") or [])
            self.details.set_lines(v.get("details") or [])
            title = v.get("title") or "Satellite cameras"
            if title != self.windowTitle():
                self.setWindowTitle(title)
            self.button.setText(v["button"])
            self.button.setEnabled(v["button_enabled"])
            rec = bool(v.get("recording"))
            if rec != self._rec_style:
                self._rec_style = rec
                self.button.setStyleSheet(
                    "QPushButton { background-color: #d32f2f; color: white; font-weight: bold; "
                    "border: 1px solid #9a1f1f; border-radius: 4px; }"
                    "QPushButton:hover { background-color: #e04545; }"
                    "QPushButton:disabled { background-color: #e57373; border-color: #c25a5a; }" if rec else "")
            self.settings_btn.setEnabled(v.get("settings_enabled", False))
            self.show_previews(v.get("previews") or [])
            self.maybe_close()

        def indicators_toggled(self, on):
            ctrl.set_indicators_open(on)
            q.QTimer.singleShot(0, self.adjustSize)

        def details_toggled(self, on):
            ctrl.set_details_open(on)
            q.QTimer.singleShot(0, self.adjustSize)

        def open_settings(self):
            if not ctrl.can_change_settings():
                return
            dlg = build_settings_dialog(ctrl.settings, self)
            if dlg.exec():
                save_and_apply(ctrl, dlg.values())

        def toggle_preview(self):
            if ctrl.previews:
                ctrl.set_preview(not ctrl.previews[0].enabled)
                for b in self.boxes:
                    b["seq"] = None
                self.refresh()

        def _fit_boxes(self, n):
            """One (picture, caption) box per camera: 1 camera 640 px wide, several 480 px side by side; the
            height of each box follows the picture's aspect ratio (no filler)."""
            while len(self.boxes) > n:
                b = self.boxes.pop()
                self.pics.removeWidget(b["col"])
                b["col"].deleteLater()
            while len(self.boxes) < n:
                col = q.QWidget()
                cl = q.QVBoxLayout(col)
                cl.setContentsMargins(0, 0, 0, 0)
                pic = W.AspectLabel()
                pic.setText("waiting for the first picture…")
                cap = q.QLabel("")
                cap.setStyleSheet("color: #777;")
                cap.setWordWrap(True)
                cl.addWidget(pic)
                cl.addWidget(cap)
                cl.addStretch(1)
                self.pics.addWidget(col)
                self.boxes.append({"col": col, "pic": pic, "cap": cap, "seq": None})
            width = 640 if n <= 1 else 480
            for b in self.boxes:
                if b["pic"]._fixed_w != width:
                    b["pic"].fix_width(width)
                    b["seq"] = None
                b["cap"].setFixedWidth(width)

        def show_previews(self, items):
            on = bool(items) and all(it["snap"]["enabled"] for it in items)
            self.preview_btn.setText("Preview: on" if on else "Preview: off")
            if on != self._pics_visible:       # preview off collapses the picture area and shrinks the window
                self._pics_visible = on
                self.pics_holder.setVisible(on)
                q.QTimer.singleShot(0, self.adjustSize)
            if not on:
                for b in self.boxes:
                    b["seq"] = None
                return
            self._fit_boxes(len(items))
            for b, it in zip(self.boxes, items):
                self.show_preview(b, it["index"], it["serial"], it["snap"])

        def show_preview(self, box, index, serial, snap):
            pic, cap = box["pic"], box["cap"]
            age = snap["picture_age_s"]
            cap.setText(pl.camera_caption(index, serial, snap["fps"], None))   # the reason is in the status row
            if snap["picture"] is None:
                pic.set_picture(None)
                pic.setText(snap["error"] or pl.picture_caption(age, snap["error"]))
                box["seq"] = None
                return
            stale = pl.picture_state(age) == "stale"
            key = (snap["picture_seq"], stale)
            if key == box["seq"]:
                return
            box["seq"] = key
            w, h, stride, data = snap["picture"]
            img = q.QImage(data, w, h, stride, q.QImage.Format.Format_Grayscale8).copy()
            pm = q.QPixmap.fromImage(img)
            if stale:  # grey it out
                faded = q.QPixmap(pm.size())
                faded.fill(q.QColor("#bdbdbd"))
                p = q.QPainter(faded)
                p.setOpacity(0.3)
                p.drawPixmap(0, 0, pm)
                p.end()
                pm = faded
            pic.set_ratio(h / w)
            pic.set_picture(pm)

        def maybe_close(self):
            if ctrl.close_after_stop and ctrl.busy is None and not ctrl.recording:
                ctrl.close_after_stop = False
                self.close()

        def closeEvent(self, event):
            if ctrl.busy == "stopping":
                ctrl.close_after_stop = True
                event.ignore()
                return
            if ctrl.recording or ctrl.busy == "starting":
                btn = q.QMessageBox.question(
                    self, "Satellite cameras", "Stop recording?",
                    q.QMessageBox.StandardButton.Yes | q.QMessageBox.StandardButton.No,
                    q.QMessageBox.StandardButton.No)
                if btn != q.QMessageBox.StandardButton.Yes:
                    event.ignore()
                    return
                ctrl.close_after_stop = True
                if ctrl.busy is None:
                    ctrl.stop_recording()
                event.ignore()
                return
            self.timer.stop()
            event.accept()

    return Window()


def save_and_apply(ctrl: Controller, values: dict) -> dict:
    """Save the changed keys in one atomic write, then apply them live. Returns the changed keys."""
    updates = wl.settings_updates(ctrl.settings, values["network"], values["address_cable"],
                                  values["address_router"], values["output_dir"], values.get("serials"),
                                  values.get("certs_dir"))
    if updates:
        warn = wl.update_settings(updates, ctrl.settings_path)
        if warn:
            ctrl.settings_warning = warn
        ctrl.apply_settings(updates)
    return updates


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Satellite cameras window")
    ap.add_argument("--settings", default=str(wl.SETTINGS_PATH))
    ap.add_argument("--screenshot", help="save a screenshot of the window to this PNG after --quit-after s, then quit")
    ap.add_argument("--quit-after", type=float, default=0.0, help="quit after this many seconds (0 = run until closed)")
    ap.add_argument("--screenshot-settings", help="open the Settings dialog, save a screenshot of it to this PNG, quit")
    a = ap.parse_args(argv)
    settings_path = Path(a.settings)
    settings, warning = wl.load_settings(settings_path)
    from thalamus.qt import QApplication, QTimer
    app = QApplication(sys.argv[:1])
    if a.screenshot_settings:
        dlg = build_settings_dialog(settings)
        dlg.show()

        def shot():
            dlg.grab().save(a.screenshot_settings)
            print("screenshot:", a.screenshot_settings)
            app.quit()
        QTimer.singleShot(500, shot)
        app.exec()
        sys.stdout.flush()
        os._exit(0)
    ctrl = Controller(settings)
    ctrl.settings_path = settings_path
    ctrl.settings_warning = warning
    ctrl.start()
    win = build_window(ctrl, settings_path)
    win.show()
    if a.screenshot or a.quit_after:
        def finish():
            if a.screenshot:
                win.grab().save(a.screenshot)
                print("screenshot:", a.screenshot)
                print("status:", ctrl.view()["text"])
            app.quit()
        QTimer.singleShot(int((a.quit_after or 5.0) * 1000), finish)
    rc = app.exec()
    ctrl.shutdown()
    sys.stdout.flush()
    os._exit(rc)  # ThalamusThread's worker thread is not a daemon and blocks a normal exit


if __name__ == "__main__":
    sys.exit(main())

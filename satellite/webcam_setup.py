#!/usr/bin/env python3
"""USB webcams (Logitech C920) for the satellite Thalamus: find them by serial, write the Thalamus config, set controls.

The thalamus-contrib WEBCAM node selects a camera by the number N of /dev/videoN, and N can change after a reboot
or a replug.  The template config (configs/satellite_webcam.json) therefore names each webcam by its serial
("Serial": "ACA0382F", a template-only key Thalamus does not know); this module turns the serial into the stable
link /dev/v4l/by-id/usb-046d_HD_Pro_Webcam_C920_<SERIAL>-video-index0 -> ../../videoN and writes "Camera" {index N,
name, description} into a copy of the config.  The link ending in video-index1 is the metadata node of the same
webcam, not a capture device: it is never used.

Webcam controls are lost when a webcam is unplugged, so they are set before capture with v4l2-ctl (for example
exposure_dynamic_framerate=0, without which the webcam drops to 15 frames/s in dim light).  The default is a FIXED
exposure (auto_exposure=1, exposure_time_absolute=312 = 31.2 ms, gain=128): measured on both C920, fixed runs at a
true 30.0 frames/s, automatic at 29.93.  apply_to_webcams() sets
controls on the webcams that are plugged in while Thalamus is streaming (the window's Settings dialog uses it).

No Qt, no Thalamus; tests: tests/test_webcam_setup.py (fake /dev folder, fake command runner).

Command line:
    python satellite/webcam_setup.py TEMPLATE OUT        write the resolved config, apply the controls,
                                                         print the problems; exit code 1 if a webcam is missing
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

BY_ID_DIR = "/dev/v4l/by-id"
DEFAULT_NAME = "HD Pro Webcam C920"
# Fixed exposure: the C920 runs at 30.0 frames/s fixed, 29.93 on automatic.  Order matters:
# auto_exposure (1 = manual, 3 = automatic) before exposure_time_absolute (0.1 ms; the C920 rounds down to 3, 5, 9, 19,
# 39, 78, 156, 312).  Same as camera_pc_logic.webcam_controls() with the default settings.
DEFAULT_CONTROLS = {"exposure_dynamic_framerate": 0, "auto_exposure": 1, "exposure_time_absolute": 312, "gain": 128,
                    "sharpness": 128}         # sharpness below 128 loses frames (2 every 2.73 s)
V4L2_CTL = "/usr/bin/v4l2-ctl"


def _link_for(serial: str, by_id_dir) -> Optional[Path]:
    d = Path(by_id_dir)
    if not serial or not d.is_dir():
        return None
    suffix = "_%s-video-index0" % serial        # index1 is the webcam's second node: not a capture device
    for p in sorted(d.iterdir()):
        if p.name.endswith(suffix):
            return p
    return None


def _name_from_link(link_name: str, serial: str) -> str:
    """"usb-046d_HD_Pro_Webcam_C920_ACA0382F-video-index0" -> "HD Pro Webcam C920"."""
    base = link_name[:-len("_%s-video-index0" % serial)]
    base = re.sub(r"^usb-[0-9a-fA-F]{4}_", "", base)
    return base.replace("_", " ").strip() or DEFAULT_NAME


def find_device(serial: str, by_id_dir=BY_ID_DIR) -> Optional[str]:
    """The resolved /dev/videoN of the webcam with this serial, or None (not plugged in)."""
    link = _link_for(serial, by_id_dir)
    return os.path.realpath(link) if link is not None else None


def has_webcam_nodes(config: dict) -> bool:
    return any(n.get("type") == "WEBCAM" for n in (config or {}).get("nodes", []))


def resolve_config(template: dict, by_id_dir=BY_ID_DIR) -> tuple[dict, list[str]]:
    """Copy of the template where every WEBCAM node with "Serial" gets "Camera" {index, name, description} and
    loses "Serial".  A serial that is not found gives a problem text ("webcam ACA0382F is not plugged in") and
    that node keeps no "Camera".  Nodes of other types are not touched."""
    config, problems = copy.deepcopy(template), []
    for node in config.get("nodes", []):
        if node.get("type") != "WEBCAM" or "Serial" not in node:
            continue
        serial = str(node.pop("Serial"))
        link = _link_for(serial, by_id_dir)
        dev = os.path.realpath(link) if link is not None else None
        m = re.search(r"video(\d+)$", dev or "")
        if link is None or not m:
            problems.append("webcam %s is not plugged in" % serial)
            continue
        node["Camera"] = {"index": int(m.group(1)), "name": _name_from_link(link.name, serial),
                          "description": "Video4Linux Device @ %s" % dev}
    return config, problems


def apply_controls(device: str, controls: dict, run: Callable = subprocess.run) -> Optional[str]:
    """v4l2-ctl -d DEVICE -c key=value ... ; an error text, or None when it worked.  Never raises."""
    if not controls:
        return None
    cmd = [V4L2_CTL, "-d", str(device)]
    for k, v in controls.items():
        cmd += ["-c", "%s=%s" % (k, v)]
    try:
        res = run(cmd, capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return "v4l2-ctl is not installed (controls of %s not set)" % device
    except Exception as exc:
        return "v4l2-ctl failed on %s: %s: %s" % (device, type(exc).__name__, exc)
    if getattr(res, "returncode", 0) != 0:
        msg = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "").strip().splitlines()
        return "v4l2-ctl failed on %s (exit %s)%s" % (device, res.returncode, ": " + msg[-1] if msg else "")
    return None


def prepare(template_path, out_path, controls: Optional[dict] = None, by_id_dir=BY_ID_DIR,
            run: Callable = subprocess.run) -> tuple[list[str], list[str]]:
    """Read the template, write the resolved config to out_path, apply the controls to every webcam found.
    Returns (problems, control_errors): problems = missing webcams, control_errors = v4l2-ctl failures."""
    template = json.loads(Path(template_path).read_text(encoding="utf-8"))
    config, problems = resolve_config(template, by_id_dir)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    errors = []
    for node in config.get("nodes", []):
        cam = node.get("Camera")
        if node.get("type") == "WEBCAM" and isinstance(cam, dict) and "index" in cam:
            err = apply_controls("/dev/video%d" % cam["index"], DEFAULT_CONTROLS if controls is None else controls, run)
            if err:
                errors.append(err)
    return problems, errors


def apply_to_webcams(template: dict, controls: dict, by_id_dir=BY_ID_DIR,
                     run: Callable = subprocess.run) -> tuple[list[str], list[str]]:
    """Apply the controls to every webcam of the template that is plugged in now (live, while Thalamus streams).
    Returns (problems, control_errors) like prepare(); writes nothing.  Never raises."""
    try:
        config, problems = resolve_config(template or {}, by_id_dir)
    except Exception as exc:
        return ["webcam configuration failed: %s: %s" % (type(exc).__name__, exc)], []
    errors = []
    for node in config.get("nodes", []):
        cam = node.get("Camera")
        if node.get("type") == "WEBCAM" and isinstance(cam, dict) and "index" in cam:
            err = apply_controls("/dev/video%d" % cam["index"], controls, run)
            if err:
                errors.append(err)
    return problems, errors


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("template")
    ap.add_argument("out")
    ap.add_argument("--by-id-dir", default=BY_ID_DIR)
    a = ap.parse_args(argv)
    problems, errors = prepare(a.template, a.out, by_id_dir=a.by_id_dir)
    for p in problems + errors:
        print(p, file=sys.stderr)
    print("wrote %s" % a.out)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Measure frame loss of one UVC webcam (Logitech C920) at one size and one set of camera controls.

Runs on the satellite with nothing else using the webcam. Uses only the standard library and v4l2-ctl.
Per frame it records the driver's sequence number, the frame's size in bytes and its timestamp (uvcvideo
derives it from the webcam's own clock, CLOCK_MONOTONIC). A gap is an interval longer than 1.5 frame periods.
  - gap with a sequence jump: the webcam started the frame but the driver dropped it (frame marked bad)
  - gap without a sequence jump: the webcam never sent the frame
Also records the USB alternate setting (bandwidth) the driver chose while streaming.

Usage:
  webcam_frame_gaps.py --device SERIAL_OR_PATH --size 1920x1080 --fps 30 --seconds 30 --label NAME \
      --out-dir DIR [--ctrl name=value ...] [--warmup 3] [--restore]
Writes DIR/NAME.csv (one row per frame) and appends one JSON line to DIR/summary.jsonl.
Controls are set one at a time, in the order given (put auto_exposure before exposure_time_absolute).
"""
import argparse
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time

DQBUF = re.compile(r"seq:\s*(\d+)\s+bytesused:\s*(\d+)\s+ts:\s*([\d.]+)")
GAP_FACTOR = 1.5


def parse_dqbuf(lines):
    """[(seq, bytesused, ts_seconds)] from `v4l2-ctl --verbose` capture lines."""
    out = []
    for line in lines:
        if "dqbuf" not in line:
            continue
        m = DQBUF.search(line)
        if m:
            out.append((int(m.group(1)), int(m.group(2)), float(m.group(3))))
    return out


def summarize(frames, fps, warmup_s=0.0):
    """Frame-loss summary. Frames in the first warmup_s seconds are left out (the webcam ramps its quality up)."""
    if len(frames) < 2:
        return {"frames": len(frames), "error": "fewer than 2 frames"}
    t0 = frames[0][2]
    kept = [f for f in frames if f[2] - t0 >= warmup_s]
    if len(kept) < 2:
        return {"frames": len(kept), "error": "fewer than 2 frames after warmup"}
    period = 1.0 / fps
    gaps, dropped_by_driver, missing_from_webcam, neighbors = [], 0, 0, []
    for a, b in zip(kept, kept[1:]):
        dt = b[2] - a[2]
        if dt > GAP_FACTOR * period:
            gaps.append(dt)
            lost_in_seq = b[0] - a[0] - 1
            lost_in_time = round(dt / period) - 1
            dropped_by_driver += max(lost_in_seq, 0)
            missing_from_webcam += max(lost_in_time - max(lost_in_seq, 0), 0)
            neighbors.append((a[1], b[1]))
    span = kept[-1][2] - kept[0][2]
    sizes = sorted(f[1] for f in kept)
    expected = round(span / period) + 1
    return {
        "frames": len(kept),
        "seconds": round(span, 2),
        "fps": round((len(kept) - 1) / span, 3) if span else None,
        "expected_frames": expected,
        "lost_frames": expected - len(kept),
        "gaps": len(gaps),
        "longest_gap_ms": round(max(gaps) * 1e3, 1) if gaps else round(period * 1e3, 1),
        "dropped_by_driver": dropped_by_driver,
        "missing_from_webcam": missing_from_webcam,
        "seq_jumps": sum(1 for a, b in zip(kept, kept[1:]) if b[0] - a[0] != 1),
        "bytes_median": sizes[len(sizes) // 2],
        "bytes_p95": sizes[int(0.95 * (len(sizes) - 1))],
        "bytes_max": sizes[-1],
        "bytes_next_to_gaps_median": statistics.median([max(n) for n in neighbors]) if neighbors else None,
    }


def resolve_device(dev):
    if os.path.exists(dev):
        return dev
    hits = sorted(glob.glob("/dev/v4l/by-id/*%s*-video-index0" % dev))
    if not hits:
        sys.exit("no webcam matches %r" % dev)
    return hits[0]


def usb_interface_dir(dev):
    """sysfs folder of the video interface (…/1-2:1.0) of a /dev/videoN."""
    node = os.path.basename(os.path.realpath(dev))
    return os.path.realpath("/sys/class/video4linux/%s/device" % node)


def streaming_alt_setting(dev):
    """bAlternateSetting of the webcam's video-streaming interface (interface 1), None if not found."""
    path = re.sub(r"\.\d+$", ".1", usb_interface_dir(dev)) + "/bAlternateSetting"
    try:
        return int(open(path).read().strip())
    except OSError:
        return None


def v4l2(dev, *args, check=True):
    return subprocess.run(["v4l2-ctl", "-d", dev, *args], capture_output=True, text=True, check=check).stdout


def read_controls(dev):
    ctrls = {}
    for line in v4l2(dev, "-l").splitlines():
        m = re.match(r"\s*(\w+) 0x[0-9a-f]+ \(\w+\)\s*:.*?value=(-?\d+)", line)
        if m:
            ctrls[m.group(1)] = int(m.group(2))
    return ctrls


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=float, default=30.0)
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--warmup", type=float, default=3.0)
    ap.add_argument("--settle", type=float, default=2.0, help="seconds between setting controls and streaming")
    ap.add_argument("--ctrl", action="append", default=[])
    ap.add_argument("--label", required=True)
    ap.add_argument("--scene", default="still")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--restore", action="store_true", help="put the controls back as they were afterwards")
    a = ap.parse_args()

    dev = resolve_device(a.device)
    os.makedirs(a.out_dir, exist_ok=True)
    before = read_controls(dev)
    w, h = a.size.split("x")
    v4l2(dev, "--set-fmt-video=width=%s,height=%s,pixelformat=MJPG" % (w, h), "--set-parm=%g" % a.fps)
    for c in a.ctrl:
        v4l2(dev, "-c", c)
        time.sleep(0.2)
    time.sleep(a.settle)
    controls = read_controls(dev)

    alt = {}

    def sample_alt():
        time.sleep(min(3.0, a.seconds / 2))
        alt["value"] = streaming_alt_setting(dev)

    threading.Thread(target=sample_alt, daemon=True).start()
    count = int(round((a.seconds + a.warmup) * a.fps))
    t_start = time.time()
    p = subprocess.run(["v4l2-ctl", "-d", dev, "--stream-mmap=4", "--stream-count=%d" % count, "--verbose"],
                       capture_output=True, text=True)
    frames = parse_dqbuf((p.stdout + p.stderr).splitlines())

    with open(os.path.join(a.out_dir, a.label + ".csv"), "w") as f:
        f.write("seq,bytesused,ts_s\n")
        for s, b, t in frames:
            f.write("%d,%d,%.6f\n" % (s, b, t))
    summary = {"label": a.label, "device": os.path.basename(dev), "size": a.size, "fps_set": a.fps,
               "scene": a.scene, "ctrl_set": a.ctrl, "started": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(t_start)),
               "alt_setting": alt.get("value"), "controls": controls, "warmup_s": a.warmup}
    summary.update(summarize(frames, a.fps, a.warmup))
    with open(os.path.join(a.out_dir, "summary.jsonl"), "a") as f:
        f.write(json.dumps(summary) + "\n")
    if a.restore:
        for name in ("auto_exposure", "focus_automatic_continuous", "white_balance_automatic"):
            if name in before:
                v4l2(dev, "-c", "%s=%d" % (name, before[name]), check=False)
        for name, val in before.items():
            v4l2(dev, "-c", "%s=%d" % (name, val), check=False)   # read-only/inactive ones just fail
    keys = ("label", "fps", "lost_frames", "gaps", "dropped_by_driver", "missing_from_webcam", "longest_gap_ms",
            "bytes_median", "bytes_max", "alt_setting")
    print(json.dumps({k: summary.get(k) for k in keys}))


if __name__ == "__main__":
    main()

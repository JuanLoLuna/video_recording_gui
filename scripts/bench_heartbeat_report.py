#!/usr/bin/env python3
"""Bench-test analysis for the GUI-run heartbeat (plan docs/plans/2026-12-01-heartbeat-bench-test.md).

Two checks:
  1. No gap (D1): the heartbeat log is one run (one header/instance, one segment),
     consecutive pulse seq, no timeline_break/reanchor/error record, a stop record at
     the end, and every pulse-to-pulse interval (monotonic edge time w0_mono_ns) is
     <= the header's max_interval_s + 0.1 s.
  2. Offset two ways (D2), per video label, from the per-pulse CSVs of the two Sleeve
     tools (video_fiducial_diagnose.py / adc_fiducial_diagnose.py --per-pulse-csv):
       via_server_exe_ms = (adc app_mono_ns - video true_mono_ns) / 1e6
       via_led_adc_ms    = (adc true_mono_ns - video true_mono_ns) / 1e6
       diff_ms           = via_server_exe_ms - via_led_adc_ms  (= the ADC tool's own error)
     joined on (segment, seq). PASS when |median diff| <= half a frame period and
     >= 95 % of pulses have |diff| <= one frame period.
     Reported separately, NOT part of any verdict: gui_frame_time_offset_ms =
       (video believed_mono_ns - video true_mono_ns) / 1e6 (median, p5, p95, std).
     If a CSV has a block_verdict column, rows with "reject" are dropped before the
     join (counted per side in summary.json); without the column all rows are kept
     and summary.json says so.

The offset check is skipped when no --video-csv/--adc-csv is given (gap check only).

Usage:
  bench_heartbeat_report.py --log 'heartbeat_*.jsonl' --out OUT
      [--video-csv before_cam0=v.csv ...] [--adc-csv adc.csv] [--fps 30]
      [--video-metadata before_cam0=meta.csv] [--kill-time 2026-12-02T15:04:05+00:00]
      [--run-tools --sleeve-sync-service DIR --video before_cam0=X.avi
        --tha REC.tha --channel ch0]

Kill times without a timezone are read as UTC (heartbeat wall_ns is UTC epoch).
Exit code: 0 all checks PASS, 1 any FAIL, 2 bad input.
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

INTERVAL_TOLERANCE_S = 0.1
FRAC_WITHIN_ONE_FRAME = 0.95
VIDEO_COLS = ["seq", "segment", "heartbeat_mono_ns", "true_mono_ns", "believed_mono_ns",
              "error_ms", "frame_index"]
ADC_COLS = ["seq", "segment", "heartbeat_mono_ns", "true_mono_ns", "app_mono_ns",
            "error_ms", "sample_index"]


class BadInput(Exception):
    pass


# ---------------------------------------------------------------- loading

def expand_logs(patterns):
    paths = []
    for pat in patterns:
        hits = sorted(glob.glob(pat))
        if not hits:
            raise BadInput(f"--log matched no file: {pat}")
        paths.extend(hits)
    return paths


def load_heartbeat(paths):
    recs = []
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                for n, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except json.JSONDecodeError as e:
                        raise BadInput(f"{p}:{n}: not JSON ({e})")
                    r["_file"] = str(p)
                    recs.append(r)
        except OSError as e:
            raise BadInput(f"cannot read {p}: {e}")
    if not recs:
        raise BadInput("heartbeat log is empty")
    return recs


def parse_kill_time(s):
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise BadInput(f"bad --kill-time (want ISO 8601): {s}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(round(dt.timestamp() * 1e9))


def read_csv_rows(path, cols, what):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rd = csv.DictReader(f)
            missing = [c for c in cols if c not in (rd.fieldnames or [])]
            if missing:
                raise BadInput(f"{what} {path}: missing columns {missing}")
            return list(rd)
    except OSError as e:
        raise BadInput(f"cannot read {what} {path}: {e}")


def fnum(s):
    """Float or None for empty / nan / non-numeric."""
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


def keyed(rows, value_cols):
    """{(segment, seq): {col: float}} keeping only rows whose value_cols are all numbers."""
    out, bad = {}, 0
    for r in rows:
        seq, seg = fnum(r["seq"]), fnum(r["segment"])
        vals = {c: fnum(r[c]) for c in value_cols}
        if seq is None or seg is None or any(v is None for v in vals.values()):
            bad += 1
            continue
        out[(int(seg), int(seq))] = vals
    return out, bad


def fps_from_metadata(path):
    """Median frame rate from the system_time column (seconds) of a frame metadata CSV."""
    rows = read_csv_rows(path, ["system_time"], "video metadata")
    t = np.array([v for v in (fnum(r["system_time"]) for r in rows) if v is not None])
    if len(t) < 3:
        raise BadInput(f"video metadata {path}: too few frames to get fps")
    dt = float(np.median(np.diff(t)))
    if dt <= 0:
        raise BadInput(f"video metadata {path}: system_time not increasing")
    return 1.0 / dt


# ---------------------------------------------------------------- check 1: gap

def gap_check(recs, kill_wall_ns=()):
    reasons = []
    headers = [r for r in recs if r.get("rec") == "header"]
    pulses = [r for r in recs if r.get("rec") == "pulse"]
    if len(headers) != 1:
        reasons.append(f"{len(headers)} header record(s), want exactly 1")
    instances = {h.get("instance") for h in headers}
    if len(instances) > 1:
        reasons.append(f"{len(instances)} different instances")
    files = sorted({r["_file"] for r in recs})
    if len(files) > 1:
        reasons.append(f"{len(files)} log files, want 1")
    segs = sorted({p.get("segment") for p in pulses})
    if len(segs) > 1:
        reasons.append(f"pulses in {len(segs)} segments {segs}")
    for kind in ("timeline_break", "reanchor", "error"):
        n = sum(1 for r in recs if r.get("rec") == kind)
        if n:
            reasons.append(f"{n} {kind} record(s)")
    stops = [r for r in recs if r.get("rec") == "stop"]
    stop_missing = not stops or recs[-1].get("rec") != "stop"
    if stop_missing:
        reasons.append("no stop record at the end of the log")
    if not pulses:
        reasons.append("no pulse records")

    max_iv = None
    if headers:
        max_iv = (headers[0].get("config") or {}).get("max_interval_s")
    if max_iv is None:
        reasons.append("header has no config.max_interval_s")
    limit_s = None if max_iv is None else float(max_iv) + INTERVAL_TOLERANCE_S

    rows = []
    seq_ok = True
    for a, b in zip(pulses, pulses[1:]):
        iv = (b["w0_mono_ns"] - a["w0_mono_ns"]) / 1e9
        consecutive = b["seq"] == a["seq"] + 1 and b.get("segment") == a.get("segment")
        if not consecutive:
            seq_ok = False
        ok = consecutive and (limit_s is None or iv <= limit_s)
        rows.append({
            "segment": a.get("segment"), "seq_from": a["seq"], "seq_to": b["seq"],
            "t_from_mono_ns": a["w0_mono_ns"], "t_to_mono_ns": b["w0_mono_ns"],
            "wall_from_ns": a.get("wall_ns"), "wall_to_ns": b.get("wall_ns"),
            "interval_s": iv, "limit_s": limit_s, "ok": ok,
        })
    if not seq_ok:
        reasons.append("pulse seq not consecutive")
    over = [r for r in rows if limit_s is not None and r["interval_s"] > limit_s]
    if over:
        reasons.append(f"{len(over)} interval(s) above max_interval_s + {INTERVAL_TOLERANCE_S} s "
                       f"(largest {max(r['interval_s'] for r in over):.3f} s)")

    largest = max(rows, key=lambda r: r["interval_s"]) if rows else None
    kills = []
    for k in kill_wall_ns:
        span = None
        for r in rows:
            if r["wall_from_ns"] is not None and r["wall_from_ns"] <= k <= r["wall_to_ns"]:
                span = r
                break
        entry = {"kill_wall_ns": k,
                 "kill_wall_iso": datetime.fromtimestamp(k / 1e9, timezone.utc).isoformat()}
        if span is None:
            first = pulses[0].get("wall_ns") if pulses else None
            last = pulses[-1].get("wall_ns") if pulses else None
            entry["spanning_interval"] = None
            entry["note"] = "kill time is outside the pulse record"
            if first is not None and last is not None and not (first <= k <= last):
                reasons.append(f"kill time {entry['kill_wall_iso']} is outside the log "
                               "(clock or time zone mismatch?)")
        else:
            entry["spanning_interval"] = {"seq_from": span["seq_from"], "seq_to": span["seq_to"],
                                          "interval_s": span["interval_s"], "ok": span["ok"]}
        kills.append(entry)

    summary = {
        "verdict": "PASS" if not reasons else "FAIL",
        "reasons": reasons,
        "n_pulses": len(pulses),
        "n_intervals": len(rows),
        "n_headers": len(headers),
        "n_files": len(files),
        "segments": segs,
        "stop_record": (not stop_missing),
        "stop_reason": stops[-1].get("reason") if stops else None,
        "max_interval_s_config": max_iv,
        "limit_s": limit_s,
        "largest_interval_s": largest["interval_s"] if largest else None,
        "largest_interval_seq": [largest["seq_from"], largest["seq_to"]] if largest else None,
        "kills": kills,
    }
    if headers:
        summary["instance"] = headers[0].get("instance")
        summary["header_version"] = headers[0].get("version")
        summary["started_wall_iso"] = headers[0].get("started_wall_iso")
    return summary, rows, pulses


# ---------------------------------------------------------------- check 2: offsets

def pct(a, q):
    return float(np.percentile(a, q)) if len(a) else None


def stats(a):
    a = np.asarray(a, float)
    return {"median": pct(a, 50), "p5": pct(a, 5), "p95": pct(a, 95)}


def drop_rejects(rows):
    """(kept rows, info). Drops rows whose block_verdict is "reject" if the column exists."""
    if not rows or "block_verdict" not in rows[0]:
        return list(rows), {"column_present": False, "n_rejected": 0,
                            "note": "no block_verdict column: all rows kept"}
    kept = [r for r in rows if (r.get("block_verdict") or "").strip().lower() != "reject"]
    return kept, {"column_present": True, "n_rejected": len(rows) - len(kept)}


def offset_check(label, video_rows, adc_rows, fps):
    video_rows, v_rej = drop_rejects(video_rows)
    adc_rows, a_rej = drop_rejects(adc_rows)
    vk, v_bad = keyed(video_rows, ["heartbeat_mono_ns", "true_mono_ns", "believed_mono_ns"])
    ak, a_bad = keyed(adc_rows, ["heartbeat_mono_ns", "true_mono_ns", "app_mono_ns"])
    both = sorted(set(vk) & set(ak))
    frame_ms = 1000.0 / fps
    out = []
    for key in both:
        v, a = vk[key], ak[key]
        server = (a["app_mono_ns"] - v["true_mono_ns"]) / 1e6
        led = (a["true_mono_ns"] - v["true_mono_ns"]) / 1e6
        out.append({"segment": key[0], "seq": key[1],
                    "heartbeat_mono_ns": int(v["heartbeat_mono_ns"]),
                    "via_server_exe_ms": server, "via_led_adc_ms": led,
                    "diff_ms": server - led,
                    "gui_frame_time_offset_ms":
                        (v["believed_mono_ns"] - v["true_mono_ns"]) / 1e6})
    summ = {
        "label": label, "fps": fps, "frame_period_ms": frame_ms,
        "n_matched": len(out),
        "n_video_only": len(set(vk) - set(ak)), "n_adc_only": len(set(ak) - set(vk)),
        "n_video_rows_unusable": v_bad, "n_adc_rows_unusable": a_bad,
        "n_video_rows": len(video_rows), "n_adc_rows": len(adc_rows),
        "block_verdict_filter": {"video": v_rej, "adc": a_rej},
    }
    # Not part of any verdict: the GUI's own frame times vs the LED-fitted video times.
    gui = [(v["believed_mono_ns"] - v["true_mono_ns"]) / 1e6 for v in vk.values()]
    if gui:
        summ["gui_frame_time_offset_ms"] = dict(stats(gui), std=float(np.std(gui)), n=len(gui))
    reasons = []
    if not out:
        reasons.append("no pulse matched between ADC and video")
        summ.update(verdict="FAIL", reasons=reasons)
        return summ, out
    diff = np.array([r["diff_ms"] for r in out])
    summ["via_server_exe_ms"] = stats([r["via_server_exe_ms"] for r in out])
    summ["via_led_adc_ms"] = stats([r["via_led_adc_ms"] for r in out])
    summ["diff_ms"] = stats(diff)
    frac = float(np.mean(np.abs(diff) <= frame_ms))
    summ["frac_within_one_frame"] = frac
    med = float(np.median(diff))
    summ["criteria"] = {"abs_median_diff_ms_max": frame_ms / 2,
                        "frac_within_one_frame_min": FRAC_WITHIN_ONE_FRAME}
    if abs(med) > frame_ms / 2:
        reasons.append(f"|median diff| {abs(med):.2f} ms > half a frame ({frame_ms/2:.2f} ms)")
    if frac < FRAC_WITHIN_ONE_FRAME:
        reasons.append(f"{frac*100:.1f} % of pulses within one frame ({frame_ms:.2f} ms), "
                       f"want >= {FRAC_WITHIN_ONE_FRAME*100:.0f} %")
    summ.update(verdict="PASS" if not reasons else "FAIL", reasons=reasons)
    return summ, out


# ---------------------------------------------------------------- tools

def run_tool(sync_dir, script, args, out_path):
    cmd = [sys.executable, script] + args
    cp = subprocess.run(cmd, cwd=sync_dir, capture_output=True, text=True)
    out_path.write_text(f"$ {' '.join(cmd)}\n(cwd {sync_dir})\n--- stdout ---\n{cp.stdout}\n"
                        f"--- stderr ---\n{cp.stderr}\n--- exit {cp.returncode} ---\n",
                        encoding="utf-8")
    if cp.returncode != 0:
        raise BadInput(f"{script} failed (exit {cp.returncode}); see {out_path}")


def git_commit(path):
    try:
        cp = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                            capture_output=True, text=True, timeout=10)
        return cp.stdout.strip() or None
    except Exception:
        return None


# ---------------------------------------------------------------- output

def write_csv(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c) for c in cols})


def make_plots(out, gap_rows, gap_summary, pulses, offsets, kill_wall_ns):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig_dir = out / "figures"
    t0_wall = pulses[0].get("wall_ns") if pulses else None
    t0_mono = pulses[0]["w0_mono_ns"] if pulses else None

    if gap_rows:
        fig, ax = plt.subplots(figsize=(9, 4))
        x = [(r["t_to_mono_ns"] - t0_mono) / 1e9 for r in gap_rows]
        ax.plot(x, [r["interval_s"] for r in gap_rows], ".-", ms=3, lw=0.8, label="interval")
        if gap_summary["limit_s"] is not None:
            ax.axhline(gap_summary["limit_s"], color="r", ls="--",
                       label=f"max_interval_s + {INTERVAL_TOLERANCE_S} s")
        for i, k in enumerate(kill_wall_ns):
            if t0_wall is not None:
                ax.axvline((k - t0_wall) / 1e9, color="k", ls=":", label="GUI kill" if i == 0 else None)
        ax.set_xlabel("time since first pulse (s, monotonic)")
        ax.set_ylabel("pulse interval (s)")
        ax.set_title(f"Heartbeat pulse intervals: {gap_summary['verdict']}")
        ax.legend()
        fig.tight_layout()
        fig.savefig(fig_dir / "intervals.png", dpi=110)
        plt.close(fig)

    for label, (summ, rows) in offsets.items():
        if not rows:
            continue
        t = [(r["heartbeat_mono_ns"] - rows[0]["heartbeat_mono_ns"]) / 1e9 for r in rows]
        fig, ax = plt.subplots(figsize=(9, 4))
        ax.plot(t, [r["via_server_exe_ms"] for r in rows], ".", ms=4, label="via server.exe")
        ax.plot(t, [r["via_led_adc_ms"] for r in rows], "x", ms=4, label="via LED + ADC")
        ax.set_xlabel("time since first matched pulse (s)")
        ax.set_ylabel("sensor-to-video offset (ms)")
        ax.set_title(f"{label}: offset two ways ({summ['verdict']})")
        ax.legend()
        fig.tight_layout()
        fig.savefig(fig_dir / f"offsets_{label}.png", dpi=110)
        plt.close(fig)

        fig, ax = plt.subplots(figsize=(6, 4))
        d = [r["diff_ms"] for r in rows]
        ax.hist(d, bins=40)
        fp = summ["frame_period_ms"]
        for v in (-fp, -fp / 2, fp / 2, fp):
            ax.axvline(v, color="r", ls="--", lw=0.8)
        ax.axvline(summ["diff_ms"]["median"], color="k", lw=1.2, label="median")
        ax.set_xlabel("server.exe offset - LED/ADC offset (ms)")
        ax.set_ylabel("pulses")
        ax.set_title(f"{label}: difference (red: half and one frame)")
        ax.legend()
        fig.tight_layout()
        fig.savefig(fig_dir / f"diff_hist_{label}.png", dpi=110)
        plt.close(fig)


README = """# Heartbeat bench-test report

Written by scripts/bench_heartbeat_report.py. Checks follow
docs/plans/2026-12-01-heartbeat-bench-test.md (D1, D2).

- summary.json (in results/): all verdicts, numbers, input paths, tool commits.
- results/gap_check.csv: one row per consecutive pulse interval (seq, monotonic times,
  interval in s, limit, ok).
- results/offsets_<label>.csv: one row per pulse seen in both the ADC and that video:
  via_server_exe_ms = (adc app - video true)/1e6,
  via_led_adc_ms = (adc true - video true)/1e6, diff_ms = difference of the two (= the ADC
  tool's own error), and gui_frame_time_offset_ms = (video believed - video true)/1e6 (the GUI's
  own frame times vs the LED fit; reported only, not part of any verdict).
  Rows whose block_verdict is "reject" are dropped first (counts in summary.json).
- figures/intervals.png: pulse interval vs time, limit line, GUI kills marked.
- figures/offsets_<label>.png: both offsets per pulse over time.
- figures/diff_hist_<label>.png: histogram of diff_ms with half/one frame marks.
- tools/: printed output of the two Sleeve tools (only with --run-tools), and the per-pulse
  CSVs they wrote.
"""


def build_parser():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--log", action="append", required=True,
                   help="heartbeat jsonl (glob ok, repeatable)")
    p.add_argument("--video-csv", action="append", default=[], metavar="LABEL=PATH")
    p.add_argument("--adc-csv")
    p.add_argument("--video-metadata", action="append", default=[], metavar="LABEL=PATH",
                   help="frame metadata CSV, to get that video's fps")
    p.add_argument("--fps", type=float)
    p.add_argument("--kill-time", action="append", default=[], metavar="ISO")
    p.add_argument("--out", required=True)
    p.add_argument("--run-tools", action="store_true")
    p.add_argument("--sleeve-sync-service")
    p.add_argument("--video", action="append", default=[], metavar="LABEL=PATH.avi")
    p.add_argument("--tha")
    p.add_argument("--channel")
    return p


def split_label(s, what):
    if "=" not in s:
        raise BadInput(f"{what} wants LABEL=PATH, got {s!r}")
    label, path = s.split("=", 1)
    if not label or any(c in label for c in "/\\ "):
        raise BadInput(f"{what}: bad label {label!r}")
    return label, path


def main(argv=None):
    a = build_parser().parse_args(argv)
    try:
        return _run(a)
    except BadInput as e:
        print(f"bad input: {e}", file=sys.stderr)
        return 2


def _run(a):
    out = Path(a.out)
    (out / "results").mkdir(parents=True, exist_ok=True)
    (out / "figures").mkdir(parents=True, exist_ok=True)

    log_paths = expand_logs(a.log)
    recs = load_heartbeat(log_paths)
    kill_ns = [parse_kill_time(k) for k in a.kill_time]

    video_csvs = dict(split_label(s, "--video-csv") for s in a.video_csv)
    adc_csv = a.adc_csv
    tool_info = {}
    if a.run_tools:
        if not (a.sleeve_sync_service and a.tha and a.channel and a.video):
            raise BadInput("--run-tools needs --sleeve-sync-service, --video, --tha, --channel")
        sd = Path(a.sleeve_sync_service)
        if not sd.is_dir():
            raise BadInput(f"--sleeve-sync-service is not a folder: {sd}")
        (out / "tools").mkdir(exist_ok=True)
        tool_info = {"sleeve_sync_service": str(sd), "sleeve_commit": git_commit(sd)}
        logs_arg = log_paths[0] if len(log_paths) == 1 else None
        if logs_arg is None:
            raise BadInput("--run-tools needs exactly one heartbeat log file")
        adc_csv = str((out / "tools" / "adc_per_pulse.csv").resolve())
        run_tool(sd, "adc_fiducial_diagnose.py",
                 ["--tha", str(Path(a.tha).resolve()), "--log", str(Path(logs_arg).resolve()),
                  "--channel", a.channel, "--per-pulse-csv", adc_csv],
                 out / "tools" / "adc_fiducial_diagnose.txt")
        for s in a.video:
            label, vpath = split_label(s, "--video")
            vcsv = str((out / "tools" / f"video_per_pulse_{label}.csv").resolve())
            run_tool(sd, "video_fiducial_diagnose.py",
                     ["--video", str(Path(vpath).resolve()), "--log", str(Path(logs_arg).resolve()),
                      "--per-pulse-csv", vcsv],
                     out / "tools" / f"video_fiducial_diagnose_{label}.txt")
            video_csvs[label] = vcsv

    # check 1
    gap_summary, gap_rows, pulses = gap_check(recs, kill_ns)
    write_csv(out / "results" / "gap_check.csv", gap_rows,
              ["segment", "seq_from", "seq_to", "t_from_mono_ns", "t_to_mono_ns",
               "wall_from_ns", "wall_to_ns", "interval_s", "limit_s", "ok"])

    # check 2
    offsets = {}
    offset_summaries = {}
    run_offsets = bool(video_csvs or adc_csv)
    if run_offsets:
        if not (video_csvs and adc_csv):
            raise BadInput("the offset check needs both --video-csv and --adc-csv")
        adc_rows = read_csv_rows(adc_csv, ADC_COLS, "ADC CSV")
        meta = dict(split_label(s, "--video-metadata") for s in a.video_metadata)
        for label, vpath in video_csvs.items():
            vrows = read_csv_rows(vpath, VIDEO_COLS, "video CSV")
            if label in meta:
                fps = fps_from_metadata(meta[label])
            elif a.fps:
                fps = a.fps
            else:
                raise BadInput(f"no fps for {label}: give --fps or --video-metadata {label}=PATH")
            if fps <= 0:
                raise BadInput("fps must be > 0")
            summ, rows = offset_check(label, vrows, adc_rows, fps)
            summ["video_csv"] = str(vpath)
            offsets[label] = (summ, rows)
            offset_summaries[label] = summ
            write_csv(out / "results" / f"offsets_{label}.csv", rows,
                      ["segment", "seq", "heartbeat_mono_ns", "via_server_exe_ms",
                       "via_led_adc_ms", "diff_ms", "gui_frame_time_offset_ms"])

    verdicts = [gap_summary["verdict"]] + [s["verdict"] for s in offset_summaries.values()]
    overall = "PASS" if all(v == "PASS" for v in verdicts) else "FAIL"
    summary = {
        "overall": overall,
        "gap_check": gap_summary,
        "offset_check": offset_summaries if run_offsets else "not run (no CSVs given)",
        "inputs": {"log": [str(p) for p in log_paths], "video_csv": video_csvs,
                   "adc_csv": adc_csv, "kill_time": a.kill_time},
        "tools": tool_info,
        "script_commit": git_commit(Path(__file__).resolve().parent),
        "generated": datetime.now(timezone.utc).isoformat(),
    }
    (out / "results" / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "README.md").write_text(README, encoding="utf-8")
    make_plots(out, gap_rows, gap_summary, pulses, offsets, kill_ns)

    print(f"gap check: {gap_summary['verdict']}  pulses {gap_summary['n_pulses']}  "
          f"largest interval {gap_summary['largest_interval_s']}")
    for r in gap_summary["reasons"]:
        print(f"  - {r}")
    for label, s in offset_summaries.items():
        med = s.get("diff_ms", {}).get("median")
        print(f"offsets {label}: {s['verdict']}  matched {s['n_matched']}  median diff {med}")
        for r in s["reasons"]:
            print(f"  - {r}")
        g = s.get("gui_frame_time_offset_ms")
        if g:
            print(f"  gui_frame_time_offset_ms (not in verdict): median {g['median']:.2f}  "
                  f"p5 {g['p5']:.2f}  p95 {g['p95']:.2f}  std {g['std']:.2f}  n {g['n']}")
        f = s["block_verdict_filter"]
        print(f"  block_verdict reject rows dropped: video {f['video']['n_rejected']}"
              f"{'' if f['video']['column_present'] else ' (no column)'}, adc {f['adc']['n_rejected']}"
              f"{'' if f['adc']['column_present'] else ' (no column)'}")
    print(f"overall: {overall}   out: {out}")
    return 0 if overall == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Incremental reader of the heartbeat's jsonl log (no Qt).  Tests: tests/test_heartbeat_log.py.

Each ``poll(path)`` reads only the bytes appended since the previous call (complete lines only; a partial last
line waits for the next call), so a multi-hour log is never re-read.  When ``path`` changes (a suspend rolls the
heartbeat over to a new jsonl) the new file is read from its start and the totals carry over.  ``reset()``
starts a new run (totals to zero)."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Optional


@dataclass
class HeartbeatLogSummary:
    pulses: int = 0
    last_pulse_wall_s: Optional[float] = None     # unix seconds of the last pulse (from wall_ns)
    seconds_since_last_pulse: Optional[float] = None
    errors: int = 0
    last_error: str = ""
    timeline_breaks: int = 0
    line3_state: str = ""                         # "up" / "down" / "" (no line-3 health record)


class HeartbeatLogReader:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self._path: Optional[str] = None
        self._offset = 0
        self._pulses = 0
        self._last_wall_ns: Optional[int] = None
        self._errors = 0
        self._last_error = ""
        self._breaks = 0
        self._line3 = ""

    def _apply(self, rec: dict) -> None:
        kind = rec.get("rec")
        if kind == "pulse":
            self._pulses += 1
            w = rec.get("wall_ns")
            if isinstance(w, (int, float)):
                self._last_wall_ns = int(w)
        elif kind == "error":
            self._errors += 1
            where = ("line %s: " % rec["line"]) if rec.get("line") is not None else (
                ("segment %s: " % rec["segment"]) if rec.get("segment") is not None else "")
            self._last_error = where + str(rec.get("detail") or rec.get("message") or "error")
        elif kind == "timeline_break":
            self._breaks += 1
        elif kind == "health" and rec.get("line") == 3:
            self._line3 = str(rec.get("state") or "")

    def _read_new(self, path: str) -> None:
        try:
            with open(path, "rb") as f:
                f.seek(self._offset)
                data = f.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return                                  # no complete line yet
        for raw in data[:end].split(b"\n"):
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if isinstance(rec, dict):
                self._apply(rec)
        self._offset += end + 1

    def poll(self, path, now_s: Optional[float] = None) -> HeartbeatLogSummary:
        """Read what is new in ``path`` (None: nothing to read, the totals so far are returned)."""
        if path is not None:
            p = str(path)
            if p != self._path:
                self._path, self._offset = p, 0
            else:
                try:
                    import os
                    if os.path.getsize(p) < self._offset:     # file replaced / truncated: start over
                        self._offset = 0
                except OSError:
                    pass
            self._read_new(p)
        return self.summary(now_s)

    def summary(self, now_s: Optional[float] = None) -> HeartbeatLogSummary:
        now = time.time() if now_s is None else now_s
        last = self._last_wall_ns / 1e9 if self._last_wall_ns is not None else None
        return HeartbeatLogSummary(
            pulses=self._pulses, last_pulse_wall_s=last,
            seconds_since_last_pulse=None if last is None else max(0.0, now - last),
            errors=self._errors, last_error=self._last_error, timeline_breaks=self._breaks,
            line3_state=self._line3)

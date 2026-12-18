"""Pure helpers shared by the two satellite windows' status panel (no Qt; tests: tests/test_status_panel_logic.py).

A status panel is a list of rows [(label, level, text)], level = green | orange | red | grey, plus one big
overall line derived from them, plus a "Details" list of one-line "label: message" strings."""
from __future__ import annotations

from typing import Iterable, Optional

GREEN, ORANGE, RED, GREY = "green", "orange", "red", "grey"
COLORS = {GREEN: "#2e9e44", ORANGE: "#e08a00", RED: "#d32f2f", GREY: "#9e9e9e"}
REC_COLOR = "#d32f2f"
DETAIL_MAX_LINES = 12
DETAIL_LINE_CHARS = 300


def fmt_elapsed(s: float) -> str:
    s = int(max(0, s))
    return "%02d:%02d:%02d" % (s // 3600, s % 3600 // 60, s % 60)


def rec_badge(elapsed_s: float) -> str:
    """The red recording indicator text: "● REC 00:01:23"."""
    return "● REC " + fmt_elapsed(elapsed_s)


def window_title(base: str, recording: bool) -> str:
    return ("● REC " + base) if recording else base


def overall_line(rows: list, ok_text: str) -> tuple[str, str]:
    """(level, text) for the big line: the first red row ("Receiver: not reachable"), else the first orange
    row, else (green, ok_text). Grey rows (not applicable / not known yet) never decide."""
    for want in (RED, ORANGE):
        for label, level, text in rows:
            if level == want:
                return want, "%s: %s" % (label, text) if text else label
    return GREEN, ok_text


def one_line(message: object, limit: int = DETAIL_LINE_CHARS) -> str:
    """A message on a single line (newlines become ' | '), cut to `limit` characters."""
    s = " | ".join(p.strip() for p in str(message).splitlines() if p.strip())
    return s if len(s) <= limit else s[:limit - 1] + "…"


def detail_lines(items: Iterable[tuple[str, Optional[str]]], rows: list,
                 max_lines: int = DETAIL_MAX_LINES) -> list[str]:
    """"label: message" lines for the Details section, one per item. Empty messages and messages that a row
    already shows (the message is part of a row's text) are left out; identical lines appear once; at most max_lines (the first ones:
    callers list the most important first)."""
    shown = {text for _l, _lv, text in rows}
    out: list[str] = []
    for label, message in items:
        if not message:
            continue
        line = "%s: %s" % (label, one_line(message))
        if any(str(message) in text for text in shown) or line in out:
            continue
        out.append(line)
    return out[:max_lines]


def details_title(open_: bool, n_lines: int) -> str:
    return ("Details ▾" if open_ else "Details ▸") + ("" if not n_lines else " (%d)" % n_lines)


def indicators_title(open_: bool, rows: list) -> str:
    """Button text of the collapsible indicator box: "Indicators ▸ · 6 ok · 1 needs attention"."""
    levels = [r[1] for r in rows]
    ok = levels.count("green")
    bad = sum(1 for l in levels if l in ("orange", "red"))
    parts = ["Indicators ▾" if open_ else "Indicators ▸"]
    if ok:
        parts.append("%d ok" % ok)
    if bad:
        parts.append("%d need%s attention" % (bad, "" if bad > 1 else "s"))
    return " · ".join(parts)


def two_column_cells(n: int) -> list:
    """(row, block) for n indicator rows in two columns, filled column by column (left gets the extra one)."""
    half = (n + 1) // 2
    return [(i, 0) if i < half else (i - half, 1) for i in range(n)]


def indicators_summary(rows: list) -> list:
    """Right side of the Indicators card header: [(level, text)], e.g. [("green", "6 ok"), ("orange", "1 needs
    attention")]; red wins over orange for the attention part. Empty when there are no rows."""
    levels = [r[1] for r in rows]
    out = []
    ok = levels.count("green")
    bad = [l for l in levels if l in ("orange", "red")]
    if ok:
        out.append(("green", "%d ok" % ok))
    if bad:
        out.append(("red" if "red" in bad else "orange",
                    "%d need%s attention" % (len(bad), "" if len(bad) > 1 else "s")))
    return out

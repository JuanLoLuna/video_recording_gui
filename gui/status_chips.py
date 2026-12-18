"""Small status chip for the main window's status row: a coloured dot and a short text.

Levels: "ok" (green), "warn" (orange), "bad" (red), "off" (grey: off or not applicable).
A chip is a checkable button; the main window decides what a click shows.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton

LEVEL_COLORS = {
    "ok": "#2e7d32",
    "warn": "#e65100",
    "bad": "#b71c1c",
    "off": "#9e9e9e",
}
LEVELS = tuple(LEVEL_COLORS)

_CHIP_STYLE = (
    "QPushButton { background: #f0f0f0; border: 1px solid transparent; border-radius: 10px; }"
    "QPushButton:hover { background: #e6e6e6; }"
    "QPushButton:checked { border: 1px solid #555; background: #e3e3e3; }"
)


class StatusChip(QPushButton):
    """One status: set_state(level, text). Click toggles `checked` (the selection is the owner's job)."""

    def __init__(self, key: str, parent=None) -> None:
        super().__init__(parent)
        self.key = key
        self._level = "off"
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # keep the S/E label keys going to the main window
        self.setStyleSheet(_CHIP_STYLE)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 3, 10, 3)
        row.setSpacing(6)
        self._dot = QLabel()
        self._dot.setFixedSize(9, 9)
        self._text = QLabel()
        for w in (self._dot, self._text):
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(w)
        self.set_state("off", key)

    @property
    def level(self) -> str:
        return self._level

    @property
    def chip_text(self) -> str:
        return self._text.text()

    @property
    def dot_color(self) -> str:
        return LEVEL_COLORS[self._level]

    def set_state(self, level: str, text: str) -> None:
        if level not in LEVEL_COLORS:
            raise ValueError(f"unknown chip level {level!r} (use one of {LEVELS})")
        self._level = level
        self._dot.setStyleSheet(f"background: {LEVEL_COLORS[level]}; border-radius: 4px;")
        self._text.setText(text)
        self.setProperty("level", level)
        self.setAccessibleName(f"{text} ({level})")
        # A button does not size itself from a layout inside it: set the size from the text.
        text_w = self._text.fontMetrics().horizontalAdvance(text)
        self.setFixedSize(text_w + 8 + 9 + 6 + 10 + 4, max(24, self._text.sizeHint().height() + 8))

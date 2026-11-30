"""Thin Qt widgets shared by the two satellite windows (all decisions live in status_panel_logic.py).

build(q) returns the widget classes; q is a namespace with the Qt names (QWidget, QLabel, ..., Qt, QSize,
QPainter): the laptop window passes thalamus.qt (with PyQt6 as fallback), the satellite window its PyQt6 one."""
from __future__ import annotations

import html

import status_panel_logic as sp

BUTTON_HEIGHT = 40           # Record / Preview / Settings / Cameras buttons: one row, one height
SECONDARY_BUTTON_WIDTH = 120


def build(q):
    Qt = q.Qt

    class AspectLabel(q.QLabel):
        """A picture box that always has the picture's aspect ratio (no filler bars): height = width * ratio,
        the picture is painted scaled into the whole box.  Without a picture it shows `text` in a dashed frame."""

        def __init__(self, ratio: float = 0.8):
            super().__init__()
            self._ratio, self._pm, self._scaled = ratio, None, None
            self._fixed_w = None
            self.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setWordWrap(True)
            self.setStyleSheet("border: 1px dashed #aaa; color: #777;")
            self.setMinimumWidth(160)
            sp_ = self.sizePolicy()
            sp_.setHeightForWidth(True)
            sp_.setHorizontalPolicy(q.QSizePolicy.Policy.Expanding)
            self.setSizePolicy(sp_)

        def ratio(self) -> float:
            return self._ratio

        def set_ratio(self, ratio: float) -> None:
            if abs(ratio - self._ratio) > 1e-6:
                self._ratio = ratio
                self._scaled = None
                if self._fixed_w:
                    self.fix_width(self._fixed_w)
                self.updateGeometry()

        def fix_width(self, w: int) -> None:
            """Exact size: width w, height w * ratio (the laptop window uses fixed 640 / 480 px boxes)."""
            self._fixed_w = w
            self.setFixedSize(w, max(1, round(w * self._ratio)))

        def set_picture(self, pm) -> None:
            """pm: QPixmap at any size, or None to show the placeholder text."""
            self._pm, self._scaled = pm, None
            self.setStyleSheet("" if pm is not None else "border: 1px dashed #aaa; color: #777;")
            self.update()

        def hasHeightForWidth(self):
            return True

        def heightForWidth(self, w):
            return max(1, round(w * self._ratio))

        def sizeHint(self):
            return q.QSize(480, round(480 * self._ratio))

        def minimumSizeHint(self):
            return q.QSize(160, round(160 * self._ratio))

        def paintEvent(self, event):
            if self._pm is None:
                return super().paintEvent(event)
            if self._scaled is None or self._scaled.size() != self.size():
                self._scaled = self._pm.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            p = q.QPainter(self)
            p.drawPixmap((self.width() - self._scaled.width()) // 2, (self.height() - self._scaled.height()) // 2,
                         self._scaled)
            p.end()

    class StatusPanel(q.QWidget):
        """One big overall line (coloured dot + text + optional red REC badge), then rows
        dot | label | value in three aligned columns."""

        def __init__(self):
            super().__init__()
            v = q.QVBoxLayout(self)
            v.setContentsMargins(0, 0, 0, 0)
            self.overall = q.QLabel()
            self.overall.setWordWrap(True)
            self.overall.setTextFormat(Qt.TextFormat.RichText)
            f = self.overall.font()
            f.setPointSize(17)
            self.overall.setFont(f)
            v.addWidget(self.overall)
            self.grid = q.QGridLayout()
            self.grid.setContentsMargins(4, 6, 0, 6)
            self.grid.setHorizontalSpacing(10)
            self.grid.setVerticalSpacing(5)
            self.grid.setColumnMinimumWidth(1, 120)
            self.grid.setColumnStretch(2, 1)
            v.addLayout(self.grid)
            self.cells: list = []          # [(dot, label, value)]
            self._last_rows = None
            self._last_overall = None

        def set_overall(self, level: str, text: str, badge=None) -> None:
            key = (level, text, badge)
            if key == self._last_overall:
                return
            self._last_overall = key
            s = '<span style="color:%s">●</span> %s' % (sp.COLORS[level], html.escape(text))
            if badge:
                s += '  <span style="color:%s; font-weight:bold">%s</span>' % (sp.REC_COLOR, html.escape(badge))
            self.overall.setText(s)

        def set_rows(self, rows: list) -> None:
            rows = [tuple(r) for r in rows]
            if rows == self._last_rows:
                return
            self._last_rows = rows
            while len(self.cells) < len(rows):
                i = len(self.cells)
                dot, label, value = q.QLabel("●"), q.QLabel(), q.QLabel()
                value.setWordWrap(True)
                value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                label.setStyleSheet("color: #777;")
                dot.setAlignment(Qt.AlignmentFlag.AlignTop)
                label.setAlignment(Qt.AlignmentFlag.AlignTop)
                value.setAlignment(Qt.AlignmentFlag.AlignTop)
                for col, w in enumerate((dot, label, value)):
                    self.grid.addWidget(w, i, col)
                self.cells.append((dot, label, value))
            for i, (dot, label, value) in enumerate(self.cells):
                show = i < len(rows)
                for w in (dot, label, value):
                    w.setVisible(show)
                if show:
                    lab, level, text = rows[i]
                    dot.setStyleSheet("color: %s;" % sp.COLORS[level])
                    label.setText(lab)
                    value.setText(text)

    class DetailsSection(q.QWidget):
        """A checkable "Details ▸/▾" button; open shows the lines in small monospace text.  on_toggle(bool) is
        called when the user opens or closes it."""

        def __init__(self, open_: bool, on_toggle=None):
            super().__init__()
            self._on_toggle, self._n = on_toggle, 0
            v = q.QVBoxLayout(self)
            v.setContentsMargins(0, 0, 0, 0)
            self.button = q.QToolButton()
            self.button.setCheckable(True)
            self.button.setChecked(bool(open_))
            self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            self.button.setAutoRaise(True)
            self.body = q.QLabel()
            self.body.setWordWrap(True)
            self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.body.setStyleSheet("font-family: monospace; font-size: 11px; padding: 4px 6px; "
                                    "border: 1px solid #ccc; border-radius: 3px;")
            self.body.setVisible(bool(open_))
            v.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft)
            v.addWidget(self.body)
            self.button.toggled.connect(self._toggled)
            self._retitle()

        def is_open(self) -> bool:
            return self.button.isChecked()

        def set_lines(self, lines: list) -> None:
            text = "\n".join(lines) if lines else "nothing to report"
            if text != self.body.text():
                self.body.setText(text)
            if len(lines) != self._n:
                self._n = len(lines)
                self._retitle()

        def _retitle(self) -> None:
            self.button.setText(sp.details_title(self.button.isChecked(), self._n))

        def _toggled(self, on: bool) -> None:
            self.body.setVisible(on)
            self._retitle()
            if self._on_toggle:
                self._on_toggle(on)

    return type("Widgets", (), {"AspectLabel": AspectLabel, "StatusPanel": StatusPanel,
                                "DetailsSection": DetailsSection})

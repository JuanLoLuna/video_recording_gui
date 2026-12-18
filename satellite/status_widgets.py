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
            if self._pm is None or pm is None:     # only on a change: restyling for every picture is costly at 30/s
                self.setStyleSheet("" if pm is not None else "border: 1px dashed #aaa; color: #777;")
            self._pm, self._scaled = pm, None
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
            dw, dh = self.width() - self._pm.width(), self.height() - self._pm.height()
            if 0 <= dw <= 2 and 0 <= dh <= 2:      # made for this size (rounding apart): drawn as it is, sharp and cheap
                self._scaled = self._pm
            elif self._scaled is None or self._scaled.size() != self.size():
                self._scaled = self._pm.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            p = q.QPainter(self)
            p.drawPixmap((self.width() - self._scaled.width()) // 2, (self.height() - self._scaled.height()) // 2,
                         self._scaled)
            p.end()

    class Card(q.QFrame):
        """A rounded, lightly shaded panel with a header row (arrow, bold title, summary on the right); a click
        anywhere on the header opens or closes the body.  on_toggle(bool) is called on a user click."""

        def __init__(self, title: str, open_: bool, on_toggle=None):
            super().__init__()
            self._on_toggle = on_toggle
            self.setObjectName("card")
            self.setStyleSheet("QFrame#card { background: #f7f7f8; border: 1px solid #dcdce0; border-radius: 8px; }"
                               "QFrame#card QLabel, QFrame#card QToolButton { background: transparent; border: none; }")
            v = q.QVBoxLayout(self)
            v.setContentsMargins(10, 4, 10, 6)
            v.setSpacing(2)
            head = q.QWidget()
            hl = q.QHBoxLayout(head)
            hl.setContentsMargins(0, 0, 0, 0)
            self.arrow = q.QToolButton()
            self.arrow.setCheckable(True)
            self.arrow.setChecked(bool(open_))
            self.arrow.setAutoRaise(True)
            self.arrow.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            self.arrow.setText(title)
            f = self.arrow.font()
            f.setBold(True)
            self.arrow.setFont(f)
            self.arrow.setCursor(Qt.CursorShape.PointingHandCursor)
            self.summary = q.QLabel()
            self.summary.setTextFormat(Qt.TextFormat.RichText)
            self.summary.setStyleSheet("color: #666;")
            hl.addWidget(self.arrow)
            hl.addStretch(1)
            hl.addWidget(self.summary)
            head.setCursor(Qt.CursorShape.PointingHandCursor)
            head.mousePressEvent = lambda e: self.arrow.toggle()
            self.summary.mousePressEvent = lambda e: self.arrow.toggle()
            v.addWidget(head)
            self.body = q.QWidget()
            self.body_layout = q.QVBoxLayout(self.body)
            self.body_layout.setContentsMargins(0, 4, 0, 0)
            v.addWidget(self.body)
            self.arrow.toggled.connect(self._toggled)
            self._apply(bool(open_))

        def is_open(self) -> bool:
            return self.arrow.isChecked()

        def set_summary(self, html_text: str) -> None:
            if html_text != self.summary.text():
                self.summary.setText(html_text)

        def _apply(self, on: bool) -> None:
            self.arrow.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
            self.body.setVisible(on)

        def _toggled(self, on: bool) -> None:
            self._apply(on)
            if self._on_toggle:
                self._on_toggle(on)

    class StatusPanel(q.QWidget):
        """Top: one big overall line (coloured dot + text) with the red REC badge right-aligned.  Below it a
        collapsible "Indicators ▸ · n ok" box with the rows (dot | label | value) in two columns.
        on_toggle(bool) is called when the user opens or closes the box."""

        def __init__(self, open_: bool = False, on_toggle=None):
            super().__init__()
            v = q.QVBoxLayout(self)
            v.setContentsMargins(0, 0, 0, 0)
            top = q.QHBoxLayout()
            self.overall = q.QLabel()
            self.overall.setWordWrap(True)
            self.overall.setTextFormat(Qt.TextFormat.RichText)
            self.badge = q.QLabel()
            self.badge.setTextFormat(Qt.TextFormat.RichText)
            self.badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            for w in (self.overall, self.badge):
                f = w.font()
                f.setPointSize(17)
                w.setFont(f)
            self.badge.setVisible(False)
            top.addWidget(self.overall, 1)
            top.addWidget(self.badge, 0)
            v.addLayout(top)
            self.card = Card("Indicators", open_, on_toggle)
            self.box = q.QWidget()
            self.grid = q.QGridLayout(self.box)
            self.grid.setContentsMargins(2, 0, 0, 2)
            self.grid.setHorizontalSpacing(8)
            self.grid.setVerticalSpacing(4)
            self.grid.setColumnStretch(2, 1)
            self.grid.setColumnStretch(6, 1)
            self.grid.setColumnMinimumWidth(3, 24)
            self.card.body_layout.addWidget(self.box)
            v.addSpacing(4)
            v.addWidget(self.card)
            self.cells: list = []          # [(dot, label, value)]
            self._placed = -1
            self._last_rows = None
            self._last_overall = None
            self._retitle()

        def is_open(self) -> bool:
            return self.card.is_open()

        def set_overall(self, level: str, text: str, badge=None) -> None:
            key = (level, text, badge)
            if key == self._last_overall:
                return
            self._last_overall = key
            self.overall.setText('<span style="color:%s">●</span> %s' % (sp.COLORS[level], html.escape(text)))
            self.badge.setVisible(bool(badge))
            if badge:
                self.badge.setText('<span style="color:%s; font-weight:bold">%s</span>'
                                   % (sp.REC_COLOR, html.escape(badge)))

        def set_rows(self, rows: list) -> None:
            rows = [tuple(r) for r in rows]
            if rows == self._last_rows:
                return
            self._last_rows = rows
            while len(self.cells) < len(rows):
                dot, label, value = q.QLabel("●"), q.QLabel(), q.QLabel()
                value.setWordWrap(False)          # one line per indicator: the window widens instead
                value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                label.setStyleSheet("color: #777;")
                for w in (dot, label, value):
                    w.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
                self.cells.append((dot, label, value))
            if self._placed != len(rows):      # re-place in two columns when the number of rows changes
                self._placed = len(rows)
                for cell in self.cells:
                    for w in cell:
                        self.grid.removeWidget(w)
                for (r, b), cell in zip(sp.two_column_cells(len(rows)), self.cells):
                    for col, w in enumerate(cell):
                        self.grid.addWidget(w, r, b * 4 + col)
            for i, (dot, label, value) in enumerate(self.cells):
                show = i < len(rows)
                for w in (dot, label, value):
                    w.setVisible(show)
                if show:
                    lab, level, text = rows[i]
                    dot.setStyleSheet("color: %s;" % sp.COLORS[level])
                    label.setText(lab)
                    value.setText(text)
            self._retitle()

        def _retitle(self) -> None:
            parts = ['<span style="color:%s">●</span> %s' % (sp.COLORS[level], html.escape(text))
                     for level, text in sp.indicators_summary(self._last_rows or [])]
            self.card.set_summary("&nbsp;&nbsp;".join(parts))

    class DetailsSection(Card):
        """The Details card at the bottom: log/detail lines in small monospace text, the line count on the right."""

        def __init__(self, open_: bool, on_toggle=None):
            super().__init__("Details", open_, on_toggle)
            self._n = -1
            self.text = q.QLabel()
            self.text.setWordWrap(True)
            self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.text.setStyleSheet("font-family: monospace; font-size: 11px; color: #333;")
            self.body_layout.addWidget(self.text)

        def set_lines(self, lines: list) -> None:
            text = "\n".join(lines) if lines else "nothing to report"
            if text != self.text.text():
                self.text.setText(text)
            if len(lines) != self._n:
                self._n = len(lines)
                self.set_summary("%d message%s" % (self._n, "" if self._n == 1 else "s") if self._n else "nothing to report")

    return type("Widgets", (), {"AspectLabel": AspectLabel, "StatusPanel": StatusPanel,
                                "DetailsSection": DetailsSection, "Card": Card})

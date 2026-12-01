"""The Settings window of the main recorder: a non-modal dialog with tabs.

It only hosts widgets that MainWindow creates (add them with `add_row` / `add_layout`);
all of their logic stays in MainWindow. While recording the tab pages are disabled
(the page containers, not each child, so each child's own enabled state comes back
unchanged when recording stops) and a note says so.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QLabel, QTabWidget, QVBoxLayout, QWidget

TAB_TITLES = (
    ("recording", "Recording"),
    ("audio", "Audio"),
    ("heartbeat", "Heartbeat"),
    ("power", "Power"),
)


class SettingsDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setModal(False)
        outer = QVBoxLayout(self)
        self.read_only_note = QLabel("Read-only while recording")
        self.read_only_note.setStyleSheet(
            "QLabel { color: #b71c1c; background: #ffebee; border: 1px solid #b71c1c;"
            " border-radius: 4px; padding: 4px 8px; font-weight: 600; }"
        )
        self.read_only_note.setVisible(False)
        outer.addWidget(self.read_only_note)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, stretch=1)
        self.pages: dict[str, QWidget] = {}
        self._page_layouts: dict[str, QVBoxLayout] = {}
        for key, title in TAB_TITLES:
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setAlignment(Qt.AlignmentFlag.AlignTop)
            self.tabs.addTab(page, title)
            self.pages[key] = page
            self._page_layouts[key] = layout
        self.resize(640, 460)

    def add_row(self, tab: str, widget: QWidget) -> None:
        self._page_layouts[tab].addWidget(widget)

    def add_layout(self, tab: str, layout) -> None:
        self._page_layouts[tab].addLayout(layout)

    def tab_of(self, widget: QWidget) -> str | None:
        """The tab key whose page contains `widget` (None if it is not hosted here)."""
        for key, page in self.pages.items():
            if widget is page or page.isAncestorOf(widget):
                return key
        return None

    def set_read_only(self, read_only: bool) -> None:
        for page in self.pages.values():
            page.setEnabled(not read_only)
        self.read_only_note.setVisible(read_only)

    def show_raised(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()

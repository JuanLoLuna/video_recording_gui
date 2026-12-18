"""Tests must never read or write the real ~/.sleeve/video_gui_settings.json."""
import pytest


@pytest.fixture(autouse=True)
def _isolated_gui_settings_file(tmp_path, monkeypatch):
    import backend.gui_settings as gui_settings

    monkeypatch.setattr(gui_settings, "DEFAULT_SETTINGS_PATH", tmp_path / "video_gui_settings.json")

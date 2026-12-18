"""Text checks of the laptop desktop-shortcut files (they only run on Windows)."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUI_BAT = ROOT / "scripts" / "launch_gui.bat"
WIN_BAT = ROOT / "satellite" / "launch_satellite_window.bat"
PS1 = ROOT / "scripts" / "laptop_shortcuts.ps1"
ALL = [GUI_BAT, WIN_BAT, PS1]


class LaptopShortcutsTest(unittest.TestCase):
    def test_crlf_and_ascii(self):
        for p in ALL:
            data = p.read_bytes()
            data.decode("ascii")
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), p.name)

    def test_no_hard_coded_repo_path(self):
        for p in ALL:
            text = p.read_text().lower()
            self.assertNotIn("bbqs", text, p.name)
            self.assertNotIn("repositories", text, p.name)

    def test_gui_bat(self):
        text = GUI_BAT.read_text()
        self.assertIn("video_recording_gui", text)
        self.assertIn("VIDEO_GUI_PYTHON", text)
        self.assertIn("-m gui.main", text)
        self.assertTrue((ROOT / "gui" / "main.py").is_file())
        self.assertIn("PySide6", text)

    def test_window_bat(self):
        text = WIN_BAT.read_text()
        self.assertIn("thalamus", text)
        self.assertIn("THALAMUS_PYTHON", text)
        self.assertIn("satellite\\satellite_window.py", text)
        self.assertTrue((ROOT / "satellite" / "satellite_window.py").is_file())
        self.assertIn("PyQt6", text)

    def test_check_option_and_failure_pause(self):
        for p in (GUI_BAT, WIN_BAT):
            text = p.read_text()
            self.assertIn("--check", text, p.name)
            self.assertIn("pause", text, p.name)
            self.assertIn("exit /b 1", text, p.name)

    def test_ps1_uses_both_bats(self):
        text = PS1.read_text()
        for name in ("launch_gui.bat", "launch_satellite_window.bat",
                     "Video recording", "Satellite cameras", "-Force", "-Remove", "-DryRun", "-Desktop"):
            self.assertIn(name, text)

    @unittest.skipUnless(shutil.which("pwsh"), "pwsh not installed")
    def test_ps1_parses(self):
        cmd = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
               "$env:PS1_FILE,[ref]$null,[ref]$e);if($e){$e|%{$_.Message};exit 1}")
        r = subprocess.run(["pwsh", "-NoProfile", "-Command", cmd], capture_output=True,
                           text=True, env={**os.environ, "PS1_FILE": str(PS1)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

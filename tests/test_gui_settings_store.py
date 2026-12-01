"""backend/gui_settings.py: saved Settings > Recording values and their precedence against environment variables."""
import json
import os
import tempfile
import unittest
from pathlib import Path

import backend.gui_settings as gs
from backend.camera_registry import CAMERA_SERIALS_ENV, parse_serials_env
from backend.disk_guard import PLANNED_HOURS_ENV, resolve_planned_hours
from backend.gui_settings import (
    ENV_BY_FIELD,
    GuiSettings,
    effective_env,
    env_overrides,
    load_gui_settings,
    save_gui_settings,
    validate_serials,
)
from backend.recording_paths import OUTPUT_DIR_ENV, resolve_output_dir
from backend.segment_policy import SEGMENT_SECONDS_ENV, resolve_segment_seconds

FULL = GuiSettings(output_dir="/data/rec", segment_seconds=120.0, planned_hours=8.0,
                   camera_serials="26134271, 23227865")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "sub" / "video_gui_settings.json"

    def test_round_trip_and_atomic_write(self):
        save_gui_settings(FULL, self.path)
        self.assertEqual(load_gui_settings(self.path), FULL)
        self.assertEqual(sorted(os.listdir(self.path.parent)), ["video_gui_settings.json"])  # no tmp left over
        save_gui_settings(GuiSettings(), self.path)
        self.assertEqual(load_gui_settings(self.path), GuiSettings())

    def test_missing_or_invalid_file_gives_defaults(self):
        self.assertEqual(load_gui_settings(self.path), GuiSettings())
        self.path.parent.mkdir(parents=True)
        for text in ("", "not json", "[1, 2]", "null", "\x00\x01"):
            self.path.write_text(text)
            self.assertEqual(load_gui_settings(self.path), GuiSettings(), repr(text))

    def test_invalid_fields_fall_back_one_by_one(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps({
            "output_dir": 5, "segment_seconds": -3, "planned_hours": "abc", "camera_serials": "26134271;x"}))
        self.assertEqual(load_gui_settings(self.path), GuiSettings())
        self.path.write_text(json.dumps({"output_dir": "/x", "segment_seconds": "60", "planned_hours": True,
                                         "camera_serials": "1,2"}))
        self.assertEqual(load_gui_settings(self.path),
                         GuiSettings(output_dir="/x", segment_seconds=60.0, camera_serials="1,2"))

    def test_default_path_is_read_at_call_time(self):
        original = gs.DEFAULT_SETTINGS_PATH
        gs.DEFAULT_SETTINGS_PATH = self.path
        try:
            save_gui_settings(FULL)
            self.assertEqual(load_gui_settings(), FULL)
            self.assertTrue(self.path.exists())
        finally:
            gs.DEFAULT_SETTINGS_PATH = original

    def test_validate_serials(self):
        for ok in ("", "26134271", "26134271, 23227865", "1,2 3"):
            self.assertTrue(validate_serials(ok), ok)
        for bad in ("abc", "26134271;2", "12-3", "cam1"):
            self.assertFalse(validate_serials(bad), bad)


class EffectiveEnvTests(unittest.TestCase):
    def test_saved_values_reach_every_resolver(self):
        env = effective_env(FULL, environ={})
        self.assertEqual(resolve_segment_seconds(env=env), 120.0)
        self.assertEqual(resolve_planned_hours(env=env), 8.0)
        self.assertEqual(parse_serials_env(env), ["26134271", "23227865"])
        self.assertEqual(resolve_output_dir(env=env, create=False), Path("/data/rec"))

    def test_empty_settings_leave_the_environment_alone(self):
        self.assertEqual(effective_env(GuiSettings(), environ={"A": "b"}), {"A": "b"})
        self.assertEqual(resolve_segment_seconds(env=effective_env(GuiSettings(), environ={})), 900.0)

    def test_real_environment_wins(self):
        real = {SEGMENT_SECONDS_ENV: "20", PLANNED_HOURS_ENV: "240", CAMERA_SERIALS_ENV: "5",
                OUTPUT_DIR_ENV: "/env/out", "OTHER": "x"}
        env = effective_env(FULL, environ=real)
        self.assertEqual(env, real)
        self.assertEqual(resolve_segment_seconds(env=env), 20.0)
        # only the variables that are set win; the others come from the saved values
        env = effective_env(FULL, environ={SEGMENT_SECONDS_ENV: "20"})
        self.assertEqual(resolve_segment_seconds(env=env), 20.0)
        self.assertEqual(resolve_planned_hours(env=env), 8.0)
        self.assertEqual(env[OUTPUT_DIR_ENV], "/data/rec")

    def test_blank_environment_variable_does_not_win(self):
        env = effective_env(FULL, environ={SEGMENT_SECONDS_ENV: "  "})
        self.assertEqual(resolve_segment_seconds(env=env), 120.0)

    def test_does_not_modify_the_given_environment(self):
        real = {}
        effective_env(FULL, environ=real)
        self.assertEqual(real, {})

    def test_env_overrides_names_the_variables_set_by_the_environment(self):
        self.assertEqual(env_overrides({}), set())
        self.assertEqual(env_overrides({SEGMENT_SECONDS_ENV: "1", CAMERA_SERIALS_ENV: " ", "X": "y"}),
                         {SEGMENT_SECONDS_ENV})
        self.assertEqual(env_overrides({v: "1" for v in ENV_BY_FIELD.values()}), set(ENV_BY_FIELD.values()))


if __name__ == "__main__":
    unittest.main()

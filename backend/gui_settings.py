"""Settings of the main recorder that used to be environment variables only (Qt-free).

Saved as JSON in ~/.sleeve/video_gui_settings.json: output folder, segment length, planned
hours, camera serials. An environment variable that the operator set always wins over the
saved value (`effective_env` / `env_overrides`); the resolvers (resolve_segment_seconds,
resolve_planned_hours, parse_serials_env, resolve_output_dir) are handed `effective_env(...)`.
Tests: tests/test_gui_settings_store.py.
"""
from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Optional

from backend.camera_registry import CAMERA_SERIALS_ENV
from backend.disk_guard import PLANNED_HOURS_ENV
from backend.recording_paths import OUTPUT_DIR_ENV
from backend.segment_policy import SEGMENT_SECONDS_ENV

DEFAULT_SETTINGS_PATH = Path.home() / ".sleeve" / "video_gui_settings.json"

# settings field -> environment variable that overrides it
ENV_BY_FIELD = {
    "output_dir": OUTPUT_DIR_ENV,
    "segment_seconds": SEGMENT_SECONDS_ENV,
    "planned_hours": PLANNED_HOURS_ENV,
    "camera_serials": CAMERA_SERIALS_ENV,
}

_SERIALS_OK_RE = re.compile(r"^[0-9, ]*$")


@dataclass
class GuiSettings:
    output_dir: str = ""                      # "" = not chosen (env var, then the working folder)
    segment_seconds: Optional[float] = None   # None = default (900 s)
    planned_hours: Optional[float] = None     # None = no planned-hours check
    camera_serials: str = ""                  # "" = all connected cameras, lowest serial first


def validate_serials(text: str) -> bool:
    """True for digits, commas and spaces only (an empty text is fine: all cameras)."""
    return bool(_SERIALS_OK_RE.match(text or ""))


def _positive_or_none(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def _path(path) -> Path:
    return Path(path) if path else Path(DEFAULT_SETTINGS_PATH)  # module default read at call time


def load_gui_settings(path=None) -> GuiSettings:
    """Saved settings; a missing, unreadable or invalid file (or field) gives the defaults. Never raises."""
    try:
        d = json.loads(_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GuiSettings()
    if not isinstance(d, dict):
        return GuiSettings()
    out_dir = d.get("output_dir")
    serials = d.get("camera_serials")
    serials = serials if isinstance(serials, str) and validate_serials(serials) else ""
    return GuiSettings(
        output_dir=out_dir if isinstance(out_dir, str) else "",
        segment_seconds=_positive_or_none(d.get("segment_seconds")),
        planned_hours=_positive_or_none(d.get("planned_hours")),
        camera_serials=serials.strip(),
    )


def save_gui_settings(s: GuiSettings, path=None) -> None:
    """Write the settings atomically (temporary file, then replace)."""
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(asdict(s), indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def _env_text(field: str, value) -> str:
    if field in ("segment_seconds", "planned_hours"):
        return "%g" % value if value is not None else ""
    return (value or "").strip()


def env_overrides(environ: Optional[Mapping[str, str]] = None) -> set[str]:
    """Names of the four environment variables the real environment sets (non-blank)."""
    env = os.environ if environ is None else environ
    return {name for name in ENV_BY_FIELD.values() if (env.get(name) or "").strip()}


def effective_env(settings: GuiSettings, environ: Optional[Mapping[str, str]] = None) -> dict:
    """The mapping to hand to the resolvers: the real environment, plus each saved value whose
    variable the real environment does not set (the operator's environment variable wins)."""
    env = dict(os.environ if environ is None else environ)
    overridden = env_overrides(env)
    for field, name in ENV_BY_FIELD.items():
        text = _env_text(field, getattr(settings, field))
        if text and name not in overridden:
            env[name] = text
    return env

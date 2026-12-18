import os
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

# Allow direct script execution via `python gui/main.py` by exposing the repo root.
if __package__ in (None, ""):
    repo_root = Path(__file__).resolve().parents[1]
    repo_root_str = str(repo_root)
    if repo_root_str not in sys.path:
        sys.path.insert(0, repo_root_str)

import cv2
from PySide6.QtWidgets import (
    QApplication,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QPushButton,
    QLabel,
    QComboBox,
    QCheckBox,
    QProgressBar,
    QScrollArea,
    QSlider,
    QDoubleSpinBox,
    QLineEdit,
    QFrame,
    QMessageBox,
    QFileDialog,
    QGroupBox,
    QSpinBox,
    QFormLayout,
)
from PySide6.QtCore import QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from enum import Enum, auto
from datetime import datetime

from backend.audio_control import (
    MicLevelPreview,
    SessionAudioRecorder,
    list_audio_input_devices,
    list_audio_output_devices,
)
from backend.camera_control import (
    EXPOSURE_AUTO_LOCK_MIN_FPS,
    CameraController,
    enumerate_cameras,
)
from backend.camera_group import CameraGroup, CameraSlot
from backend.camera_registry import (
    format_camera_summary,
    intersect_ranges,
    parse_serials_env,
    select_cameras,
)
from backend.preview_diagnostics import (
    AsyncDiagnosticsCsvLogger,
    PreviewDiagnosticsAccumulator,
)
from backend.power_status import assess_power_safety, read_power_status
from backend.heartbeat_process import (
    HeartbeatController,
    HeartbeatError,
    HeartbeatSettings,
    read_header as read_heartbeat_header,
    validate as validate_heartbeat_settings,
)
from backend.clock_server_status import (
    ClockServerStatus,
    client_count as clock_client_count,
    default_script_path as default_clock_script_path,
    run_status as run_clock_server_status,
)
from backend.heartbeat_log import HeartbeatLogReader
from backend.heartbeat_status import (
    error_first_line as heartbeat_error_first_line,
    load_clock_script_path,
    save_clock_script_path,
    load_settings as load_heartbeat_settings,
    save_settings as save_heartbeat_settings,
    settings_from_fields as heartbeat_settings_from_fields,
    status_for as heartbeat_status_for,
    stop_summary as heartbeat_stop_summary,
)
from backend.power_policy import PowerPolicyState, next_power_action
from backend.recording_warnings import RecordingWarningTracker, format_duration_s
from backend.recording_paths import SessionPaths, resolve_output_dir
from backend.gui_settings import (
    ENV_BY_FIELD,
    GuiSettings,
    effective_env,
    env_overrides,
    load_gui_settings,
    save_gui_settings,
    validate_serials,
)
from backend.segment_policy import DEFAULT_SEGMENT_SECONDS, resolve_segment_seconds
from backend.disk_guard import (
    assess_disk,
    estimate_bytes_per_hour,
    resolve_planned_hours,
    sample_disk_usage,
)
from backend.power_keepalive import (
    KeepAwakeRequest,
    KeepAwakeState,
    apply_keep_awake,
    assess_keepalive,
    release_keep_awake,
)

from backend.compression_policy import describe_policy, suggested_compression
from backend import auto_setup
from backend import calibration as cal_core
from backend.camera_defaults import DEFAULT_EXPOSURE_US
from backend.calibration_store import (
    CalibrationStore,
    assess_camera,
    assess_session,
    default_calibration_dir,
    failed_snapshot,
    session_snapshot,
    write_session_snapshot,
)
from backend.reference_monitor import (
    CHECK_INTERVAL_S as REFERENCE_CHECK_INTERVAL_S,
    MoveHysteresis,
    measure_references,
    targets_from,
)
from backend.sustained import SustainedCondition
from gui.calibration_status import CalibrationStatusBar
from gui.calibration_window import CalibrationWindow
from gui.camera_preview import CameraPreviewTile, frame_to_qimage
from gui.settings_dialog import SettingsDialog
from gui.status_chips import StatusChip


# The "Compress recordings (MJPEG)" checkbox is pre-selected by
# backend/compression_policy.py (one camera: MJPEG up to 30 fps; several cameras:
# uncompressed until MJPEG is validated for them). A suggestion, never a limit.

# append_queue_depth at/above which the live compression warning fires
# (see _sample_preview_diagnostics). Chosen over an append_ms-percentile
# threshold after a real 30fps/MJPEG test: append_ms_p95 sat right at the
# frame period (even briefly over it) for the whole session -- inflated
# by OS timer-tick granularity (~15.6ms quantization observed on Windows)
# -- while append_queue_depth stayed at 0 throughout and not one frame
# was actually dropped. Queue depth is ground truth for whether the
# writer is actually falling behind capture; a latency percentile is
# only a noisy proxy for that, and a deep buffer easily absorbs
# occasional spikes p95 would flag anyway.
COMPRESSION_QUEUE_DEPTH_WARNING = 5

# EXPOSURE_AUTO_LOCK_MIN_FPS (imported from backend.camera_control) is the fps at or
# above which "Exposure mode" is force-set to Off and locked rather than left as
# a free choice; see the comment there for why.

# A writer backlog (of this many frames for any codec, or COMPRESSION_QUEUE_DEPTH_
# WARNING for MJPEG) must HOLD for this long to count. Deliberately NOT a one-
# sample threshold: a USB device plugged into the shared dock stalled the SSD for
# ~5 s on the rig (queue peaked at 150, drained by itself, nothing lost), and
# "MJPEG is falling behind, turn off compression" would have been false advice.
WRITER_BACKLOG_FRAMES = 30
WRITER_BACKLOG_SECONDS = 10.0

EXPERIMENT_LABELS = {
    "Long Term ADLs": [
        (1, "Pick up coins from purses"),
        (2, "Pick up wooden blocks"),
        (3, "Pick up nuts and put in bolts"),
        (4, "Unscrew lid of jars"),
        (5, "Cut play-doh"),
        (6, "Writing"),
        (7, "Pick up telephone and put in ear"),
        (8, "Pour water from pure pack"),
        (9, "Pour water from jug"),
        (10, "Pour water from cup"),
        (11, "Typing on smartphone"),
        (12, "Scrolling on smartphone"),
        (13, "Typing on keyboard"),
        (14, "Start sensors recording"),
        (15, "Dynamometer hand grip baseline"),
        (16, "Dynamometer hand grip active"),
    ],
    "OCD Sleeve": [
        (101, "Symptom provocation"),
        (102, "Relax"),
        (103, "Compulsion"),
        (104, "Control"),
    ],
}

APP_TITLE = "SmartSleeve Recorder"
RECORD_START_TEXT = "● Start recording"
RECORD_STOP_TEXT = "■ Stop recording"
ADJUST_PANEL_WIDTH = 280
# The status chips, left to right: (key, title).
CHIP_ORDER = (
    ("cameras", "Cameras"),
    ("microphone", "Microphone"),
    ("heartbeat", "Heartbeat"),
    ("clock", "Clock server"),
    ("disk", "Disk"),
    ("power", "Power"),
    ("pose", "3D pose"),
)
_LEVEL_FROM_COLOR = {"green": "ok", "orange": "warn", "red": "bad", "grey": "off"}


@dataclass
class _SlotRuntime:
    """GUI-side state for one camera: its tile, diagnostics accumulator and CSV logger."""

    tile: CameraPreviewTile
    diagnostics: PreviewDiagnosticsAccumulator
    logger: AsyncDiagnosticsCsvLogger
    last_seq: int | None = None
    # Writer-queue conditions that only count once they have held for a while.
    backlog: SustainedCondition = field(
        default_factory=lambda: SustainedCondition(WRITER_BACKLOG_SECONDS)
    )
    mjpeg_behind: SustainedCondition = field(
        default_factory=lambda: SustainedCondition(WRITER_BACKLOG_SECONDS)
    )


class AppState(Enum):
    IDLE = auto()
    CAMERA_DETECTED = auto()
    PREVIEWING = auto()
    RECORDING = auto()

def detect_camera():
    """
    Try to find the first available camera (index 0–4).
    Print basic info to the terminal.
    Returns True if a camera is found, False otherwise.
    """
    print("=== Detecting camera ===")
    for index in range(5):
        cap = cv2.VideoCapture(index)
        if cap.isOpened():
            width = cap.get(cv2.CAP_PROP_FRAME_WIDTH)
            height = cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
            fps = cap.get(cv2.CAP_PROP_FPS)

            print(f"Found camera at index {index}")
            print(f"  Resolution: {int(width)} x {int(height)}")
            print(f"  FPS (reported): {fps:.2f}")

            cap.release()
            print("=== Detection done ===\n")
            return True

        cap.release()

    print("No suitable camera found.")
    print("=== Detection done ===\n")
    return False


class MainWindow(QWidget):
    # The Disk chip re-reads the free space of the output folder at most this often.
    DISK_REFRESH_INTERVAL_S = 30.0

    def __init__(self, settings_path=None):
        super().__init__()

        # Settings > Recording values that used to be environment variables only. They are kept in
        # ~/.sleeve/video_gui_settings.json (settings_path: another file, for tests); an environment
        # variable set by the operator still wins (backend/gui_settings.py).
        self._gui_settings_path = settings_path
        self._gui_settings: GuiSettings = load_gui_settings(settings_path)
        self._disk_state: tuple[str, str] = ("off", "Disk: checking…")
        self._disk_detail_text = ""
        self._disk_checked_at: float | None = None

        self.setWindowTitle(APP_TITLE)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.resize(1200, 680)

        # Layout, top to bottom: title row, status chips (+ details), action bar,
        # recording warning, main area (previews + "Adjust image" side panel), bottom bar.
        # Settings live in their own non-modal window (gui/settings_dialog.py).
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 8)
        layout.setSpacing(6)

        self.settings_dialog = SettingsDialog(self)

        # --- Title row: name and the "recording" badge (shown while recording) ---
        title_row = QHBoxLayout()
        self.title_label = QLabel(APP_TITLE)
        self.title_label.setStyleSheet("font-weight: 600; font-size: 14px;")
        title_row.addWidget(self.title_label)
        title_row.addStretch(1)
        self.rec_indicator_label = QLabel("● REC 00:00:00")
        self.rec_indicator_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.rec_indicator_label.setStyleSheet(self._rec_badge_style("#c62828"))
        self.rec_indicator_label.setVisible(False)
        title_row.addWidget(self.rec_indicator_label)
        layout.addLayout(title_row)
        self._rec_blink_on = True
        self._rec_started_at: float | None = None
        self._rec_session_paths: SessionPaths | None = None
        self.rec_blink_timer = QTimer(self)
        self.rec_blink_timer.setInterval(500)
        self.rec_blink_timer.timeout.connect(self._toggle_rec_blink)

        # --- Status chips: one per topic; a click shows that topic's detail widget below ---
        self.status_chips: dict[str, StatusChip] = {}
        self._chip_selected: str | None = None
        self._chip_auto_shown: set[str] = set()
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        for key, title in CHIP_ORDER:
            chip = StatusChip(key)
            chip.set_state("off", title)
            chip.clicked.connect(lambda _checked=False, k=key: self._on_chip_clicked(k))
            self.status_chips[key] = chip
            chip_row.addWidget(chip)
        chip_row.addStretch(1)
        layout.addLayout(chip_row)

        # Details area right under the chips: the existing detail widgets, one shown at a time.
        self.chip_details_frame = QFrame()
        self.chip_details_frame.setObjectName("chipDetailsFrame")
        details_layout = QVBoxLayout(self.chip_details_frame)
        details_layout.setContentsMargins(0, 0, 0, 0)
        details_layout.setSpacing(0)
        self.chip_details_frame.setVisible(False)
        layout.addWidget(self.chip_details_frame)

        self.status_label = QLabel("Press the button to detect a camera.")
        self.status_label.setWordWrap(True)

        # --- Recording power safety (detail of the Power chip; always up to date, also while recording) ---
        self.power_status_frame = QFrame()
        self.power_status_frame.setObjectName("powerStatusFrame")
        power_status_layout = QHBoxLayout(self.power_status_frame)
        power_status_layout.setContentsMargins(8, 5, 8, 5)
        self.power_status_label = QLabel("Power safety: checking…")
        self.power_status_label.setWordWrap(True)
        power_status_layout.addWidget(self.power_status_label, stretch=1)
        self.open_power_settings_button = QPushButton("Open Power Settings")
        self.open_power_settings_button.clicked.connect(self._open_power_settings)
        self.open_power_settings_button.setVisible(sys.platform.startswith("win"))
        power_status_layout.addWidget(self.open_power_settings_button)
        self._power_level = "off"
        # Detail of the Disk chip: folder, free space, estimated hours left, planned hours.
        self.disk_detail_label = QLabel("Disk: checking…")
        self.disk_detail_label.setObjectName("diskDetailLabel")
        self.disk_detail_label.setWordWrap(True)
        self.disk_detail_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.disk_detail_label.setStyleSheet(
            "QLabel#diskDetailLabel { background: #f0f0f0; border: 1px solid #bbb;"
            " border-radius: 4px; padding: 5px 8px; }"
        )
        # Heartbeat and clock-server strips (details of the Heartbeat / Clock server chips).
        self._heartbeat_level = "off"
        self._clock_level = "off"
        self._clock_clients = None  # devices connected to the clock server (None: unknown)
        self._preview_health_level = "ok"
        self._build_heartbeat_strip(details_layout)

        # --- Action bar ---
        action_bar = QHBoxLayout()
        action_bar.setSpacing(6)
        self.detect_button = QPushButton("Detect cameras")
        self.detect_button.clicked.connect(self.on_detect_clicked)
        self.preview_button = QPushButton("Start preview")
        self.preview_button.clicked.connect(self.on_preview_clicked)
        self.record_button = QPushButton(RECORD_START_TEXT)
        self.record_button.clicked.connect(self.on_record_clicked)
        for b in (self.detect_button, self.preview_button, self.record_button, self.heartbeat_button):
            action_bar.addWidget(b)
        self.recording_info_label = QLabel("")
        self.recording_info_label.setStyleSheet("color: #555;")
        action_bar.addWidget(self.recording_info_label)
        action_bar.addStretch(1)
        self.adjust_image_button = QPushButton("Adjust image")
        self.adjust_image_button.setCheckable(True)
        self.adjust_image_button.clicked.connect(self._on_adjust_image_clicked)
        self.calibrate_action_button = QPushButton("Calibrate…")
        self.calibrate_action_button.setToolTip(
            "Calibrate a camera, or set up the cameras for 3D for this session")
        self.calibrate_action_button.setEnabled(False)
        self.calibrate_action_button.clicked.connect(self._open_calibration_window)
        self.settings_button = QPushButton("Settings…")
        self.settings_button.clicked.connect(self.settings_dialog.show_raised)
        for b in (self.adjust_image_button, self.calibrate_action_button, self.settings_button):
            action_bar.addWidget(b)
        layout.addLayout(action_bar)
        # The transient status line, on its own line right under the action bar.
        layout.addWidget(self.status_label)

        # --- Recording integrity warning (dismissible; reappears on new issues) ---
        self.recording_warning_frame = QFrame()
        self.recording_warning_frame.setObjectName("recordingWarningFrame")
        recording_warning_layout = QHBoxLayout(self.recording_warning_frame)
        recording_warning_layout.setContentsMargins(8, 5, 8, 5)
        self.recording_warning_label = QLabel("")
        self.recording_warning_label.setWordWrap(True)
        recording_warning_layout.addWidget(self.recording_warning_label, stretch=1)
        self.dismiss_recording_warning_button = QPushButton("Dismiss")
        self.dismiss_recording_warning_button.clicked.connect(
            self._on_dismiss_recording_warning_clicked
        )
        recording_warning_layout.addWidget(self.dismiss_recording_warning_button)
        self.recording_warning_frame.setVisible(False)
        layout.addWidget(self.recording_warning_frame)

        # --- Settings > Recording: output folder, segment length, planned hours, cameras
        # (saved in ~/.sleeve/video_gui_settings.json; an environment variable still wins) ---
        output_dir_row = QHBoxLayout()
        output_dir_row.addWidget(QLabel("Output folder"))
        self.output_dir_label = QLabel()
        self.output_dir_label.setWordWrap(True)
        self.output_dir_label.setStyleSheet("color: #555;")
        output_dir_row.addWidget(self.output_dir_label, stretch=1)
        self.choose_output_dir_button = QPushButton("Browse…")
        self.choose_output_dir_button.clicked.connect(self.on_choose_output_dir_clicked)
        output_dir_row.addWidget(self.choose_output_dir_button)
        self.settings_dialog.add_layout("recording", output_dir_row)
        self.output_dir_hint = self._make_settings_hint(
            "Where recordings are written. Saved; takes effect at the next recording start."
        )
        self.settings_dialog.add_row("recording", self.output_dir_hint)
        self._build_recording_setting_rows()
        # --- Settings > Heartbeat ---
        self.settings_dialog.add_row("heartbeat", self._build_heartbeat_group())

        # --- "Adjust image" side panel (Spinnaker GenICam tuning), hidden until the button is pressed ---
        self.adjust_panel = QFrame()
        self.adjust_panel.setObjectName("adjustImagePanel")
        self.adjust_panel.setFixedWidth(ADJUST_PANEL_WIDTH)
        self.adjust_panel.setStyleSheet(
            "QFrame#adjustImagePanel { border: 1px solid #ccc; border-radius: 4px; background: #fafafa; }")
        adjust_outer = QVBoxLayout(self.adjust_panel)
        adjust_outer.setContentsMargins(8, 6, 8, 6)
        adjust_header = QHBoxLayout()
        adjust_title = QLabel("Adjust image")
        adjust_title.setStyleSheet("font-weight: 600; border: none;")
        adjust_header.addWidget(adjust_title)
        self.adjust_locked_note = QLabel("locked while recording")
        self.adjust_locked_note.setStyleSheet("color: #b71c1c; font-size: 11px; border: none;")
        self.adjust_locked_note.setVisible(False)
        adjust_header.addWidget(self.adjust_locked_note)
        adjust_header.addStretch(1)
        self.adjust_close_button = QPushButton("✕")
        self.adjust_close_button.setFixedSize(24, 24)
        self.adjust_close_button.setToolTip("Close the Adjust image panel")
        self.adjust_close_button.clicked.connect(lambda: self._set_adjust_panel_open(False))
        adjust_header.addWidget(self.adjust_close_button)
        adjust_outer.addLayout(adjust_header)
        adjust_scroll = QScrollArea()
        adjust_scroll.setWidgetResizable(True)
        adjust_scroll.setFrameShape(QFrame.Shape.NoFrame)
        adjust_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        adjust_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        adjust_outer.addWidget(adjust_scroll, stretch=1)
        # Everything inside is disabled as one piece while recording (the controls were not
        # reachable then before either: the old setup panel was hidden), so each control keeps
        # its own enabled state for when recording stops.
        self.adjust_panel_body = QWidget()
        self.adjust_panel_body.setObjectName("adjustPanelBody")
        self.adjust_panel_body.setStyleSheet("QWidget#adjustPanelBody { background: transparent; }")
        adjust_scroll.setWidget(self.adjust_panel_body)
        setup_inner = QVBoxLayout(self.adjust_panel_body)
        setup_inner.setContentsMargins(0, 0, 4, 0)

        # Which camera the controls below act on (shown only with several cameras).
        self.tuning_camera_row = QWidget()
        tuning_camera_layout = QVBoxLayout(self.tuning_camera_row)
        tuning_camera_layout.setContentsMargins(0, 0, 0, 0)
        tuning_camera_layout.setSpacing(2)
        tuning_camera_layout.addWidget(QLabel("Adjust camera"))
        self.tuning_camera_combo = QComboBox()
        tuning_camera_layout.addWidget(self.tuning_camera_combo)
        self.tuning_camera_combo.currentIndexChanged.connect(self._on_tuning_camera_changed)
        self.tuning_camera_row.setVisible(False)
        setup_inner.addWidget(self.tuning_camera_row)

        # One-button auto setup (backend/auto_setup.py): exposure to the default, gain
        # from board A's white paper, on every camera. Board A must rest at its spot.
        auto_row = QWidget()
        auto_layout = QVBoxLayout(auto_row)
        auto_layout.setContentsMargins(0, 0, 0, 0)
        auto_layout.setSpacing(2)
        self.auto_setup_button = QPushButton("Auto setup cameras")
        self.auto_setup_button.setToolTip(
            f"Exposure {DEFAULT_EXPOSURE_US / 1000:g} ms, auto exposure and auto gain off, then each camera's "
            "gain is set so its reference board reads as bright as right after the last setup calibration "
            "(nothing to place). A camera without a stored reference uses board A instead: put board A at "
            "its spot first.")
        self.auto_setup_button.setEnabled(False)
        self.auto_setup_button.clicked.connect(self._on_auto_setup_clicked)
        auto_layout.addWidget(self.auto_setup_button)
        self.auto_setup_label = QLabel("")
        self.auto_setup_label.setWordWrap(True)
        self.auto_setup_label.setStyleSheet("color: #555; font-size: 11px;")
        auto_layout.addWidget(self.auto_setup_label)
        setup_inner.addWidget(auto_row)
        self._auto_setup_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="auto-setup")
        self._auto_setup_job: Future | None = None
        self._auto_setup_timer = QTimer(self)
        self._auto_setup_timer.setInterval(200)
        self._auto_setup_timer.timeout.connect(self._poll_auto_setup)

        self.camera_tuning_panel = QWidget()
        tuning_layout = QGridLayout(self.camera_tuning_panel)
        tuning_layout.setContentsMargins(0, 4, 0, 4)
        tuning_layout.setVerticalSpacing(6)

        # Auto/manual mode for exposure and gain: this is what
        # actually makes the sliders below stick. With ExposureAuto/GainAuto
        # left at the camera's default (typically "Continuous"), the sensor
        # re-writes ExposureTime/Gain on its own cycle and silently overrides
        # any value the sliders set -- reported as "the Gain slider does
        # nothing." Switching to "Off" here is what hands control to the
        # sliders.
        self._auto_mode_meta: dict[str, dict] = {}
        for i, (title, nodename) in enumerate(
            (("Exposure mode", "ExposureAuto"), ("Gain mode", "GainAuto"))
        ):
            row = QVBoxLayout()
            row.setSpacing(2)
            row.addWidget(QLabel(title))
            combo = QComboBox()
            combo.setEnabled(False)
            row.addWidget(combo)
            container = QWidget()
            container.setLayout(row)
            row.setContentsMargins(0, 0, 0, 0)
            tuning_layout.addWidget(container, i, 0)
            self._auto_mode_meta[nodename] = {"combo": combo}
            combo.currentTextChanged.connect(
                lambda text, n=nodename: self._on_auto_mode_changed(n, text)
            )

        # One column: the panel is narrow.
        self._image_slider_resolution = 1000
        self._slider_meta: dict[str, dict] = {}
        slider_params = (
            ("Exposure (µs)", "ExposureTime"),
            ("Gain", "Gain"),
            ("Gamma", "Gamma"),
            ("Black level", "BlackLevel"),
        )
        for i, (title, nodename) in enumerate(slider_params):
            row = QHBoxLayout()
            sl = QSlider(Qt.Orientation.Horizontal)
            sl.setRange(0, self._image_slider_resolution)
            sl.setEnabled(False)
            # Editable: drag the slider, or type an exact value and press
            # Enter (the slider's 1000 steps can't hit e.g. 8000 µs exactly).
            val_lbl = QLineEdit("—")
            val_lbl.setMinimumWidth(64)
            val_lbl.setMaximumWidth(90)
            val_lbl.setEnabled(False)
            val_lbl.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            val_lbl.setToolTip("Type a value and press Enter")
            row.addWidget(sl, stretch=1)
            row.addWidget(val_lbl)

            container_layout = QVBoxLayout()
            container_layout.setContentsMargins(0, 0, 0, 0)
            container_layout.setSpacing(0)
            container_layout.addWidget(QLabel(title))
            container_layout.addLayout(row)
            # ExposureTime's usable range is bounded by the current frame
            # rate (get_exposure_time_limits), not the sensor's raw max --
            # explain that here, since otherwise "why did my range shrink"
            # is non-obvious.
            range_caption = None
            if nodename == "ExposureTime":
                range_caption = QLabel("")
                range_caption.setWordWrap(True)
                range_caption.setStyleSheet("color: #777; font-size: 10px;")
                container_layout.addWidget(range_caption)
            container = QWidget()
            container.setLayout(container_layout)
            tuning_layout.addWidget(container, 2 + i, 0)
            self._slider_meta[nodename] = {
                "slider": sl,
                "label": val_lbl,
                "range_caption": range_caption,
                "min": 0.0,
                "max": 1.0,
                "steps": self._image_slider_resolution,
                "supported": False,
            }
            sl.valueChanged.connect(
                lambda v, n=nodename: self._on_image_slider_changed(n, v)
            )
            val_lbl.editingFinished.connect(
                lambda n=nodename: self._on_image_value_typed(n)
            )

        hint_row = 2 + len(slider_params)
        self.camera_tuning_hint = QLabel(
            "Start preview to enable these controls (requires Spinnaker / GenICam nodes)."
        )
        self.camera_tuning_hint.setWordWrap(True)
        self.camera_tuning_hint.setStyleSheet("color: #555; font-size: 11px;")
        tuning_layout.addWidget(self.camera_tuning_hint, hint_row, 0)
        setup_inner.addWidget(self.camera_tuning_panel)
        setup_inner.addStretch(1)
        self.adjust_panel.setVisible(False)

        # --- Settings > Recording: acquisition frame rate (fps) ---
        # Drives both the camera sensor rate and the AVI playback rate, so they
        # stay matched. Range/current are read from the camera once preview
        # starts; locked while recording to avoid changing capture speed mid-file.
        fps_row = QHBoxLayout()
        fps_row.addWidget(QLabel("Frame rate"))
        self.frame_rate_spin = QDoubleSpinBox()
        self.frame_rate_spin.setDecimals(1)
        self.frame_rate_spin.setSingleStep(1.0)
        self.frame_rate_spin.setRange(1.0, 1000.0)
        self.frame_rate_spin.setValue(30.0)
        self.frame_rate_spin.setSuffix(" fps")
        self.frame_rate_spin.setEnabled(False)
        self.frame_rate_spin.valueChanged.connect(self._on_frame_rate_changed)
        fps_row.addWidget(self.frame_rate_spin)
        fps_row.addSpacing(20)

        # --- Video compression (MJPEG vs uncompressed) ---
        # Uncompressed is the safe fallback: MJPEG's encoding cost
        # profiled at ~21-22ms/frame on one test machine (cv2.VideoWriter's
        # MJPG codec), enough by itself to cap throughput well under
        # 100fps there. Defaults to
        # checked/unchecked based on the current fps (see
        # _apply_compression_default_for_fps) -- a starting suggestion,
        # not enforced: _sample_preview_diagnostics warns live (via the
        # append_queue_depth diagnostic) if it turns out too slow for
        # whatever fps is actually chosen, regardless of this checkbox's
        # state.
        # True once the user has clicked the checkbox directly (as opposed
        # to it being set programmatically by the fps-based default) --
        # from then on, _apply_compression_default_for_fps leaves it alone.
        self._compression_manually_set = False
        # True whenever fps >= EXPOSURE_AUTO_LOCK_MIN_FPS -- unlike
        # _compression_manually_set, there's no user override for this one:
        # see _apply_exposure_auto_lock_for_fps.
        self._exposure_auto_locked = False
        self.compression_checkbox = QCheckBox("Compress recordings (MJPEG)")
        self.compression_checkbox.setToolTip(
            "MJPEG at a fixed quality (about 42 dB PSNR measured on these cameras; the "
            "study's existing video is MJPEG too). Unticked = uncompressed 8-bit "
            "grayscale: lossless, but roughly 10-14x larger and needs a fast disk."
        )
        self.compression_checkbox.setEnabled(False)
        self.compression_checkbox.toggled.connect(self._on_compression_toggled)
        fps_row.addWidget(self.compression_checkbox)

        fps_row.addStretch(1)
        self.settings_dialog.add_layout("recording", fps_row)

        self.frame_rate_hint = QLabel(
            "Start preview to read the camera's supported range and current rate."
        )
        self.frame_rate_hint.setWordWrap(True)
        self.frame_rate_hint.setStyleSheet("color: #555; font-size: 11px;")
        self.settings_dialog.add_row("recording", self.frame_rate_hint)

        self.compression_hint = QLabel(describe_policy(1))
        self.compression_hint.setWordWrap(True)
        self.compression_hint.setStyleSheet("color: #555; font-size: 11px;")
        self.settings_dialog.add_row("recording", self.compression_hint)

        # --- Microphone (optional WAV alongside video) ---
        # The status line is the detail of the Microphone chip; the device pickers are in Settings > Audio.
        self.audio_label = QLabel("Microphone: scan and choose a device, or leave as no audio.")
        self.audio_label.setWordWrap(True)
        audio_row = QHBoxLayout()
        self.audio_input_combo = QComboBox()
        self.audio_input_combo.setMinimumWidth(280)
        self.audio_input_combo.addItem("No audio", None)
        self.audio_input_combo.currentIndexChanged.connect(
            self._on_audio_input_device_changed
        )
        audio_row.addWidget(QLabel("Microphone"))
        audio_row.addWidget(self.audio_input_combo, stretch=1)
        self.scan_audio_button = QPushButton("Scan")
        self.scan_audio_button.clicked.connect(self.on_scan_audio_clicked)
        audio_row.addWidget(self.scan_audio_button)
        self.settings_dialog.add_layout("audio", audio_row)

        self.audio_monitor_checkbox = QCheckBox(
            "Hear live mic in headphones (Preview mic + recording; avoids speaker feedback)"
        )
        self.audio_monitor_checkbox.setChecked(True)
        self.audio_monitor_checkbox.stateChanged.connect(self._on_audio_monitor_changed)
        self.mic_preview_button = QPushButton("Preview mic")
        self.mic_preview_button.clicked.connect(self.on_mic_preview_clicked)
        monitor_preview_row = QHBoxLayout()
        monitor_preview_row.addWidget(self.audio_monitor_checkbox, stretch=1)
        monitor_preview_row.addWidget(self.mic_preview_button)
        self.settings_dialog.add_layout("audio", monitor_preview_row)

        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("Audio output"))
        self.audio_output_combo = QComboBox()
        self.audio_output_combo.setMinimumWidth(280)
        self.audio_output_combo.addItem("Default output", None)
        self.audio_output_combo.currentIndexChanged.connect(
            self._on_audio_output_device_changed
        )
        output_row.addWidget(self.audio_output_combo, stretch=1)
        self.scan_output_button = QPushButton("Scan")
        self.scan_output_button.clicked.connect(self.on_scan_output_clicked)
        output_row.addWidget(self.scan_output_button)
        self.settings_dialog.add_layout("audio", output_row)

        # --- Settings > Power: the same status text as the Power chip's detail, plus the OS settings button ---
        self.settings_power_label = QLabel("Power safety: checking…")
        self.settings_power_label.setWordWrap(True)
        self.settings_dialog.add_row("power", self.settings_power_label)
        self.settings_open_power_button = QPushButton("Open Power Settings")
        self.settings_open_power_button.clicked.connect(self._open_power_settings)
        self.settings_open_power_button.setVisible(sys.platform.startswith("win"))
        self.settings_dialog.add_row("power", self.settings_open_power_button)

        # --- Main area: image previews (stretch) and, on the right, the Adjust image panel ---
        # One tile per detected camera. Before Detect there is a single empty tile.
        main_area = QHBoxLayout()
        main_area.setSpacing(8)
        self.preview_area = QWidget()
        self.preview_layout = QHBoxLayout(self.preview_area)
        self.preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_layout.addWidget(CameraPreviewTile())
        main_area.addWidget(self.preview_area, stretch=1)
        main_area.addWidget(self.adjust_panel)
        layout.addLayout(main_area, stretch=1)

        # Detail of the Cameras chip.
        self.preview_health_label = QLabel("Preview pipeline: waiting for preview")
        self.preview_health_label.setStyleSheet("color: #555; font-size: 11px;")
        self.preview_health_label.setWordWrap(True)  # two cameras' status can be long
        self.preview_health_label.setAlignment(Qt.AlignmentFlag.AlignLeft)

        # --- 3D calibration status (informational; never blocks recording); detail of the 3D pose chip ---
        self._calibration_store = CalibrationStore(default_calibration_dir())
        self._cameras_detected_at: datetime | None = None
        # Filled by the Calibration window's live fixed-board check: serial ->
        # camera moved since setup (bool) / board reprojection px with the
        # stored intrinsics. Empty = not measured.
        self._calibration_moved: dict[str, bool] = {}
        self._calibration_live_rms: dict[str, float] = {}
        self.calibration_status = None
        self._calibration_error: str | None = None  # why the status could not be computed
        self._calibration_window: CalibrationWindow | None = None
        # Live "has a camera moved?" check against the reference boards (plan
        # decision 11): every few seconds, in a worker, also while recording.
        self._move_hysteresis = MoveHysteresis()
        self._reference_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reference-check")
        self._reference_job: Future | None = None
        self.reference_timer = QTimer(self)
        self.reference_timer.timeout.connect(self._reference_check_tick)
        self.reference_timer.start(int(REFERENCE_CHECK_INTERVAL_S * 1000))
        self.calibration_bar = CalibrationStatusBar()
        self.calibration_bar.calibrate_button.clicked.connect(self._open_calibration_window)

        # Which widget each chip shows in the details area.
        self._chip_detail_widgets = {
            "cameras": self.preview_health_label,
            "microphone": self.audio_label,
            "heartbeat": self.heartbeat_frame,
            "clock": self.clock_frame,
            "disk": self.disk_detail_label,
            "power": self.power_status_frame,
            "pose": self.calibration_bar,
        }
        for widget in self._chip_detail_widgets.values():
            widget.setVisible(False)
            if details_layout.indexOf(widget) < 0:  # the heartbeat / clock frames are already in it
                details_layout.addWidget(widget)

        # --- Bottom bar: mic level, experiment / ADL, label buttons and feedback ---
        self._label_frame_base_style = (
            "QFrame#labelMarkerFrame { border: 1px solid #bbb; border-radius: 4px; "
            "padding: 2px 8px; background: #f0f0f0; }"
        )
        bottom_bar = QHBoxLayout()
        bottom_bar.setSpacing(6)
        bottom_bar.addWidget(QLabel("Mic"))
        self.audio_level_bar = QProgressBar()
        self.audio_level_bar.setRange(0, 100)
        self.audio_level_bar.setValue(0)
        self.audio_level_bar.setTextVisible(False)
        self.audio_level_bar.setFixedHeight(14)
        self.audio_level_bar.setFixedWidth(90)
        self.audio_level_bar.setStyleSheet(
            "QProgressBar { border: 1px solid #888; border-radius: 3px; background: #e8e8e8; }"
            "QProgressBar::chunk { background-color: #2e7d32; border-radius: 2px; }"
        )
        bottom_bar.addWidget(self.audio_level_bar)

        self._session_audio: SessionAudioRecorder | None = None
        self._mic_preview: MicLevelPreview | None = None
        self._mic_preview_active = False

        self.mic_level_timer = QTimer(self)
        self.mic_level_timer.timeout.connect(self._update_mic_level_bar)
        self.mic_level_timer.start(50)

        # Label-pair feedback is kept per label, so changing the dropdown shows
        # the completed-pair count for that specific label.
        self._label_pair_counts: dict[int, int] = {}
        self._open_label_ids: set[int] = set()

        self.experiment_dropdown = QComboBox()
        for experiment_name in EXPERIMENT_LABELS:
            self.experiment_dropdown.addItem(experiment_name)
        self.experiment_dropdown.currentIndexChanged.connect(self.on_experiment_changed)
        bottom_bar.addWidget(self.experiment_dropdown)

        self.adl_dropdown = QComboBox()
        self.adl_dropdown.currentIndexChanged.connect(self._update_label_pair_counter)
        bottom_bar.addWidget(self.adl_dropdown)

        # Same action as the S / E keys (keyPressEvent): only while recording.
        self.start_label_button = QPushButton("Start label (S)")
        self.start_label_button.clicked.connect(lambda: self._log_label_event("label_start"))
        self.end_label_button = QPushButton("End label (E)")
        self.end_label_button.clicked.connect(lambda: self._log_label_event("label_end"))
        for b in (self.start_label_button, self.end_label_button):
            b.setEnabled(False)
            bottom_bar.addWidget(b)

        self.label_pair_counter = QLabel("Completed pairs: 0")
        self.label_pair_counter.setStyleSheet("font-weight: 600;")
        self.label_pair_counter.setToolTip(
            "Number of completed start/end pairs for the selected label in this recording."
        )
        bottom_bar.addWidget(self.label_pair_counter)
        self._populate_label_dropdown(self.experiment_dropdown.currentText())

        # ADL label strip: the last label event (flashes on S / E).
        self.label_marker_frame = QFrame()
        self.label_marker_frame.setObjectName("labelMarkerFrame")
        self.label_marker_frame.setStyleSheet(self._label_frame_base_style)
        self.label_marker_frame.setMaximumHeight(32)
        marker_layout = QHBoxLayout(self.label_marker_frame)
        marker_layout.setContentsMargins(6, 0, 6, 0)
        self.label_last_event = QLabel("—")
        self.label_last_event.setStyleSheet("font-weight: 600;")
        self.label_last_event.setWordWrap(False)
        marker_layout.addWidget(self.label_last_event, stretch=1)
        bottom_bar.addWidget(self.label_marker_frame, stretch=1)
        layout.addLayout(bottom_bar)

        # The S / E keys go to the window: clicks on the bar's controls must not take keyboard focus
        # (a focused dropdown would use S / E for type-to-search instead).
        for w in (self.experiment_dropdown, self.adl_dropdown, self.start_label_button,
                  self.end_label_button):
            w.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # --- Cameras: Detect builds one CameraController per camera, grouped. ---
        # Inert until then; it only keeps accessors like self.camera safe to
        # call before any camera has been detected.
        self._placeholder_camera = CameraController()
        self.cameras: CameraGroup | None = None
        self._slot_rt: dict[str, _SlotRuntime] = {}
        self._tuning_serial: str | None = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_frame)
        self.preview_running = False

        self._recording_warnings = RecordingWarningTracker()

        # Output folder: None means "let resolve_output_dir() pick" (the environment variable, else
        # the saved Settings value, else the working folder). Set by on_choose_output_dir_clicked,
        # which also saves it (so the saved value is what a later launch picks up).
        self._configured_output_dir: str | None = None
        self._refresh_output_dir_label()
        self.preview_diagnostics_timer = QTimer(self)
        self.preview_diagnostics_timer.timeout.connect(
            self._sample_preview_diagnostics
        )

        self._current_power_status = read_power_status()
        self._power_assessment = assess_power_safety(self._current_power_status)
        self._power_policy_state = PowerPolicyState()
        self._power_paused = False

        # Sleep prevention while recording (Windows-only; no-op elsewhere).
        self._keepalive_request = KeepAwakeRequest(system=True, display=False, away_mode=True)
        self._keepalive_state = KeepAwakeState(supported=sys.platform.startswith("win"))

        self.state = AppState.IDLE
        self._apply_state()

        self.power_status_timer = QTimer(self)
        self.power_status_timer.timeout.connect(self._refresh_power_status)
        self.power_status_timer.start(500)
        self._refresh_power_status()
        self.disk_status_timer = QTimer(self)
        self.disk_status_timer.timeout.connect(self._refresh_disk_status)
        self.disk_status_timer.start(int(self.DISK_REFRESH_INTERVAL_S * 1000))
        self._init_heartbeat()

    def on_scan_audio_clicked(self):
        """List host audio input devices (external mic, etc.)."""
        if self._mic_preview_active:
            self._stop_mic_preview()
        self.audio_input_combo.clear()
        devices = list_audio_input_devices()
        self.audio_input_combo.addItem("No audio", None)
        for idx, label in devices:
            self.audio_input_combo.addItem(label, idx)
        if devices:
            self.audio_label.setText(f"Microphone: {len(devices)} input device(s) found.")
        else:
            self.audio_label.setText(
                "Microphone: none found (install sounddevice/soundfile, or check mic permissions)."
            )
        self._apply_state()

    def on_scan_output_clicked(self):
        """List host audio output devices (headphones, speakers, etc.)."""
        if self._mic_preview_active:
            self._stop_mic_preview()
        self.audio_output_combo.clear()
        devices = list_audio_output_devices()
        self.audio_output_combo.addItem("Default output", None)
        for idx, label in devices:
            self.audio_output_combo.addItem(label, idx)
        # Keep existing label text; just refresh state.
        self._apply_state()

    def _populate_label_dropdown(self, experiment_name: str):
        self.adl_dropdown.clear()
        self.adl_dropdown.addItem("Select label...", None)
        for adl_id, adl_label in EXPERIMENT_LABELS.get(experiment_name, []):
            self.adl_dropdown.addItem(adl_label, adl_id)

    def on_experiment_changed(self, _index=None):
        self._populate_label_dropdown(self.experiment_dropdown.currentText())

    def _update_label_pair_counter(self, _index=None) -> None:
        """Show the completed start/end-pair count for the selected label."""
        adl_id = self.adl_dropdown.currentData()
        count = self._label_pair_counts.get(adl_id, 0) if adl_id is not None else 0
        self.label_pair_counter.setText(f"Completed pairs: {count}")

    def _apply_state(self):
        if self.state == AppState.IDLE:
            self.detect_button.setEnabled(True)
            self.preview_button.setEnabled(False)
            self.preview_button.setText("Start preview")
            self.record_button.setEnabled(False)
            self.record_button.setText(RECORD_START_TEXT)

        elif self.state == AppState.CAMERA_DETECTED:
            self.detect_button.setEnabled(True)
            self.preview_button.setEnabled(True)
            self.preview_button.setText("Start preview")
            self.record_button.setEnabled(False)
            self.record_button.setText(RECORD_START_TEXT)

        elif self.state == AppState.PREVIEWING:
            self.detect_button.setEnabled(False)
            self.preview_button.setText("Stop preview")
            if self._power_paused:
                # Stopping preview here would drop state to CAMERA_DETECTED,
                # and auto-resume only fires from PREVIEWING -- an accidental
                # click would silently strand the run with no way to resume.
                self.preview_button.setEnabled(False)
                self.record_button.setEnabled(False)
                self.record_button.setText("Paused for power — resuming")
            else:
                self.preview_button.setEnabled(True)
                self.record_button.setEnabled(True)
                self.record_button.setText(RECORD_START_TEXT)

        elif self.state == AppState.RECORDING:
            self.detect_button.setEnabled(False)
            # While recording, keep preview button disabled
            self.preview_button.setEnabled(False)
            self.preview_button.setText("Stop preview")
            self.record_button.setEnabled(True)
            self.record_button.setText(RECORD_STOP_TEXT)
            self._stop_mic_preview()
            self.audio_input_combo.setEnabled(False)
            self.scan_audio_button.setEnabled(False)
            self.audio_monitor_checkbox.setEnabled(False)
            self.mic_preview_button.setEnabled(False)

        if self.state != AppState.RECORDING:
            self.audio_monitor_checkbox.setEnabled(True)
            if self._mic_preview_active:
                self.audio_input_combo.setEnabled(False)
                self.scan_audio_button.setEnabled(False)
                self.mic_preview_button.setEnabled(True)
                self.mic_preview_button.setText("Stop mic preview")
                self.audio_output_combo.setEnabled(False)
                self.scan_output_button.setEnabled(False)
            else:
                self.audio_input_combo.setEnabled(True)
                self.scan_audio_button.setEnabled(True)
                has_dev = self.audio_input_combo.currentData() is not None
                self.mic_preview_button.setEnabled(has_dev)
                self.mic_preview_button.setText("Preview mic")
                want_monitor = self.audio_monitor_checkbox.isChecked()
                self.audio_output_combo.setEnabled(want_monitor)
                self.scan_output_button.setEnabled(want_monitor)

        self._update_camera_tuning_widgets_enabled()
        self._update_frame_rate_widget_enabled()
        self._update_recording_chrome()
        self._apply_power_safety_to_controls()
        can_calibrate = (
            self.cameras is not None and self.state in (AppState.CAMERA_DETECTED, AppState.PREVIEWING)
        )
        self.calibration_bar.calibrate_button.setEnabled(can_calibrate)
        self.calibrate_action_button.setEnabled(can_calibrate)  # mirrors the 3D pose bar's button
        self._refresh_disk_status(force=True)  # also updates the chips

    def _open_power_settings(self) -> None:
        """Open Windows Power & battery settings without changing them."""
        if not sys.platform.startswith("win"):
            return
        if not QDesktopServices.openUrl(QUrl("ms-settings:powersleep")):
            self.status_label.setText("Could not open Windows Power Settings.")

    def _update_power_status_display(self) -> None:
        colors = {
            "safe": ("#e8f5e9", "#2e7d32"),
            "warning": ("#fff8e1", "#e65100"),
            "danger": ("#ffebee", "#b71c1c"),
            "neutral": ("#f0f0f0", "#555"),
        }
        background, foreground = colors.get(
            self._power_assessment.level,
            colors["neutral"],
        )
        keepalive_assessment = assess_keepalive(
            self._keepalive_state, recording=self.state == AppState.RECORDING
        )
        text = self._power_assessment.summary
        tooltip = self._power_assessment.reason or ""
        if self._power_paused:
            text = f"{text} — recording paused, will resume automatically"
            background, foreground = colors["danger"]
        if self.state == AppState.RECORDING:
            text = f"{text} — {keepalive_assessment.summary}"
            if keepalive_assessment.reason:
                tooltip = (tooltip + "\n" if tooltip else "") + keepalive_assessment.reason
            # A "danger"/"warning" keepalive state during recording should be
            # visible even when the power assessment itself reads "safe".
            level_rank = {"safe": 0, "neutral": 0, "warning": 1, "danger": 2}
            if level_rank.get(keepalive_assessment.level, 0) > level_rank.get(
                self._power_assessment.level, 0
            ):
                background, foreground = colors.get(
                    keepalive_assessment.level, colors["neutral"]
                )
        # Chip level from the colour pair chosen above (the same state the frame shows).
        self._power_level = {
            colors["safe"]: "ok", colors["warning"]: "warn", colors["danger"]: "bad",
        }.get((background, foreground), "off")
        self.power_status_label.setText(text)
        self.power_status_label.setToolTip(tooltip)
        self.settings_power_label.setText(text)
        self.settings_power_label.setToolTip(tooltip)
        self.power_status_frame.setStyleSheet(
            "QFrame#powerStatusFrame {"
            f" background: {background}; border: 1px solid {foreground};"
            " border-radius: 4px; }"
            f"QLabel {{ color: {foreground}; font-weight: 600; }}"
        )
        self._update_status_chips()

    def _apply_power_safety_to_controls(self) -> None:
        """Gate recording starts without disabling the active Stop button."""
        if not hasattr(self, "record_button"):
            return
        reason = self._power_assessment.reason or ""
        if self.state == AppState.PREVIEWING:
            self.record_button.setEnabled(not self._power_assessment.recording_blocked)
            self.record_button.setToolTip(reason)
        elif self.state == AppState.RECORDING:
            self.record_button.setEnabled(True)
            self.record_button.setToolTip("Stop the current recording.")
        else:
            self.record_button.setToolTip(reason)

    def _refresh_power_status(self) -> None:
        """Refresh the banner and safely stop if power becomes recording-unsafe."""
        self._current_power_status = read_power_status()
        self._power_assessment = assess_power_safety(self._current_power_status)

        # Self-heal sleep prevention: some intervening OS/driver event can
        # clear a prior SetThreadExecutionState request. Re-assert while
        # recording, at negligible cost, rather than leaving it lapsed.
        if self.state == AppState.RECORDING and not self._keepalive_state.active:
            self._keepalive_state = apply_keep_awake(self._keepalive_request)

        self._update_power_status_display()
        self._apply_power_safety_to_controls()

        self._power_policy_state, decision = next_power_action(
            self._power_policy_state,
            recording_blocked=self._power_assessment.recording_blocked,
            recording=self.state == AppState.RECORDING,
            reason=self._power_assessment.reason or self._power_assessment.summary,
        )

        if decision.action == "pause":
            self._power_paused = True
            print(
                f"[power] {datetime.now().isoformat()} pausing recording "
                f"automatically: {decision.reason}"
            )
            self._stop_recording_session(
                f"Recording paused automatically: {decision.reason}"
            )
        elif decision.action == "resume":
            self._power_paused = False
            print(
                f"[power] {datetime.now().isoformat()} resuming recording "
                "automatically after sustained-safe power"
            )
            if not self._begin_recording_session(bypass_confirmation=True):
                # Couldn't actually start a new session (camera/disk issue) --
                # go back to waiting for the next sustained-safe window
                # instead of silently giving up for the rest of the run.
                print(
                    f"[power] {datetime.now().isoformat()} resume attempt "
                    "failed to start a new session; will retry"
                )
                self._power_policy_state = PowerPolicyState(paused=True)
                self._power_paused = True
                self._apply_state()

    def _confirm_power_safe_to_record(self) -> bool:
        """Re-read power immediately before recording and request consent if low."""
        self._current_power_status = read_power_status()
        self._power_assessment = assess_power_safety(self._current_power_status)
        self._update_power_status_display()
        self._apply_power_safety_to_controls()

        if self._power_assessment.recording_blocked:
            QMessageBox.warning(
                self,
                "Recording blocked by power safety",
                self._power_assessment.reason or self._power_assessment.summary,
            )
            return False
        if not self._power_assessment.requires_confirmation:
            return True

        choice = QMessageBox.question(
            self,
            "Low battery warning",
            f"{self._power_assessment.summary}\n\n"
            f"{self._power_assessment.reason}\n\nStart recording anyway?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return choice == QMessageBox.StandardButton.Yes

    # ------------------------------------------------------------------
    # Settings > Recording: values saved in ~/.sleeve/video_gui_settings.json
    # ------------------------------------------------------------------
    def _effective_env(self) -> dict:
        """The mapping handed to every resolver: the real environment plus the saved Settings values
        (an environment variable set by the operator wins over the saved value)."""
        return effective_env(self._gui_settings)

    @staticmethod
    def _make_settings_hint(text: str) -> QLabel:
        hint = QLabel(text)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #777; font-size: 11px;")
        return hint

    def _save_gui_settings(self) -> None:
        try:
            save_gui_settings(self._gui_settings, self._gui_settings_path)
        except OSError as exc:
            self.status_label.setText(f"Could not save the settings: {exc}")
        self._refresh_disk_status(force=True)  # planned hours / output folder feed the Disk chip

    def _build_recording_setting_rows(self) -> None:
        saved = self._gui_settings
        env_set = env_overrides()

        def env_note(field: str) -> str:
            name = ENV_BY_FIELD[field]
            return f"set by environment variable {name} (= {os.environ.get(name, '').strip()!r})"

        # Segment length
        seg_row = QHBoxLayout()
        seg_row.addWidget(QLabel("Segment length"))
        self.segment_seconds_spin = QDoubleSpinBox()
        self.segment_seconds_spin.setDecimals(0)
        self.segment_seconds_spin.setRange(60, 7200)
        self.segment_seconds_spin.setSingleStep(60)
        self.segment_seconds_spin.setSuffix(" s")
        self.segment_seconds_spin.setValue(saved.segment_seconds or DEFAULT_SEGMENT_SECONDS)
        seg_row.addWidget(self.segment_seconds_spin)
        seg_row.addStretch(1)
        self.settings_dialog.add_layout("recording", seg_row)
        self.segment_seconds_hint = self._make_settings_hint(
            "Length of each video file (default 900 s). Takes effect at the next recording start."
        )
        self.settings_dialog.add_row("recording", self.segment_seconds_hint)
        if ENV_BY_FIELD["segment_seconds"] in env_set:
            self.segment_seconds_spin.setDecimals(3)
            self.segment_seconds_spin.setRange(0.001, 1_000_000)
            self.segment_seconds_spin.setValue(resolve_segment_seconds(env=os.environ))
            self.segment_seconds_spin.setReadOnly(True)
            self.segment_seconds_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
            self.segment_seconds_hint.setText(env_note("segment_seconds"))
        else:
            self.segment_seconds_spin.valueChanged.connect(self._on_segment_seconds_changed)

        # Planned hours
        planned_row = QHBoxLayout()
        planned_row.addWidget(QLabel("Planned hours"))
        self.planned_hours_spin = QDoubleSpinBox()
        self.planned_hours_spin.setDecimals(1)
        self.planned_hours_spin.setRange(0, 100_000)
        self.planned_hours_spin.setSingleStep(1)
        self.planned_hours_spin.setSuffix(" h")
        self.planned_hours_spin.setSpecialValueText("none")
        self.planned_hours_spin.setValue(saved.planned_hours or 0)
        planned_row.addWidget(self.planned_hours_spin)
        planned_row.addStretch(1)
        self.settings_dialog.add_layout("recording", planned_row)
        self.planned_hours_hint = self._make_settings_hint(
            "How long you plan to record; the disk check warns when free space will not cover it "
            "('none' = no check). Takes effect at the next recording start and on the Disk chip."
        )
        self.settings_dialog.add_row("recording", self.planned_hours_hint)
        if ENV_BY_FIELD["planned_hours"] in env_set:
            self.planned_hours_spin.setValue(resolve_planned_hours(env=os.environ) or 0)
            self.planned_hours_spin.setReadOnly(True)
            self.planned_hours_spin.setButtonSymbols(QDoubleSpinBox.ButtonSymbols.NoButtons)
            self.planned_hours_hint.setText(env_note("planned_hours"))
        else:
            self.planned_hours_spin.valueChanged.connect(self._on_planned_hours_changed)

        # FLIR cameras on this laptop (serials, in order). The satellite webcams are set in the
        # satellite window (satellite/satellite_window.py), not here.
        cams_row = QHBoxLayout()
        cams_row.addWidget(QLabel("FLIR cameras (serials, in order)"))
        self.camera_serials_edit = QLineEdit(saved.camera_serials)
        self.camera_serials_edit.setPlaceholderText("all connected FLIR cameras, lowest serial first")
        cams_row.addWidget(self.camera_serials_edit, stretch=1)
        self.settings_dialog.add_layout("recording", cams_row)
        self.camera_serials_error = QLabel("")
        self.camera_serials_error.setWordWrap(True)
        self.camera_serials_error.setStyleSheet("color: #b71c1c; font-size: 11px; font-weight: 600;")
        self.camera_serials_error.setVisible(False)
        self.settings_dialog.add_row("recording", self.camera_serials_error)
        self.camera_serials_hint = self._make_settings_hint(
            "Serial numbers of this laptop's FLIR cameras to record, in this order (e.g. 26134271, 23227865); "
            "empty = all connected FLIR cameras. Takes effect at the next Detect. "
            "The satellite webcams are not set here: use Settings… in the satellite window "
            "(python satellite\\satellite_window.py)."
        )
        self.settings_dialog.add_row("recording", self.camera_serials_hint)
        if ENV_BY_FIELD["camera_serials"] in env_set:
            self.camera_serials_edit.setText(os.environ.get(ENV_BY_FIELD["camera_serials"], "").strip())
            self.camera_serials_edit.setReadOnly(True)
            self.camera_serials_hint.setText(env_note("camera_serials"))
        else:
            self.camera_serials_edit.textChanged.connect(self._validate_camera_serials_text)
            self.camera_serials_edit.editingFinished.connect(self._on_camera_serials_edited)

        if ENV_BY_FIELD["output_dir"] in env_set:
            # Browse… stays usable, as before this Settings window: the environment variable
            # gives the folder at launch, a Browse… choice overrides it until the app closes.
            self.output_dir_hint.setText(
                env_note("output_dir") + " at launch; Browse… overrides it until the app closes."
            )

    def _on_segment_seconds_changed(self, value: float) -> None:
        self._gui_settings.segment_seconds = float(value)
        self._save_gui_settings()

    def _on_planned_hours_changed(self, value: float) -> None:
        self._gui_settings.planned_hours = float(value) if value > 0 else None
        self._save_gui_settings()

    def _validate_camera_serials_text(self, text: str) -> bool:
        ok = validate_serials(text)
        self.camera_serials_error.setText(
            "" if ok else "FLIR serial numbers: digits only, separated by commas or spaces. Not saved. "
            "(Satellite webcam serials go in the satellite window.)"
        )
        self.camera_serials_error.setVisible(not ok)
        return ok

    def _on_camera_serials_edited(self) -> None:
        text = self.camera_serials_edit.text()
        if not self._validate_camera_serials_text(text):
            return  # shown in red, nothing saved
        self._gui_settings.camera_serials = text.strip()
        self._save_gui_settings()

    def on_choose_output_dir_clicked(self) -> None:
        current = self._configured_output_dir or str(
            resolve_output_dir(env=self._effective_env(), create=False)
        )
        chosen = QFileDialog.getExistingDirectory(self, "Choose output folder", current)
        if chosen:
            self._configured_output_dir = chosen
            self._gui_settings.output_dir = chosen
            self._refresh_output_dir_label()
            self._save_gui_settings()

    def _current_output_dir(self) -> Path:
        """Where a recording would land (nothing is created)."""
        return resolve_output_dir(
            explicit=self._configured_output_dir, env=self._effective_env(), create=False
        )

    def _refresh_output_dir_label(self) -> None:
        # create=False: just show where a recording would land, without
        # side-effecting the filesystem merely by displaying it.
        shown = str(self._current_output_dir())
        self.output_dir_label.setText(shown)
        self.output_dir_label.setToolTip(shown)
        self._refresh_disk_status(force=True)

    # ------------------------------------------------------------------
    # Disk chip: free space of the output folder's drive (shutil.disk_usage only, no folder scan)
    # ------------------------------------------------------------------
    @staticmethod
    def _gb_text(n_bytes: float) -> str:
        gb = n_bytes / 1e9
        return f"{gb / 1000:.1f} TB" if gb >= 1000 else f"{gb:.0f} GB"

    def _refresh_disk_status(self, force: bool = False) -> None:
        """Re-read the free space (at most every DISK_REFRESH_INTERVAL_S unless forced) and update the chip."""
        if not hasattr(self, "disk_detail_label") or not hasattr(self, "cameras"):
            return
        now = time.monotonic()
        last = self._disk_checked_at
        if not force and last is not None and now - last < self.DISK_REFRESH_INTERVAL_S:
            return
        self._disk_checked_at = now
        recording = getattr(self, "state", None) == AppState.RECORDING
        out_dir = self._current_output_dir()
        planned = resolve_planned_hours(env=self._effective_env())
        planned_text = (
            f"{planned:g} h" if planned is not None else "not set (no planned-hours check)"
        )
        lines = [f"Output folder: {out_dir}"]
        probe = out_dir
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        try:
            if not probe.exists():
                raise FileNotFoundError(f"{out_dir} (and its drive) cannot be reached")
            sample = sample_disk_usage(probe, at_s=now)
        except OSError as exc:
            self._disk_state = ("off", "Disk: unavailable")
            lines += [f"Free space: cannot be read ({exc})", f"Planned hours: {planned_text}"]
        else:
            if probe != out_dir:
                lines.append(f"(the folder does not exist yet; the space of {probe} is shown)")
            # Until a camera's frame size is readable (it is, once the preview runs) there is no write
            # rate to project: only the hard floor counts, and no hours are shown.
            rates = [r for r in (s.controller.get_stream_rate() for s in self._slots()) if r is not None]
            rate = estimate_bytes_per_hour(rates) if rates else 0
            verdict = assess_disk(sample, bytes_per_hour=rate, planned_hours=planned)
            level = {"safe": "ok", "warning": "warn", "danger": "bad"}[verdict.level]
            text = f"Disk: {self._gb_text(sample.free_bytes)} free"
            if recording and rate > 0:
                text += f" · ~{verdict.hours_remaining:.1f} h left"
            self._disk_state = (level, text)
            lines.append(
                f"Free space: {self._gb_text(sample.free_bytes)} of {self._gb_text(sample.total_bytes)}"
            )
            if rate > 0:
                lines.append(
                    f"Estimated time left: ~{verdict.hours_remaining:.1f} h "
                    f"(at the estimated write rate of {self._gb_text(rate)}/h)"
                )
            else:
                lines.append("Estimated time left: unknown until a camera is detected")
            lines.append(f"Planned hours: {planned_text} (Settings > Recording)")
            if verdict.level != "safe":
                lines.append(verdict.reason)
        self._disk_detail_text = "\n".join(lines)
        self.disk_detail_label.setText(self._disk_detail_text)
        self._update_status_chips()

    def _estimated_bytes_per_hour(self) -> int:
        """Sum of every camera's real frame size x fps (default rate if none is readable)."""
        rates = [r for r in (s.controller.get_stream_rate() for s in self._slots()) if r is not None]
        return estimate_bytes_per_hour(rates)

    def _confirm_disk_safe_to_record(
        self, output_dir, *, bypass_confirmation: bool = False
    ) -> bool:
        """Refuse (or confirm) a run whose planned duration can't fit.

        bypass_confirmation is set for the automatic power-resume path: a
        hard block still refuses to start, but a soft low-disk warning that
        would normally ask a human is accepted rather than blocking an
        unattended resume on a dialog nobody is there to answer.
        """
        try:
            sample = sample_disk_usage(output_dir, at_s=time.monotonic())
        except OSError as exc:
            if not bypass_confirmation:
                QMessageBox.warning(
                    self,
                    "Could not check free disk space",
                    f"Continuing without a disk-space check.\n\n{exc}",
                )
            return True

        verdict = assess_disk(
            sample,
            bytes_per_hour=self._estimated_bytes_per_hour(),
            planned_hours=resolve_planned_hours(env=self._effective_env()),
        )
        if verdict.recording_blocked:
            if not bypass_confirmation:
                QMessageBox.warning(self, "Recording blocked by disk space", verdict.reason)
            return False
        if verdict.requires_confirmation:
            if bypass_confirmation:
                return True
            title = (
                "Low disk space warning" if verdict.level == "warning"
                else "Disk space may not be enough"
            )
            choice = QMessageBox.question(
                self,
                title,
                f"{verdict.reason}\n\nStart recording anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            return choice == QMessageBox.StandardButton.Yes
        return True

    # ------------------------------------------------------------------
    # Window chrome: title, recording badge, read-only Settings, Adjust image panel
    # ------------------------------------------------------------------
    @staticmethod
    def _rec_badge_style(background: str) -> str:
        return (
            "QLabel { color: white; background-color: %s; border-radius: 9px;"
            " font-size: 13px; font-weight: bold; padding: 2px 10px; }" % background
        )

    def _rec_elapsed_text(self) -> str:
        started = self._rec_started_at
        seconds = int(max(0.0, time.monotonic() - started)) if started is not None else 0
        return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"

    def _update_window_title(self) -> None:
        """The one place that sets the title: idle, recording (with elapsed time) or paused for power."""
        if self.state == AppState.RECORDING:
            title = f"● REC {self._rec_elapsed_text()} — {APP_TITLE}"
        elif self._power_paused:
            title = f"{APP_TITLE} — Paused for power safety"
        else:
            title = APP_TITLE
        if self.windowTitle() != title:
            self.setWindowTitle(title)

    def _recording_size_bytes(self) -> int:
        """Bytes written so far by this session's files (video segments, wav, sidecars)."""
        paths = self._rec_session_paths
        if paths is None:
            return 0
        total = 0
        for folder in (paths.output_dir, paths.incomplete_dir):
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if entry.name.startswith(paths.basename) and entry.is_file():
                            # os.stat, not entry.stat(): on Windows the directory entry's size
                            # of a file still open for writing can lag behind.
                            try:
                                total += os.stat(entry.path).st_size
                            except OSError:
                                pass
            except OSError:
                continue
        return total

    # The size scan runs on the GUI thread and the output folder grows over a multi-day
    # recording, so it runs at most this often (the label text otherwise keeps the last value).
    RECORDING_SIZE_INTERVAL_S = 10.0

    def _update_recording_info(self) -> None:
        paths = self._rec_session_paths
        if self.state != AppState.RECORDING or paths is None:
            self.recording_info_label.setText("")
            self._rec_size_checked_at = None
            return
        now = time.monotonic()
        last = getattr(self, "_rec_size_checked_at", None)
        if last is not None and now - last < self.RECORDING_SIZE_INTERVAL_S:
            return
        self._rec_size_checked_at = now
        size = self._recording_size_bytes()
        shown = f"{size / 1e9:.2f} GB" if size >= 1e9 else f"{size / 1e6:.0f} MB"
        self.recording_info_label.setText(f"{paths.basename} · {shown}")

    def _update_recording_chrome(self) -> None:
        """Recording cues and locks: title, REC badge, read-only Settings, locked Adjust image panel."""
        if not hasattr(self, "adjust_panel"):
            return
        rec = self.state == AppState.RECORDING
        # The Settings pages and the image tuning controls were not reachable while recording
        # before either (the old setup panel was hidden): they are read-only now.
        self.settings_dialog.set_read_only(rec)
        self.adjust_panel_body.setEnabled(not rec)
        self.adjust_locked_note.setVisible(rec)
        self.start_label_button.setEnabled(rec)
        self.end_label_button.setEnabled(rec)
        self.status_label.setMaximumHeight(72 if rec else 16_777_215)
        self.record_button.setStyleSheet(
            "QPushButton { background-color: #c62828; color: white; font-weight: bold;"
            " border: 1px solid #8e1b1b; border-radius: 3px; padding: 3px 10px; }"
            "QPushButton:disabled { background-color: #d9a0a0; }" if rec else ""
        )
        if rec:
            if not self.rec_blink_timer.isActive():
                self._rec_started_at = time.monotonic()
                self._rec_blink_on = True
                self.rec_blink_timer.start()
            self.rec_indicator_label.setVisible(True)
        else:
            self.rec_blink_timer.stop()
            self._rec_started_at = None
            self._rec_session_paths = None
            self.rec_indicator_label.setVisible(False)
        self._toggle_rec_blink(flip=False)
        self._update_recording_info()
        self._update_window_title()

    def _toggle_rec_blink(self, flip: bool = True) -> None:
        """Once per timer tick: refresh the REC badge time and blink its dot so it stays noticeable."""
        if flip:
            self._rec_blink_on = not self._rec_blink_on
        self.rec_indicator_label.setText(f"● REC {self._rec_elapsed_text()}")
        self.rec_indicator_label.setStyleSheet(
            self._rec_badge_style("#c62828" if self._rec_blink_on else "#8e1b1b")
        )
        if flip:
            self._update_window_title()
            self._update_recording_info()

    # ------------------------------------------------------------------
    # Status chips: colour and text come from the state the detail widgets already show
    # ------------------------------------------------------------------
    def _chip_states(self) -> dict[str, tuple[str, str]]:
        """{chip key: (level, text)}; level is ok / warn / bad / off."""
        states: dict[str, tuple[str, str]] = {}
        slots = self._slots()
        if not slots:
            states["cameras"] = ("off", "Cameras: not detected")
        elif self.preview_running:
            fps = self.frame_rate_spin.value()
            states["cameras"] = (self._preview_health_level, f"Cameras: {len(slots)} · {fps:g} fps")
        else:
            states["cameras"] = ("ok", f"Cameras: {len(slots)} detected")

        recording = self.state == AppState.RECORDING
        mic_text = self.audio_label.text()
        if self.audio_input_combo.currentData() is None:
            states["microphone"] = ("off", "Microphone: off")
        elif recording and (self._session_audio is None or mic_text.startswith("Microphone: failed")):
            states["microphone"] = ("bad", "Microphone: failed")
        elif recording and "monitor unavailable" in mic_text:
            states["microphone"] = ("warn", "Microphone: no monitor")
        else:
            states["microphone"] = ("ok", "Microphone: recording" if recording else "Microphone: on")

        level = self._heartbeat_level
        if self._heartbeat_job_kind:
            hb_text = f"Heartbeat: {self._heartbeat_job_kind}…"
        else:
            hb_text = "Heartbeat: " + {"ok": "running", "warn": "check", "bad": "error", "off": "stopped"}[level]
        states["heartbeat"] = (level, hb_text)

        level = self._clock_level
        clock_text = "Clock server: " + {
            "ok": "ok", "warn": "check", "bad": "not running", "off": "unknown"}[level]
        if self._clock_clients is not None:
            clock_text += " · %d device%s" % (self._clock_clients, "" if self._clock_clients == 1 else "s")
        states["clock"] = (level, clock_text)

        states["disk"] = self._disk_state

        level = self._power_level
        states["power"] = (level, "Power: " + {
            "ok": "ok", "warn": "warning", "bad": "problem", "off": "n/a"}[level])

        if self.calibration_status is not None:
            ready = self.calibration_status.ready
            states["pose"] = ("ok", "3D pose: ready") if ready else ("warn", "3D pose: not ready")
        elif self._calibration_error:
            states["pose"] = ("warn", "3D pose: error")
        else:
            states["pose"] = ("off", "3D pose: n/a")
        return states

    def _update_status_chips(self) -> None:
        """Refresh every chip; show the detail of a chip that just turned red when none is open."""
        if not hasattr(self, "_chip_detail_widgets") or not hasattr(self, "cameras") or not hasattr(self, "state"):
            return
        for key, (level, text) in self._chip_states().items():
            chip = self.status_chips[key]
            if chip.level != level or chip.chip_text != text:
                chip.set_state(level, text)
            if level == "bad":
                if self._chip_selected is None and key not in self._chip_auto_shown:
                    self._chip_auto_shown.add(key)
                    self._select_chip(key)
            else:
                self._chip_auto_shown.discard(key)

    def _select_chip(self, key: str | None) -> None:
        """Show the detail widget of chip `key` (None hides the details area)."""
        self._chip_selected = key
        for chip_key, chip in self.status_chips.items():
            chip.setChecked(chip_key == key)
        for chip_key, widget in self._chip_detail_widgets.items():
            widget.setVisible(chip_key == key)
        self.chip_details_frame.setVisible(key is not None)

    def _on_chip_clicked(self, key: str) -> None:
        self._select_chip(None if self._chip_selected == key else key)

    def _set_adjust_panel_open(self, open_: bool) -> None:
        self.adjust_panel.setVisible(open_)
        self.adjust_image_button.setChecked(open_)

    def _on_adjust_image_clicked(self, _checked: bool = False) -> None:
        """The Adjust image button toggles the side panel."""
        self._set_adjust_panel_open(not self.adjust_panel.isVisibleTo(self))

    def _auto_setup_board(self) -> cal_core.BoardConfig:
        """Board A as the current setup recorded it (measured size), else A-big at its measured size."""
        setup = self._calibration_store.current_setup()
        if setup is not None and setup.board:
            try:
                return cal_core.BoardConfig.from_dict(setup.board)
            except (KeyError, TypeError, ValueError):
                pass
        return cal_core.with_measured_square(cal_core.BOARD_PRESETS[cal_core.A_BIG_PRESET],
                                             cal_core.default_measured_mm(cal_core.A_BIG_PRESET))

    def _on_auto_setup_clicked(self) -> None:
        if self.state != AppState.PREVIEWING or self._auto_setup_job is not None:
            return
        board = self._auto_setup_board()
        cameras = [(slot.label, slot.serial, slot.controller) for slot in self._slots()]
        if not cameras:
            return
        setup = self._calibration_store.current_setup()
        targets = auto_setup.targets_from_reference(
            auto_setup.load_reference(self._calibration_store.root, None if setup is None else setup.id))
        uses = "the reference boards" if len(targets) == len(cameras) else (
            "board A" if not targets else "the reference boards (board A where none is stored)")
        self.auto_setup_label.setText(f"Setting the cameras from {uses}…")
        self._auto_setup_job = self._auto_setup_pool.submit(
            auto_setup.auto_setup_cameras, cameras, board, DEFAULT_EXPOSURE_US, targets=targets)
        self._update_camera_tuning_widgets_enabled()
        self._auto_setup_timer.start()

    def _poll_auto_setup(self) -> None:
        job = self._auto_setup_job
        if job is None or not job.done():
            return
        self._auto_setup_timer.stop()
        self._auto_setup_job = None
        try:
            setup = self._calibration_store.current_setup()
            reference = auto_setup.load_reference(self._calibration_store.root, None if setup is None else setup.id)
            ok, text = auto_setup.summary(job.result(), reference)
            if not ok:
                text = "Auto setup incomplete. " + text
        except Exception as exc:  # a camera dropped out mid-way
            text = f"Auto setup failed: {exc}"
        self.auto_setup_label.setText(text)
        self._sync_auto_mode_combos_from_camera()
        self._sync_image_sliders_from_camera()
        self._update_camera_tuning_widgets_enabled()

    def _on_auto_mode_changed(self, node: str, entry_name: str) -> None:
        meta = self._auto_mode_meta.get(node)
        if meta is None or not meta["combo"].isEnabled() or not entry_name:
            return
        self.camera.set_enum_param(node, entry_name)
        # Auto mode governs the paired slider (ExposureAuto -> ExposureTime,
        # GainAuto -> Gain): re-sync so it reflects whatever the camera
        # actually holds now, and is only editable when mode is "Off".
        self._sync_image_sliders_from_camera()

    def _on_image_slider_changed(self, node: str, slider_value: int) -> None:
        meta = self._slider_meta.get(node)
        if meta is None:
            return
        sl = meta["slider"]
        if not sl.isEnabled():
            return
        mn, mx = float(meta["min"]), float(meta["max"])
        steps = float(meta["steps"])
        if mx <= mn or steps <= 0:
            return
        value = mn + (slider_value / steps) * (mx - mn)
        meta["label"].setText(self._format_image_value(node, value))
        self.camera.set_image_param(node, value)

    @staticmethod
    def _format_image_value(node: str, value: float) -> str:
        # Exposure in whole µs, so a typed 8000 reads back as "8000".
        return f"{value:.0f}" if node == "ExposureTime" else f"{value:.4g}"

    def _read_image_param(self, node: str) -> float | None:
        if node == "ExposureTime":
            limits = self.camera.get_exposure_time_limits()
        else:
            limits = self.camera.get_image_param_limits(node)
        return None if limits is None else float(limits[2])

    def _on_image_value_typed(self, node: str) -> None:
        """Apply a value typed in the box next to a slider, then show what the
        camera actually holds (it clamps to its range and may round to its
        increment) and move the slider to match."""
        meta = self._slider_meta.get(node)
        if meta is None or not meta["slider"].isEnabled():
            return
        box, sl = meta["label"], meta["slider"]
        mn, mx = float(meta["min"]), float(meta["max"])
        try:
            value = float(box.text().strip().replace(",", "."))
        except ValueError:
            value = None
        if value is not None and mx > mn:
            self.camera.set_image_param(node, min(mx, max(mn, value)))
        actual = self._read_image_param(node)
        if actual is None:
            return
        box.setText(self._format_image_value(node, actual))
        if mx > mn:
            t = (actual - mn) / (mx - mn)
            sl.blockSignals(True)
            sl.setValue(int(round(min(1.0, max(0.0, t)) * float(meta["steps"]))))
            sl.blockSignals(False)

    # Sliders whose value the camera will silently override while the
    # paired Auto mode isn't "Off" -- see _on_auto_mode_changed.
    _AUTO_MODE_FOR_SLIDER = {"ExposureTime": "ExposureAuto", "Gain": "GainAuto"}

    def _slider_can_tune(self, node: str, acquiring: bool) -> bool:
        if not acquiring:
            return False
        auto_node = self._AUTO_MODE_FOR_SLIDER.get(node)
        if auto_node is None:
            return True
        auto_meta = self._auto_mode_meta.get(auto_node)
        if auto_meta is None or not auto_meta["combo"].isEnabled():
            return True
        return auto_meta["combo"].currentText() == "Off"

    def _sync_image_sliders_from_camera(self) -> None:
        """Read limits from the open camera and align sliders (call after preview starts)."""
        steps = self._image_slider_resolution
        for node, meta in self._slider_meta.items():
            sl = meta["slider"]
            lbl = meta["label"]
            caption = meta.get("range_caption")
            if node == "ExposureTime":
                limits = self.camera.get_exposure_time_limits()
            else:
                limits = self.camera.get_image_param_limits(node)
            if limits is None:
                meta["supported"] = False
                sl.blockSignals(True)
                sl.setEnabled(False)
                lbl.setEnabled(False)
                lbl.setText("N/A")
                sl.blockSignals(False)
                if caption is not None:
                    caption.setText("")
                continue
            mn, mx, cur = limits
            meta["min"], meta["max"] = mn, mx
            meta["steps"] = steps
            meta["supported"] = True
            sl.blockSignals(True)
            sl.setRange(0, steps)
            if mx <= mn:
                sl.setEnabled(False)
                lbl.setEnabled(False)
                lbl.setText(self._format_image_value(node, cur))
            else:
                acquiring = self.state in (
                    AppState.PREVIEWING,
                    AppState.RECORDING,
                )
                sl.setEnabled(self._slider_can_tune(node, acquiring))
                lbl.setEnabled(sl.isEnabled())
                t = (cur - mn) / (mx - mn)
                sl.setValue(int(round(min(1.0, max(0.0, t)) * steps)))
                lbl.setText(self._format_image_value(node, cur))
            if caption is not None:
                fps = self.camera.get_acquisition_frame_rate()
                caption.setText(
                    f"Range limited by frame rate: {mn/1000:.2f}–{mx/1000:.2f} ms "
                    f"at {fps:.1f} fps (90% of the {1000/fps:.2f} ms frame period)."
                )
            sl.blockSignals(False)

    def _sync_auto_mode_combos_from_camera(self) -> None:
        """Read ExposureAuto/GainAuto options + current entry (call after preview starts)."""
        for node, meta in self._auto_mode_meta.items():
            combo = meta["combo"]
            result = self.camera.get_enum_param(node)
            combo.blockSignals(True)
            if result is None:
                combo.clear()
                combo.setEnabled(False)
            else:
                current, entries = result
                if [combo.itemText(i) for i in range(combo.count())] != entries:
                    combo.clear()
                    combo.addItems(entries)
                combo.setCurrentText(current)
                can_tune = self.state in (AppState.PREVIEWING, AppState.RECORDING)
                combo.setEnabled(can_tune)
            combo.blockSignals(False)

    def _sync_frame_rate_from_camera(self) -> None:
        """Read the cameras' frame-rate range/current and fill the spin box.

        With several cameras the range is what ALL of them support, so one
        value is always valid everywhere.
        """
        spin = self.frame_rate_spin
        controllers = [slot.controller for slot in self._slots()] or [self.camera]
        all_limits = [controller.get_frame_rate_limits() for controller in controllers]
        shared = intersect_ranges(all_limits)
        if shared is None:
            spin.blockSignals(True)
            spin.setEnabled(False)
            spin.blockSignals(False)
            self.frame_rate_hint.setText("Frame rate not adjustable on this camera.")
            return
        mn, mx = shared
        own = self.camera.get_frame_rate_limits()
        cur = min(mx, max(mn, own[2] if own is not None else mn))
        spin.blockSignals(True)
        spin.setRange(mn, mx)
        spin.setValue(cur)
        spin.blockSignals(False)
        self._update_frame_rate_widget_enabled()
        self.frame_rate_hint.setStyleSheet("color: #555; font-size: 11px;")
        who = "Cameras support" if len(controllers) > 1 else "Camera supports"
        self.frame_rate_hint.setText(
            f"{who} {mn:.1f}–{mx:.1f} fps. Current rate: {cur:.1f} fps "
            f"(also sets AVI playback speed)."
        )

    def _update_frame_rate_ceiling_hint(self, ceiling_fps: float | str | None) -> None:
        """Warn once a second if the camera can no longer sustain the requested
        rate -- e.g. ExposureTime has grown too long for the target fps.
        """
        if ceiling_fps is None or ceiling_fps == "" or not hasattr(self, "frame_rate_spin"):
            return
        requested = self.frame_rate_spin.value()
        ceiling = float(ceiling_fps)
        if ceiling + 0.5 < requested:
            self.frame_rate_hint.setStyleSheet("color: #b00020; font-size: 11px; font-weight: 600;")
            self.frame_rate_hint.setText(
                f"Camera can only sustain ~{ceiling:.1f} fps right now (requested "
                f"{requested:.1f} fps) -- check exposure/gain mode below."
            )
        else:
            self.frame_rate_hint.setStyleSheet("color: #555; font-size: 11px;")
            self.frame_rate_hint.setText(
                f"Current rate: {requested:.1f} fps (also sets AVI playback speed). "
                f"Max sustainable right now: {ceiling:.1f} fps."
            )

    def _on_frame_rate_changed(self, value: float) -> None:
        if not self.frame_rate_spin.isEnabled():
            return
        if self.cameras is not None:
            previous = {
                slot.serial: slot.controller.get_acquisition_frame_rate() for slot in self._slots()
            }
            results = self.cameras.broadcast("set_frame_rate", float(value))
            rejected = [r.slot.label for r in results if not (r.ok and r.value)]
            if rejected:
                # One camera refused (e.g. it is mid-recovery): put the ones that
                # accepted back, so every camera keeps sharing one rate.
                for r in results:
                    if r.ok and r.value:
                        r.slot.controller.set_frame_rate(previous[r.slot.serial])
                self.frame_rate_spin.blockSignals(True)
                self.frame_rate_spin.setValue(previous.get(self.camera.serial, value))
                self.frame_rate_spin.blockSignals(False)
                self.status_label.setText(
                    f"Frame rate NOT changed to {float(value):.1f} fps: "
                    + ", ".join(rejected) + " did not accept it."
                )
                return
        else:
            if not self.camera.set_frame_rate(float(value)):
                return
            rejected = []
        actual = self.camera.get_acquisition_frame_rate()
        # Camera may snap to a nearby achievable rate; reflect what it accepted.
        if abs(actual - float(value)) > 0.05:
            self.frame_rate_spin.blockSignals(True)
            self.frame_rate_spin.setValue(actual)
            self.frame_rate_spin.blockSignals(False)
        message = f"Frame rate set to {actual:.1f} fps (also sets AVI playback speed)."
        if self._is_multi_camera():
            message = "Frame rate set: " + ", ".join(
                f"{slot.label} {slot.controller.get_acquisition_frame_rate():.1f} fps"
                for slot in self._slots()
            ) + " (also sets AVI playback speed)."
        if rejected:
            message += " NOT applied to: " + ", ".join(rejected) + "."
        self.frame_rate_hint.setText(message)
        # The backend may have just clamped ExposureTime to fit the new
        # frame period (see CameraController._clamp_exposure_to_frame_period)
        # -- refresh the slider so it doesn't show a stale, now-wrong value.
        self._sync_image_sliders_from_camera()
        self._apply_compression_default_for_fps(actual)
        self._apply_exposure_auto_lock_for_fps(actual)

    def _on_compression_toggled(self, checked: bool) -> None:
        if not self.compression_checkbox.isEnabled():
            return
        # Only reached for a genuine click -- programmatic changes elsewhere
        # always go through blockSignals(). From here on the user's choice
        # sticks; the fps-based default stops touching this checkbox.
        self._compression_manually_set = True
        if not self._set_compression_on_all(checked):
            # Refused (recording started between the click and here) --
            # put the checkbox back without re-entering this handler.
            self.compression_checkbox.blockSignals(True)
            self.compression_checkbox.setChecked(not checked)
            self.compression_checkbox.blockSignals(False)

    def _apply_compression_default_for_fps(self, fps: float) -> None:
        """Suggest compression on/off based on fps -- a starting point
        only. Once the user has touched the checkbox directly this
        session, their choice sticks and this stops overriding it.
        """
        if self._compression_manually_set:
            return
        desired = suggested_compression(max(1, len(self._slots())), fps)
        if self.compression_checkbox.isChecked() != desired:
            if self._set_compression_on_all(desired):
                self.compression_checkbox.blockSignals(True)
                self.compression_checkbox.setChecked(desired)
                self.compression_checkbox.blockSignals(False)

    def _apply_exposure_auto_lock_for_fps(self, fps: float) -> None:
        """Force Exposure mode to Off and lock the dropdown at/above
        EXPOSURE_AUTO_LOCK_MIN_FPS -- no user override, unlike
        _apply_compression_default_for_fps. See that constant's comment
        for why: ExposureAuto gives no guarantee of fitting the frame
        period, and our own exposure-clamp can't act while it's engaged.
        """
        self._exposure_auto_locked = fps >= EXPOSURE_AUTO_LOCK_MIN_FPS
        auto_meta = self._auto_mode_meta.get("ExposureAuto")
        if auto_meta is None:
            return
        combo = auto_meta["combo"]
        if self._exposure_auto_locked:
            combo.setToolTip(
                f"Locked to Off at {fps:.0f} fps (>= {EXPOSURE_AUTO_LOCK_MIN_FPS:.0f} fps): "
                "auto exposure isn't guaranteed to fit the frame period."
            )
            # EVERY camera, every time: the combo shows only the camera the
            # controls point at, so "it already reads Off" says nothing about
            # the others, and a camera left on auto exposure at >= 30 fps is
            # exactly the failure this lock exists to prevent.
            self._call_on_all_cameras("set_enum_param", "ExposureAuto", "Off")
            if combo.count() > 0 and combo.currentText() != "Off":
                combo.blockSignals(True)
                combo.setCurrentText("Off")
                combo.blockSignals(False)
                self._sync_image_sliders_from_camera()
        else:
            combo.setToolTip("")
        self._update_camera_tuning_widgets_enabled()

    def _update_frame_rate_widget_enabled(self) -> None:
        """Adjustable only while previewing — locked when idle or recording."""
        if not hasattr(self, "frame_rate_spin"):
            return
        self.frame_rate_spin.setEnabled(self.state == AppState.PREVIEWING)
        # Same lock as frame rate: changing codec only makes sense before
        # the next segment writer opens, not mid-recording.
        if hasattr(self, "compression_checkbox"):
            self.compression_checkbox.setEnabled(self.state == AppState.PREVIEWING)

    def _update_camera_tuning_widgets_enabled(self) -> None:
        if hasattr(self, "auto_setup_button"):
            self.auto_setup_button.setEnabled(
                self.state == AppState.PREVIEWING and self._auto_setup_job is None)
        if not self._slider_meta:
            return
        acquiring = self.state in (AppState.PREVIEWING, AppState.RECORDING)
        if hasattr(self, "camera_tuning_hint"):
            self.camera_tuning_hint.setVisible(not acquiring)
        for node, meta in self._auto_mode_meta.items():
            can_enable = acquiring and meta["combo"].count() > 0
            if node == "ExposureAuto" and self._exposure_auto_locked:
                can_enable = False
            meta["combo"].setEnabled(can_enable)
        for node, meta in self._slider_meta.items():
            sl = meta["slider"]
            if not meta.get("supported"):
                sl.setEnabled(False)
                meta["label"].setEnabled(False)
                continue
            sl.setEnabled(self._slider_can_tune(node, acquiring))
            meta["label"].setEnabled(sl.isEnabled())

    def _stop_mic_preview(self) -> None:
        if self._mic_preview is not None:
            try:
                self._mic_preview.stop()
            except Exception as exc:
                print("Error stopping mic preview:", exc)
            self._mic_preview = None
        self._mic_preview_active = False
        self.audio_level_bar.setValue(0)

    def _on_audio_input_device_changed(self, _index: int | None = None) -> None:
        if self._mic_preview_active:
            self._stop_mic_preview()
        self._apply_state()

    def _on_audio_output_device_changed(self, _index: int | None = None) -> None:
        if self._mic_preview_active:
            self._stop_mic_preview()
        self._apply_state()

    def _on_audio_monitor_changed(self, _state: int | None = None) -> None:
        if self._mic_preview_active:
            self._stop_mic_preview()
        self._apply_state()

    def on_mic_preview_clicked(self) -> None:
        if self.state == AppState.RECORDING:
            return
        if self._mic_preview_active:
            self._stop_mic_preview()
            self.audio_label.setText(
                "Microphone: scan and choose a device, or leave as no audio."
            )
            self._apply_state()
            return
        dev = self.audio_input_combo.currentData()
        if dev is None:
            return
        out_dev = self.audio_output_combo.currentData()
        self._mic_preview = MicLevelPreview()
        try:
            self._mic_preview.start(
                int(dev),
                monitor=self.audio_monitor_checkbox.isChecked(),
                output_device=int(out_dev) if out_dev is not None else None,
            )
            self._mic_preview_active = True
            self.audio_label.setText("Microphone: preview active (no file saved).")
            QTimer.singleShot(450, self._notify_preview_listen_status)
        except Exception as exc:
            self._mic_preview = None
            self._mic_preview_active = False
            print(f"Mic preview failed: {exc}")
            self.audio_label.setText(f"Mic preview failed: {exc}")
        self._apply_state()

    def _notify_preview_listen_status(self) -> None:
        """If user wanted hear-through but monitor failed, explain in the UI."""
        if not self._mic_preview_active or self._mic_preview is None:
            return
        if not self.audio_monitor_checkbox.isChecked():
            return
        if self._mic_preview.had_duplex_output:
            return
        self.audio_label.setText(
            "Mic preview: level only — hear-through did not open. "
            "Turn the checkbox on, set the OS default output to your headphones, "
            "raise system/app volume, then stop preview and start again."
        )

    def _reset_label_marker_session(self) -> None:
        """Reset label feedback when a new recording starts."""
        self.label_last_event.setText("—")
        self._label_pair_counts.clear()
        self._open_label_ids.clear()
        self._update_label_pair_counter()

    def _record_label_pair_event(self, label_event: str, adl_id) -> bool:
        """Track valid start/end pairs and return whether one just completed."""
        if adl_id is None:
            return False
        if label_event == "label_start":
            self._open_label_ids.add(adl_id)
            return False
        if adl_id not in self._open_label_ids:
            return False

        self._open_label_ids.remove(adl_id)
        self._label_pair_counts[adl_id] = self._label_pair_counts.get(adl_id, 0) + 1
        self._update_label_pair_counter()
        return True

    def _reset_label_marker_panel_style(self) -> None:
        self.label_marker_frame.setStyleSheet(self._label_frame_base_style)

    def _flash_label_marker_panel(self, label_event: str) -> None:
        if label_event == "label_start":
            self.label_marker_frame.setStyleSheet(
                "QFrame#labelMarkerFrame { border: 2px solid #2e7d32; border-radius: 4px; "
                "padding: 4px 8px; background: #c8e6c9; }"
            )
        else:
            self.label_marker_frame.setStyleSheet(
                "QFrame#labelMarkerFrame { border: 2px solid #e65100; border-radius: 4px; "
                "padding: 4px 8px; background: #ffe0b2; }"
            )
        QTimer.singleShot(220, self._reset_label_marker_panel_style)

    def _append_label_marker_activity(
        self,
        label_event: str,
        adl_id,
        adl_label: str | None,
    ) -> None:
        if label_event == "label_start":
            verb = "START"
        else:
            verb = "END"
        if adl_id is None:
            name = "(no ADL)"
        else:
            name = (adl_label or "").strip() or f"ID {adl_id}"
        self.label_last_event.setText(f"{verb} — {name}")
        self._flash_label_marker_panel(label_event)

    def _notify_recording_monitor_status(self, wav_path: str) -> None:
        """had_duplex_output is set on a background thread; re-check after open."""
        if self.state != AppState.RECORDING:
            return
        if self._session_audio is None:
            return
        if not self.audio_monitor_checkbox.isChecked():
            return
        if self._session_audio.had_duplex_output:
            self.audio_label.setText(f"Microphone: recording to {wav_path}")
            return
        self.audio_label.setText(
            f"Microphone: recording to {wav_path} (monitor unavailable — "
            "check Windows sound output device / exclusive mode)."
        )

    def _update_mic_level_bar(self) -> None:
        if self._mic_preview_active and self._mic_preview is not None:
            self.audio_level_bar.setValue(self._mic_preview.level_0_100())
        elif self.state == AppState.RECORDING and self._session_audio is not None:
            self.audio_level_bar.setValue(self._session_audio.level_0_100())
        else:
            v = self.audio_level_bar.value()
            if v > 0:
                self.audio_level_bar.setValue(max(0, v - 14))

    # ------------------------------------------------------------------
    # Cameras: detection, grouping, per-camera GUI state
    # ------------------------------------------------------------------
    @property
    def camera(self) -> CameraController:
        """The camera the tuning controls act on (the primary until another is picked)."""
        if self.cameras is not None:
            slot = self.cameras.slot_for_serial(self._tuning_serial) or self.cameras.default_slot
            return slot.controller
        return self._placeholder_camera

    def _slots(self) -> list[CameraSlot]:
        return self.cameras.slots if self.cameras is not None else []

    def _is_multi_camera(self) -> bool:
        return len(self._slots()) > 1

    def _call_on_all_cameras(self, method_name: str, *args) -> bool:
        """Call controller.<method_name>(*args) on every camera; True only if all accepted."""
        if self.cameras is None:
            return bool(getattr(self._placeholder_camera, method_name)(*args))
        results = self.cameras.broadcast(method_name, *args)
        return all(r.ok and bool(r.value) for r in results)

    def _set_compression_on_all(self, enabled: bool) -> bool:
        """Change the codec on every camera, or on none: if one refuses (it is
        still closing its last recording), the ones that accepted go back."""
        slots = self._slots()
        if not slots:
            return bool(self._placeholder_camera.set_compression_enabled(enabled))
        previous = {slot.serial: slot.controller.get_compression_enabled() for slot in slots}
        results = self.cameras.broadcast("set_compression_enabled", enabled)
        if all(r.ok and r.value for r in results):
            return True
        for r in results:
            if r.ok and r.value:
                r.slot.controller.set_compression_enabled(previous[r.slot.serial])
        return False

    def _refresh_compression_hint(self) -> None:
        self.compression_hint.setText(describe_policy(max(1, len(self._slots()))))

    def _clear_camera_group(self) -> None:
        self.cameras = None
        self._slot_rt = {}
        self._tuning_serial = None
        self.tuning_camera_row.setVisible(False)
        self._rebuild_preview_tiles()
        self._refresh_compression_hint()

    def _install_camera_group(self, selection) -> None:
        slots = [
            CameraSlot(
                CameraController(serial=cam.serial, tag=cam.tag),
                serial=cam.serial,
                model=cam.model,
                tag=cam.tag,
                is_primary=cam.is_primary,
            )
            for cam in selection.bound
        ]
        self.cameras = CameraGroup(slots)
        self._tuning_serial = self.cameras.default_slot.serial
        self._rebuild_preview_tiles()
        self.tuning_camera_combo.blockSignals(True)
        self.tuning_camera_combo.clear()
        for slot in slots:
            self.tuning_camera_combo.addItem(slot.label, slot.serial)
        self.tuning_camera_combo.setCurrentIndex(
            max(0, self.tuning_camera_combo.findData(self._tuning_serial))
        )
        self.tuning_camera_combo.blockSignals(False)
        self.tuning_camera_row.setVisible(len(slots) > 1)
        self._refresh_compression_hint()

    # ------------------------------------------------------------------
    # 3D calibration status (backend.calibration_store; never blocks recording)
    # ------------------------------------------------------------------
    def _refresh_calibration_status(self) -> None:
        """Re-read the stored calibrations and show whether 3D pose is available."""
        self._compute_calibration_status()
        self._update_status_chips()

    def _compute_calibration_status(self) -> None:
        self._calibration_error = None
        slots = self._slots()
        if not slots:
            self.calibration_status = None
            self.calibration_bar.show_idle()
            return
        if len(slots) < 2:
            # A one-camera setup behaves exactly as before 3D existed: neutral line, no snapshot file.
            self.calibration_status = None
            self.calibration_bar.show_idle("3D pose: needs two cameras")
            return
        try:
            now = datetime.now()
            statuses = {}
            for slot in slots:
                fingerprint = slot.controller.get_sensor_fingerprint() if self.preview_running else None
                statuses[slot.serial] = assess_camera(
                    slot.serial,
                    slot.label,
                    self._calibration_store.current_intrinsics(slot.serial),
                    fingerprint,
                    now,
                    live_rms_px=self._calibration_live_rms.get(slot.serial),
                )
            self.calibration_status = assess_session(
                [(slot.serial, slot.label) for slot in slots],
                statuses,
                self._calibration_store.current_setup(),
                setup_valid_since=self._cameras_detected_at,
                moved=self._calibration_moved or None,
            )
        except Exception as exc:  # a broken calibration folder must never break the recorder
            print(f"[calibration] status check failed: {exc}")
            self.calibration_status = None
            self._calibration_error = str(exc)
            self.calibration_bar.show_idle(f"3D pose: could not read calibrations ({exc})")
            return
        self.calibration_bar.show_status(self.calibration_status)

    def _write_calibration_snapshot(self, basename_path: Path) -> None:
        """<basename>_calibration.json next to the video: the 3D status at start and the records behind it."""
        if self.calibration_status is None and self._calibration_error is None:
            return
        path = basename_path.with_name(f"{basename_path.name}_calibration.json")
        try:
            if self.calibration_status is None:  # the recording still says what went wrong
                snapshot = failed_snapshot(self._calibration_error)
            else:
                snapshot = session_snapshot(
                    self._calibration_store, [slot.serial for slot in self._slots()], self.calibration_status
                )
            write_session_snapshot(path, snapshot)
        except Exception as exc:  # recording goes on; the status line already says what is known
            print(f"[calibration] could not write {path}: {exc}")

    def _open_calibration_window(self) -> None:
        if self.cameras is None:
            return
        window = self._calibration_window
        if window is not None and not window.isVisible():
            # Hidden but still referenced (e.g. dismissed with Esc): stop its
            # threads before it is replaced, never leave it running unseen.
            self._close_calibration_window()
            window = None
        if window is None:
            window = CalibrationWindow(
                self,
                self._slots(),
                self._calibration_store,
                ensure_preview=self._ensure_preview_for_calibration,
                on_saved=self._on_calibration_saved,
            )
            window.finished.connect(lambda _result, w=window: self._calibration_window_finished(w))
            self._calibration_window = window
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_calibration_saved(self) -> None:
        """A calibration or setup was just saved: earlier live results refer to the old records."""
        self._move_hysteresis.reset()
        self._calibration_moved = {}
        self._calibration_live_rms = {}
        self._refresh_calibration_status()

    # -- live reference-board check ------------------------------------------
    def _reference_targets(self):
        slots = self._slots()
        if len(slots) < 2 or not self.preview_running:
            return []
        setup = self._calibration_store.current_setup()
        intrinsics = {slot.serial: self._calibration_store.current_intrinsics(slot.serial) for slot in slots}
        return targets_from(setup, intrinsics)

    def _measure_reference_boards(self) -> dict:
        """Blocking (~0.5 s): average a few frames of each camera's reference board. Worker thread."""
        controllers = {slot.serial: slot.controller for slot in self._slots()}
        targets = [t for t in self._reference_targets() if t.serial in controllers]
        return measure_references(targets, lambda serial: controllers[serial].get_latest_frame())

    def _apply_reference_results(self, results: dict) -> None:
        """GUI thread: fold one round of results into the moved/suspect state and the status line."""
        if self._move_hysteresis.update(results):
            self._calibration_moved = dict(self._move_hysteresis.state)
            self._calibration_live_rms = dict(self._move_hysteresis.suspect_rms)
            moved = [slot.label for slot in self._slots() if self._calibration_moved.get(slot.serial)]
            if moved:
                print(f"[calibration] camera moved since the setup: {', '.join(moved)}")
            self._refresh_calibration_status()

    def _reference_check_tick(self) -> None:
        job = self._reference_job
        if job is not None:
            if not job.done():
                return
            self._reference_job = None
            try:
                self._apply_reference_results(job.result())
            except Exception as exc:  # informational only: never disturb preview or recording
                print(f"[calibration] reference check failed: {exc}")
        if len(self._slots()) < 2 or not self.preview_running:
            return
        try:
            self._reference_job = self._reference_pool.submit(self._measure_reference_boards)
        except RuntimeError:  # pool shut down (closing)
            self._reference_job = None

    def _calibration_window_finished(self, window) -> None:
        if self._calibration_window is not window:
            return  # closed by the app (Detect, recording start, replaced): the caller refreshes if it needs to
        self._calibration_window = None
        self._refresh_calibration_status()

    def _close_calibration_window(self) -> None:
        window, self._calibration_window = self._calibration_window, None
        if window is None:
            return
        try:
            # Directly, not through close(): closing a hidden dialog does not
            # deliver a closeEvent, and this is what keeps detection off during a recording.
            window._shutdown()
            window.close()
        except RuntimeError as exc:  # the Qt object is already gone
            print(f"[calibration] closing the calibration window: {exc}")

    def _ensure_preview_for_calibration(self) -> bool:
        """The Calibration window reads live frames: start Preview if it is not running."""
        if not self.preview_running and self.state == AppState.CAMERA_DETECTED:
            self.on_preview_clicked()
        return self.preview_running

    def _rebuild_preview_tiles(self) -> None:
        """One tile (and one diagnostics accumulator + logger) per camera."""
        while self.preview_layout.count():
            widget = self.preview_layout.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        slots = self._slots()
        if not slots:
            self.preview_layout.addWidget(CameraPreviewTile())
            return
        multi = len(slots) > 1
        self._slot_rt = {}
        for slot in slots:
            tile = CameraPreviewTile(min_size=(320, 240) if multi else (480, 320))
            tile.set_caption(slot.label)
            tile.set_caption_visible(multi)
            self.preview_layout.addWidget(tile)
            self._slot_rt[slot.serial] = _SlotRuntime(
                tile=tile,
                diagnostics=PreviewDiagnosticsAccumulator(),
                logger=AsyncDiagnosticsCsvLogger(),
            )

    def _on_tuning_camera_changed(self, index: int) -> None:
        serial = self.tuning_camera_combo.itemData(index)
        if serial is None or serial == self._tuning_serial:
            return
        self._tuning_serial = serial
        if self.preview_running:
            self._sync_auto_mode_combos_from_camera()
            self._sync_image_sliders_from_camera()
            # The combo sync re-enables the dropdown from the new camera's
            # state; put the lock back.
            self._apply_exposure_auto_lock_for_fps(self.camera.get_acquisition_frame_rate())

    def _reset_all_diagnostics(self) -> None:
        for slot in self._slots():
            rt = self._slot_rt[slot.serial]
            rt.diagnostics.reset(slot.controller.get_acquisition_stats())
            rt.backlog.reset()
            rt.mjpeg_behind.reset()

    def _apply_camera_selection(self, discovered, selection) -> tuple[bool, str]:
        """(found, status message) for a Detect click; installs the camera group on success."""
        if not selection.bound:
            self._clear_camera_group()
            message = format_camera_summary(selection)
            if selection.warnings:
                message += "\n" + "\n".join(f"Warning: {w}" for w in selection.warnings)
            return False, message
        if selection.missing:
            # A configured camera is absent: a manual start is refused rather than
            # quietly recording with fewer cameras than asked for. (An unattended
            # power-resume records with whatever is present; it never passes here.)
            self._clear_camera_group()
            return False, (
                format_camera_summary(selection)
                + " Check the connection or Settings > Recording > Cameras."
            )
        self._install_camera_group(selection)
        if len(selection.bound) == 1:
            cam = selection.bound[0]
            vendor = next((d.vendor for d in discovered if d.serial == cam.serial), "")
            message = f"Camera: {vendor} {cam.model} (S/N: {cam.serial})"
        else:
            message = format_camera_summary(selection)
        if selection.warnings:
            message += "\n" + "\n".join(f"Warning: {w}" for w in selection.warnings)
        if selection.notes:
            message += "\n" + "\n".join(f"Note: {n}" for n in selection.notes)
        return True, message

    def on_detect_clicked(self):
        if self.state not in (AppState.IDLE, AppState.CAMERA_DETECTED):
            return
        self._close_calibration_window()  # it holds the previous cameras

        self.status_label.setText("Detecting camera...")
        try:
            discovered = enumerate_cameras()
            selection = select_cameras(discovered, parse_serials_env(self._effective_env()))
        except Exception as exc:
            self._clear_camera_group()
            found, message = False, f"Error: could not list cameras ({exc})"
        else:
            found, message = self._apply_camera_selection(discovered, selection)
        self.status_label.setText(message)

        if found:
            self.state = AppState.CAMERA_DETECTED
            # Cameras may have been re-mounted before this Detect: an older setup
            # only counts again once the live fixed-board check confirms it.
            self._cameras_detected_at = datetime.now()
        else:
            self.state = AppState.IDLE
        self._calibration_moved = {}
        self._calibration_live_rms = {}
        self._move_hysteresis.reset()

        self._apply_state()
        self._refresh_calibration_status()

    def on_preview_clicked(self):
        if not self.preview_running:
            if self.cameras is None:
                self.status_label.setText("Detect a camera first.")
                return
            result = self.cameras.start_all()
            self.status_label.setText(result.message)
            if not result.ok:
                return

            # This controls PREVIEW redraw rate, NOT camera fps. Redrawing faster
            # than the camera produces frames just burns GUI-thread time on
            # repeated smooth-scaled repaints and makes the UI feel laggy.
            # 33 ms ~ 30 fps matches the default capture rate.
            self.timer.start(33)
            self.preview_diagnostics_timer.start(1000)
            self.preview_running = True
            for rt in self._slot_rt.values():
                rt.last_seq = None
            self._reset_all_diagnostics()
            self.preview_health_label.setText("Preview pipeline: measuring…")
            self._preview_health_level = "ok"
            self.preview_button.setText("Stop preview")
            self.state = AppState.PREVIEWING
            self._apply_state()
            # Fresh session: let the fps-based default pick the checkbox
            # again rather than carrying over a manual choice from before.
            self._compression_manually_set = False
            self._sync_auto_mode_combos_from_camera()
            self._sync_image_sliders_from_camera()
            self._sync_frame_rate_from_camera()
            self._apply_compression_default_for_fps(self.camera.get_acquisition_frame_rate())
            self._apply_exposure_auto_lock_for_fps(self.camera.get_acquisition_frame_rate())
            self._refresh_calibration_status()


        else:
            # Only allow stopping preview when NOT recording
            if self.state == AppState.RECORDING:
                return  # safety, shouldn't happen if buttons are disabled correctly
            self.timer.stop()
            self.preview_diagnostics_timer.stop()
            self._stop_preview_diagnostics_logging()
            result = self.cameras.stop_all()
            if not result.ok:
                print(f"[camera] stop() deferred cleanup: {result.message}")
            self.preview_running = False
            for slot in self._slots():
                rt = self._slot_rt[slot.serial]
                rt.tile.clear()
                rt.tile.set_caption(slot.label)
                rt.last_seq = None
            self.preview_health_label.setText("Preview pipeline: waiting for preview")
            self.status_label.setText("Preview stopped.")
            self.frame_rate_hint.setText(
                "Start preview to read the camera's supported range and current rate."
            )
            self.state = AppState.CAMERA_DETECTED
            self._apply_state()

    def on_record_clicked(self):
        # Start recording
        if self.state == AppState.PREVIEWING:
            self._begin_recording_session()

        # Stop recording
        elif self.state == AppState.RECORDING:
            self._stop_recording_session("Recording stopped.")

    def _begin_recording_session(self, *, bypass_confirmation: bool = False) -> bool:
        """Start a brand-new recording session.

        Used both by the manual Start Recording button and by automatic
        power-resume. bypass_confirmation skips every human-facing dialog
        for the automatic path -- the sustained-safe debounce in
        next_power_action() already stands in for that confirmation, and
        nobody is there to answer a dialog at 3am. Returns whether a new
        session actually started.
        """
        if self.state != AppState.PREVIEWING:
            return False

        if not bypass_confirmation:
            if not self._confirm_power_safe_to_record():
                return False
        # Calibration reads frames and burns CPU on detection: not during a recording.
        calibration_window = self._calibration_window
        if calibration_window is not None and calibration_window.has_unsaved_result():
            # No dialog: an unattended power-resume must not wait for an answer.
            print("[calibration] recording started: the calibration result that was not saved yet is discarded")
        self._close_calibration_window()

        # SessionPaths is the single place deriving every session
        # artifact name (video segments, wav, metadata, diagnostics,
        # segments manifest, events) from one stem, so they can't
        # drift out of sync with each other. Every camera shares the
        # session's timestamp; each camera's files carry its own tag.
        output_dir = resolve_output_dir(
            explicit=self._configured_output_dir, env=self._effective_env()
        )
        if not self._confirm_disk_safe_to_record(
            output_dir, bypass_confirmation=bypass_confirmation
        ):
            return False
        started_at = datetime.now()
        paths_by_serial = {
            slot.serial: SessionPaths.for_session(output_dir, started_at, camera_tag=slot.tag)
            for slot in self._slots()
        }
        # The WAV is shared by all cameras and never tagged.
        session_paths = paths_by_serial[self.cameras.default_slot.serial]

        self._keepalive_state = apply_keep_awake(self._keepalive_request)

        self.record_button.setEnabled(False)
        self.record_button.setText("Starting recording…")
        self.status_label.setText("Starting recording…")
        QApplication.processEvents()

        # Use each camera's real acquisition rate so AVI playback speed matches.
        # An unattended power-resume records with whichever cameras still accept
        # (best_effort); a manual start is all-or-nothing.
        result = self.cameras.start_recording_all(
            lambda slot: paths_by_serial[slot.serial],
            lambda slot: slot.controller.get_acquisition_frame_rate() or 30.0,
            best_effort=bypass_confirmation,
            segment_seconds=resolve_segment_seconds(env=self._effective_env()),
        )
        self.status_label.setText(result.message)
        QApplication.processEvents()

        if not result.ok:
            self._apply_state()
            return False

        self._recording_warnings.reset(now_s=time.monotonic())
        self._update_recording_warning_banner()
        # (A camera that did not start is reported on every diagnostics tick by
        # _sample_preview_diagnostics, so the banner cannot quietly fade to
        # "Recovered" while it is still not recording.)
        self._start_preview_diagnostics_logging(
            paths_by_serial, [o.serial for o in result.outcomes if o.ok]
        )

        self._stop_mic_preview()
        # Parallel WAV sharing the same session stem as the video segments.
        audio_device = self.audio_input_combo.currentData()
        self._session_audio = None
        if audio_device is not None:
            wav_path = str(session_paths.wav)
            try:
                self._session_audio = SessionAudioRecorder()
                out_dev = self.audio_output_combo.currentData()
                self._session_audio.start(
                    wav_path,
                    int(audio_device),
                    monitor=self.audio_monitor_checkbox.isChecked(),
                    output_device=int(out_dev) if out_dev is not None else None,
                )
                format_choice = self._session_audio.audio_format_choice
                format_note = f" ({format_choice.reason})" if format_choice is not None else ""
                self.audio_label.setText(
                    f"Microphone: recording to {wav_path}{format_note}"
                )
                if self.audio_monitor_checkbox.isChecked():
                    QTimer.singleShot(
                        500,
                        lambda w=wav_path: self._notify_recording_monitor_status(w),
                    )
            except Exception as exc:
                self._session_audio = None
                print(f"Audio recording failed: {exc}")
                self.audio_label.setText(f"Microphone: failed ({exc}) — video only")

        # No sync pulse is sent from here: only the heartbeat process opens the DAQ.
        # The sync_label column in the frame metadata stays empty at record start.
        self._reset_label_marker_session()

        self._rec_session_paths = session_paths
        self.state = AppState.RECORDING
        self._apply_state()

        # Last, so the validated start path (start, diagnostics, mic) runs
        # exactly as before: the status read touches the camera locks and the snapshot fsyncs.
        try:
            self._refresh_calibration_status()
            self._write_calibration_snapshot(session_paths.output_dir / session_paths.basename)
        except Exception as exc:  # informational only; the recording is already running
            print(f"[calibration] status/snapshot at recording start failed: {exc}")
        return True

    def _stop_recording_session(self, status_message: str) -> None:
        """Use the existing stop path for manual and power-safety stops."""
        if self.state != AppState.RECORDING:
            return
        self._keepalive_state = release_keep_awake()
        if self._session_audio is not None:
            try:
                self._session_audio.stop()
            except Exception as exc:
                print("Error stopping audio recording:", exc)
            self._session_audio = None
        self.cameras.stop_recording_all()
        self._stop_preview_diagnostics_logging()
        self.status_label.setText(status_message)
        self.audio_label.setText(
            "Microphone: scan and choose a device, or leave as no audio."
        )
        self.state = AppState.PREVIEWING
        self._apply_state()

    def _start_preview_diagnostics_logging(self, paths_by_serial, serials=None) -> None:
        """Start a sidecar diagnostics CSV for each camera that is recording this session."""
        self._reset_all_diagnostics()
        for serial, rt in self._slot_rt.items():
            if serials is None or serial in serials:
                rt.logger.start(paths_by_serial[serial].diagnostics_csv)

    def _stop_preview_diagnostics_logging(self) -> None:
        """Flush the current interval and finish every camera's diagnostics sidecar."""
        if any(rt.logger.is_running for rt in self._slot_rt.values()):
            self._sample_preview_diagnostics()
        for rt in self._slot_rt.values():
            rt.logger.stop()
        if self.preview_running:
            self._reset_all_diagnostics()

    def _update_recording_warning_banner(self) -> None:
        """Reflect RecordingWarningTracker state in the dismissible banner.

        Unlike the old permanent-latch text on preview_health_label, this
        can return to a calm "recovered" state after the acquisition
        watchdog fixes a fault, and can be dismissed once read.
        """
        state = self._recording_warnings.summarize(now_s=time.monotonic())
        self.recording_warning_frame.setVisible(state.visible)
        if not state.visible:
            return
        colors = {
            "active": ("#ffebee", "#b71c1c"),
            "recovered": ("#fff8e1", "#e65100"),
        }
        background, foreground = colors.get(state.level, ("#f0f0f0", "#555"))
        self.recording_warning_label.setText(f"{state.headline}\n{state.detail}")
        self.recording_warning_frame.setStyleSheet(
            "QFrame#recordingWarningFrame {"
            f" background: {background}; border: 1px solid {foreground};"
            " border-radius: 4px; }"
            f"QLabel {{ color: {foreground}; font-weight: 600; }}"
        )

    def _on_dismiss_recording_warning_clicked(self) -> None:
        self._recording_warnings.dismiss(now_s=time.monotonic())
        self._update_recording_warning_banner()

    def _sample_preview_diagnostics(self) -> None:
        """Update GUI health once per second and queue a CSV row per camera if recording."""
        slots = self._slots()
        if not slots:
            return
        multi = len(slots) > 1
        audio_stats: dict[str, int] = {}
        if self._session_audio is not None:
            audio_health = self._session_audio.health_snapshot()
            audio_stats = {
                "audio_xruns": audio_health.total_xruns,
                "audio_reconnects": audio_health.reconnects,
                "audio_silence_frames_inserted": audio_health.silence_frames_inserted,
            }

        samples = []  # (slot, runtime, row, camera_state)
        for slot in slots:
            rt = self._slot_rt[slot.serial]
            stats = dict(slot.controller.get_acquisition_stats())
            stats.update(audio_stats)
            camera_state = slot.controller.get_diagnostics_camera_state()
            loop_timing = slot.controller.get_and_reset_loop_timing_samples()
            row = rt.diagnostics.sample(
                stats, camera_state=camera_state, loop_timing=loop_timing
            )
            if rt.logger.is_running:
                rt.logger.submit(row)
            samples.append((slot, rt, row, camera_state))

        ceilings = [
            float(cs["frame_rate_ceiling_fps"])
            for _, _, _, cs in samples
            if cs.get("frame_rate_ceiling_fps") not in (None, "")
        ]
        self._update_frame_rate_ceiling_hint(min(ceilings) if ceilings else None)

        now_s = time.monotonic()
        recording = self.state == AppState.RECORDING
        warn_parts: list[str] = []
        segments: list[str] = []
        worst_color = "#2e7d32"
        interval_s = 0.0
        audio_reconnects = 0

        for slot, rt, row, _camera_state in samples:
            prefix = f"{slot.label}: " if multi else ""
            tag = f"[{slot.label}] " if multi else ""
            age_value = row["preview_age_ms"]
            interval_s = max(interval_s, float(row["interval_s"]))
            rendered_fps = float(row["rendered_fps"])
            frame_gaps = int(row["camera_frame_gaps"])
            incomplete = int(row["incomplete_images"])
            errors = int(row["acquisition_errors"])
            append_failures = int(row["append_failures"])
            camera_reinits = int(row["camera_reinits"])
            audio_reconnects = max(audio_reconnects, int(row["audio_reconnects"]))

            if recording:
                controller = slot.controller
                if not (controller.recording_active or controller.record_start_requested):
                    # An accepted start can still fail on the acquisition thread
                    # (segment 0 will not open), and a best-effort resume starts
                    # without a camera that refused. Say so on every tick.
                    self._recording_warnings.note_issue(
                        f"{tag}NOT recording: "
                        f"{controller.last_start_error or 'this camera did not start'}",
                        now_s=now_s,
                    )
                if controller.segment_pixel_problems:
                    index, reason = controller.segment_pixel_problems[-1]
                    self._recording_warnings.note_issue(
                        f"{tag}VIDEO PROBLEM: segment {index} {reason} "
                        f"({len(controller.segment_pixel_problems)} affected so far). "
                        "Do not rely on that video.",
                        now_s=now_s,
                    )
                if controller.closer_failures:
                    self._recording_warnings.note_issue(
                        f"{tag}{controller.closer_failures} segment(s) could not be finalized "
                        "-- their files are left in .incomplete/ inside the output folder",
                        now_s=now_s,
                    )
                if frame_gaps or incomplete or errors or append_failures:
                    self._recording_warnings.note_issue(
                        f"{tag}{frame_gaps} frame gap(s), {incomplete} incomplete image(s), "
                        f"{errors} acquisition error(s), {append_failures} append failure(s)",
                        now_s=now_s,
                    )
                if camera_reinits:
                    self._recording_warnings.note_issue(
                        f"{tag}camera reconnected after a fault ({camera_reinits} reinit(s))",
                        now_s=now_s,
                    )
                # MJPEG is opt-in specifically because its encode cost is
                # hardware-dependent (see set_compression_enabled) -- flag it
                # live from append_queue_depth (see COMPRESSION_QUEUE_DEPTH_WARNING
                # for why that's used instead of an append_ms latency percentile).
                # Both writer-queue warnings need the backlog to HOLD (see
                # WRITER_BACKLOG_SECONDS): a brief stall that drains is not a fault.
                queue_depth = row["append_queue_depth"]
                depth = int(queue_depth) if queue_depth != "" else 0
                mjpeg_slow = (
                    slot.controller.get_compression_enabled()
                    and depth >= COMPRESSION_QUEUE_DEPTH_WARNING
                )
                if rt.mjpeg_behind.update(mjpeg_slow, now_s):
                    self._recording_warnings.note_issue(
                        f"{tag}MJPEG encoding is falling behind capture (append queue depth "
                        f"{depth}) -- frames are piling up waiting to be written "
                        "and may start dropping. Consider turning off compression for "
                        "this frame rate.",
                        now_s=now_s,
                    )
                if rt.backlog.update(depth >= WRITER_BACKLOG_FRAMES, now_s):
                    self._recording_warnings.note_issue(
                        f"{tag}{depth} frames have been waiting to be written for "
                        f"over {WRITER_BACKLOG_SECONDS:.0f} s -- the disk or encoder is "
                        "not keeping up.",
                        now_s=now_s,
                    )

            if age_value == "":
                health = f"no new frame ({rendered_fps:.1f} displayed fps)"
                color = "#b71c1c"
            else:
                age_ms = float(age_value)
                health = f"{age_ms:.0f} ms, {rendered_fps:.1f} displayed fps"
                color = "#2e7d32" if age_ms <= 250.0 else "#e65100"
            segments.append(f"{prefix}{health}")
            if multi:
                # The caption names the camera once (the prefix already holds its label).
                rt.tile.set_caption(f"{slot.label} — {health}", color)
            if color == "#b71c1c" or (color == "#e65100" and worst_color == "#2e7d32"):
                worst_color = color
            if frame_gaps or incomplete or errors:
                warn_parts.append(
                    f"{prefix}{frame_gaps} gap(s), {incomplete} incomplete, {errors} error(s)"
                )

        if recording and audio_reconnects:
            self._recording_warnings.note_issue(
                f"microphone reconnected after a dropout ({audio_reconnects} time(s))",
                now_s=now_s,
            )
        self._update_recording_warning_banner()

        # "as of HH:MM:SS" is the one thing on this label that only a live
        # Qt event loop can advance: a fully hung loop stops this timer from
        # firing at all, so every other field would otherwise keep showing
        # its last (possibly healthy-looking) reading forever with no way
        # to tell a frozen GUI from a genuinely quiet recording.
        as_of = datetime.now().strftime("%H:%M:%S")
        text = f"as of {as_of} — Preview pipeline: " + " | ".join(segments)
        color = worst_color

        if recording:
            warning_state = self._recording_warnings.summarize(now_s=time.monotonic())
            if warning_state.healthy_for_s is not None:
                text = f"Healthy for {format_duration_s(warning_state.healthy_for_s)} — {text}"
        # (The window title is set by _update_window_title, not here.)

        # A delayed one-second diagnostics timer indicates that the Qt event
        # loop itself was unable to run, even if it catches up with a fresh
        # frame immediately afterward.
        if interval_s > 1.5:
            text += f" — GUI stalled about {(interval_s - 1.0):.1f} s"
            color = "#b71c1c"
        if warn_parts:
            text += " — camera warnings: " + "; ".join(warn_parts)
            color = "#b71c1c"

        logger_error = next(
            (rt.logger.last_error for rt in self._slot_rt.values() if rt.logger.last_error), None
        )
        if logger_error:
            text += f" — diagnostics log error: {logger_error}"
            color = "#b71c1c"
        self.preview_health_label.setText(text)
        self.preview_health_label.setStyleSheet(
            f"color: {color}; font-size: 11px;"
        )
        self._preview_health_level = {"#2e7d32": "ok", "#e65100": "warn"}.get(color, "bad")
        self._update_status_chips()

    def update_frame(self):
        for slot in self._slots():
            rt = self._slot_rt[slot.serial]
            started = time.perf_counter()
            preview_frame = slot.controller.get_latest_preview_frame(
                after_sequence=rt.last_seq, max_size=rt.tile.target_size()
            )
            if preview_frame is None:
                if rt.last_seq is not None:
                    rt.diagnostics.note_repeated_frame()
                continue

            qimg = frame_to_qimage(preview_frame.image)
            if qimg is None:
                # Unexpected pixel layout: skip the frame rather than break the timer.
                continue
            rt.tile.show_image(qimg)
            displayed_at = time.monotonic()
            rt.last_seq = preview_frame.sequence
            rt.diagnostics.note_displayed_frame(
                frame_id=preview_frame.frame_id,
                sequence=preview_frame.sequence,
                retrieved_at=preview_frame.retrieved_at,
                published_at=preview_frame.published_at,
                displayed_at=displayed_at,
            )
            rt.diagnostics.note_render_ms((time.perf_counter() - started) * 1000.0)

    def keyPressEvent(self, event):
        if event.isAutoRepeat():
            return
        if self.state != AppState.RECORDING:
            return

        if event.key() == Qt.Key.Key_S:
            label_event = "label_start"
        elif event.key() == Qt.Key.Key_E:
            label_event = "label_end"
        else:
            return

        self._log_label_event(label_event)

    def _log_label_event(self, label_event: str) -> None:
        """Log a label start / end: the S / E keys and the Start label / End label buttons."""
        if self.state != AppState.RECORDING:
            return
        adl_id = self.adl_dropdown.currentData()
        adl_label = self.adl_dropdown.currentText() if adl_id is not None else None
        self.cameras.notify_label_event(label_event, adl_id, adl_label)
        self._append_label_marker_activity(label_event, adl_id, adl_label)
        pair_completed = self._record_label_pair_event(label_event, adl_id)
        pair_message = " Completed pair." if pair_completed else ""
        self.status_label.setText(
            f"Logged {label_event} ({adl_label if adl_label else 'no ADL selected'})."
            f"{pair_message}"
        )

    # ------------------------------------------------------------------ heartbeat (Sleeve LED pulse script)
    # The heartbeat runs detached and keeps running when this window closes (closeEvent does not stop it).
    # Logic without Qt: backend/heartbeat_status.py; process control: backend/heartbeat_process.py.
    _HEARTBEAT_COLORS = {
        "grey": ("#f0f0f0", "#555"),
        "green": ("#e8f5e9", "#2e7d32"),
        "orange": ("#fff8e1", "#e65100"),
        "red": ("#ffebee", "#b71c1c"),
    }

    def _build_heartbeat_strip(self, layout) -> None:
        self.heartbeat_controller = HeartbeatController()
        self._heartbeat_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="heartbeat")
        self._heartbeat_job: Future | None = None
        self._heartbeat_job_kind: str | None = None      # "starting" / "stopping" while a job runs
        self._heartbeat_state = None
        self._heartbeat_error = ""
        self._heartbeat_found_earlier = False
        self._heartbeat_header_cache: dict = {}          # log path -> header dict
        self._heartbeat_log_reader = HeartbeatLogReader()   # incremental tail of the jsonl (cheap)
        self._heartbeat_log_pid = None                      # reader is reset when the heartbeat run changes
        self.heartbeat_frame = QFrame()
        self.heartbeat_frame.setObjectName("heartbeatFrame")
        row = QHBoxLayout(self.heartbeat_frame)
        row.setContentsMargins(8, 5, 8, 5)
        self.heartbeat_label = QLabel("Heartbeat: stopped")
        self.heartbeat_label.setWordWrap(True)
        row.addWidget(self.heartbeat_label, stretch=1)
        self.heartbeat_button = QPushButton("Start heartbeat")
        self.heartbeat_button.clicked.connect(self._on_heartbeat_button_clicked)
        # (the button itself sits in the action bar; the strip is the Heartbeat chip's detail)
        layout.addWidget(self.heartbeat_frame)
        self._build_clock_strip(layout)

    def _build_clock_strip(self, layout) -> None:
        """Second strip: the clock server (server.exe), polled every 30 s by sleeve-clock.ps1 off the GUI thread."""
        self._clock_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clock-status")
        self._clock_job: Future | None = None
        self.clock_frame = QFrame()
        self.clock_frame.setObjectName("clockFrame")
        row = QHBoxLayout(self.clock_frame)
        row.setContentsMargins(8, 5, 8, 5)
        self.clock_label = QLabel("Clock server: checking…")
        self.clock_label.setWordWrap(True)
        row.addWidget(self.clock_label, stretch=1)
        self.clock_refresh_button = QPushButton("Refresh")
        self.clock_refresh_button.clicked.connect(self._refresh_clock_status)
        row.addWidget(self.clock_refresh_button)
        layout.addWidget(self.clock_frame)
        self._apply_clock_status(ClockServerStatus("grey", "Clock server: checking…"))

    def _build_heartbeat_group(self) -> QGroupBox:
        saved = load_heartbeat_settings()
        box = QGroupBox("Heartbeat")
        form = QFormLayout(box)

        def path_row(edit, title, directory=False):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(edit, stretch=1)
            b = QPushButton("Browse…")

            def browse():
                if directory:
                    chosen = QFileDialog.getExistingDirectory(self, title, edit.text())
                else:
                    chosen, _ = QFileDialog.getOpenFileName(self, title, edit.text())
                if chosen:
                    edit.setText(chosen)
            b.clicked.connect(browse)
            h.addWidget(b)
            return w, b

        self.hb_script_edit = QLineEdit(saved.script_path)
        self.hb_python_edit = QLineEdit(saved.python_exe)
        self.hb_python_edit.setToolTip("The Python that runs heartbeat.py. It needs the nidaqmx package.")
        self.hb_device_edit = QLineEdit(saved.device)
        self.hb_led_edit = QLineEdit(saved.led_line)
        self.hb_lines_spin = QSpinBox()
        self.hb_lines_spin.setRange(1, 3)
        self.hb_lines_spin.setValue(min(3, max(1, saved.lines_available)))
        self.hb_line2_edit = QLineEdit(saved.line2)
        self.hb_line3_edit = QLineEdit(saved.line3)
        self.hb_min_spin = QDoubleSpinBox()
        self.hb_max_spin = QDoubleSpinBox()
        for sp, v in ((self.hb_min_spin, saved.min_interval_s), (self.hb_max_spin, saved.max_interval_s)):
            sp.setRange(0.1, 3600.0)
            sp.setDecimals(2)
            sp.setSuffix(" s")
            sp.setValue(v)
        self.hb_out_edit = QLineEdit(saved.out_dir)
        script_w, self.hb_script_browse = path_row(self.hb_script_edit, "Choose heartbeat.py")
        python_w, self.hb_python_browse = path_row(self.hb_python_edit, "Choose the Python executable")
        out_w, self.hb_out_browse = path_row(self.hb_out_edit, "Choose the heartbeat log folder", directory=True)
        self.hb_clock_edit = QLineEdit(load_clock_script_path() or default_clock_script_path(saved.script_path))
        self.hb_clock_edit.setToolTip(
            "sleeve-clock.ps1 (in <Sleeve root>/zoom-scrape): used to show the clock server status.")
        clock_w, self.hb_clock_browse = path_row(self.hb_clock_edit, "Choose sleeve-clock.ps1")
        self.hb_clock_edit.textChanged.connect(lambda _t: self._on_clock_script_changed())
        form.addRow("heartbeat.py", script_w)
        form.addRow("sleeve-clock.ps1", clock_w)
        form.addRow("Python (needs nidaqmx)", python_w)
        form.addRow("DAQ device", self.hb_device_edit)
        form.addRow("LED line", self.hb_led_edit)
        form.addRow("Lines available", self.hb_lines_spin)
        form.addRow("Line 2", self.hb_line2_edit)
        form.addRow("Line 3", self.hb_line3_edit)
        form.addRow("Min interval", self.hb_min_spin)
        form.addRow("Max interval", self.hb_max_spin)
        form.addRow("Log folder", out_w)
        self.hb_lines_spin.valueChanged.connect(self._update_heartbeat_fields_enabled)
        self._heartbeat_setting_widgets = [
            self.hb_script_edit, self.hb_script_browse, self.hb_python_edit, self.hb_python_browse,
            self.hb_device_edit, self.hb_led_edit, self.hb_lines_spin, self.hb_line2_edit,
            self.hb_line3_edit, self.hb_min_spin, self.hb_max_spin, self.hb_out_edit, self.hb_out_browse,
        ]
        self._update_heartbeat_fields_enabled()
        return box

    def _heartbeat_settings_from_widgets(self) -> HeartbeatSettings:
        return heartbeat_settings_from_fields({
            "script_path": self.hb_script_edit.text().strip(),
            "python_exe": self.hb_python_edit.text().strip(),
            "device": self.hb_device_edit.text().strip(),
            "led_line": self.hb_led_edit.text().strip(),
            "lines_available": self.hb_lines_spin.value(),
            "line2": self.hb_line2_edit.text().strip(),
            "line3": self.hb_line3_edit.text().strip(),
            "min_interval_s": self.hb_min_spin.value(),
            "max_interval_s": self.hb_max_spin.value(),
            "out_dir": self.hb_out_edit.text().strip(),
        })

    def _load_heartbeat_settings_into_widgets(self, s: HeartbeatSettings) -> None:
        self.hb_script_edit.setText(s.script_path)
        self.hb_python_edit.setText(s.python_exe)
        self.hb_device_edit.setText(s.device)
        self.hb_led_edit.setText(s.led_line)
        self.hb_lines_spin.setValue(min(3, max(1, s.lines_available)))
        self.hb_line2_edit.setText(s.line2)
        self.hb_line3_edit.setText(s.line3)
        self.hb_min_spin.setValue(s.min_interval_s)
        self.hb_max_spin.setValue(s.max_interval_s)
        self.hb_out_edit.setText(s.out_dir)

    def _update_heartbeat_fields_enabled(self) -> None:
        """Settings are locked while a heartbeat runs or a start/stop is in progress."""
        locked = self._heartbeat_state is not None or self._heartbeat_job is not None
        for w in self._heartbeat_setting_widgets:
            w.setEnabled(not locked)
        if not locked:
            n = self.hb_lines_spin.value()
            self.hb_line2_edit.setEnabled(n >= 2)
            self.hb_line3_edit.setEnabled(n >= 3)

    def _init_heartbeat(self) -> None:
        """At start-up: pick up a heartbeat started by an earlier GUI session; never start another."""
        try:
            found = self.heartbeat_controller.running()
        except Exception as exc:  # noqa: BLE001
            found = None
            self._heartbeat_error = f"could not check for a running heartbeat: {exc}"
        if found is not None:
            self._heartbeat_state = found
            self._heartbeat_found_earlier = True
            self._load_heartbeat_settings_into_widgets(HeartbeatSettings.from_dict(found.settings))
        self.heartbeat_timer = QTimer(self)
        self.heartbeat_timer.timeout.connect(self._refresh_heartbeat_status)
        self.heartbeat_timer.start(2000)
        self.heartbeat_job_timer = QTimer(self)
        self.heartbeat_job_timer.timeout.connect(self._poll_heartbeat_job)
        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self._refresh_clock_status)
        self.clock_timer.start(30000)   # each check starts PowerShell (~1 s of CPU): keep it rare while recording
        self.clock_poll_timer = QTimer(self)
        self.clock_poll_timer.timeout.connect(self._poll_clock_job)
        self._refresh_heartbeat_display()
        self._refresh_clock_status()

    def _clock_script_path(self) -> str:
        text = self.hb_clock_edit.text().strip()
        return text or default_clock_script_path(self.hb_script_edit.text().strip())

    def _on_clock_script_changed(self) -> None:
        try:
            save_clock_script_path(self.hb_clock_edit.text().strip())
        except OSError as exc:
            print("Could not save the clock script setting:", exc)

    def _refresh_clock_status(self) -> None:
        """Start one status call on the worker thread; skipped while the previous one is still running."""
        if self._clock_job is not None:
            return
        path = self._clock_script_path()
        self._clock_job = self._clock_pool.submit(run_clock_server_status, path)
        self.clock_poll_timer.start(100)

    def _poll_clock_job(self) -> None:
        job = self._clock_job
        if job is None or not job.done():
            return
        self.clock_poll_timer.stop()
        self._clock_job = None
        try:
            status = job.result()
        except Exception as exc:  # noqa: BLE001
            status = ClockServerStatus("grey", f"Clock server: status not available ({type(exc).__name__}: {exc})")
        self._apply_clock_status(status)

    def _apply_clock_status(self, status: ClockServerStatus) -> None:
        background, foreground = self._HEARTBEAT_COLORS[status.level]
        self._clock_level = _LEVEL_FROM_COLOR.get(status.level, "off")
        self._clock_clients = clock_client_count(status)
        self.clock_label.setText(status.text)
        self.clock_label.setToolTip(status.tooltip or status.text)
        self.clock_frame.setStyleSheet(
            "QFrame#clockFrame {"
            f" background: {background}; border: 1px solid {foreground};"
            " border-radius: 4px; }"
            f"QLabel {{ color: {foreground}; font-weight: 600; }}"
        )
        self._update_status_chips()

    def _heartbeat_header(self, log_path) -> dict:
        if log_path is None:
            return {}
        key = str(log_path)
        hdr = self._heartbeat_header_cache.get(key)
        if hdr is None:
            hdr = read_heartbeat_header(log_path)
            if hdr:                      # cache only a successful read; the file may not exist yet
                self._heartbeat_header_cache[key] = hdr
        return hdr or {}

    def _heartbeat_log_summary(self, st, log_path):
        """Pulses / last pulse / errors from the jsonl (incremental; totals restart when the run's pid changes)."""
        if st.pid != self._heartbeat_log_pid:
            self._heartbeat_log_reader.reset()
            self._heartbeat_log_pid = st.pid
        try:
            return self._heartbeat_log_reader.poll(log_path)
        except Exception:  # noqa: BLE001
            return None

    def _refresh_heartbeat_status(self) -> None:
        """Every 2 s: is the heartbeat still alive (reads a small json + a pid check)."""
        if self._heartbeat_job is not None:
            return
        try:
            st = self.heartbeat_controller.running()
        except Exception as exc:  # noqa: BLE001
            self._heartbeat_error = f"could not check the heartbeat: {exc}"
            self._refresh_heartbeat_display()
            return
        if st is None and self._heartbeat_state is not None:
            self._heartbeat_error = (
                f"the heartbeat (pid {self._heartbeat_state.pid}) is no longer running; it was not stopped "
                "from this window. See its console log in the log folder.")
            self._heartbeat_found_earlier = False
        self._heartbeat_state = st
        self._refresh_heartbeat_display()

    def _refresh_heartbeat_display(self) -> None:
        st = self._heartbeat_state
        log_path = None
        header = {}
        summary = None
        if st is not None and self._heartbeat_job is None:
            try:
                log_path = self.heartbeat_controller.log_path()
            except Exception:  # noqa: BLE001
                log_path = None
            header = self._heartbeat_header(log_path)
            summary = self._heartbeat_log_summary(st, log_path)
        color, text = heartbeat_status_for(
            self._heartbeat_job_kind, st, header, log_path, self._heartbeat_error,
            self._heartbeat_found_earlier, summary)
        background, foreground = self._HEARTBEAT_COLORS[color]
        self.heartbeat_label.setText(text)
        self.heartbeat_label.setToolTip(self._heartbeat_error or text)
        self.heartbeat_frame.setStyleSheet(
            "QFrame#heartbeatFrame {"
            f" background: {background}; border: 1px solid {foreground};"
            " border-radius: 4px; }"
            f"QLabel {{ color: {foreground}; font-weight: 600; }}"
        )
        self._heartbeat_level = _LEVEL_FROM_COLOR.get(color, "off")
        busy = self._heartbeat_job is not None
        self.heartbeat_button.setText("Stop heartbeat" if st is not None else "Start heartbeat")
        self.heartbeat_button.setEnabled(not busy)
        self._update_heartbeat_fields_enabled()
        self._update_status_chips()

    def _on_heartbeat_button_clicked(self) -> None:
        if self._heartbeat_job is not None:
            return
        if self._heartbeat_state is not None:
            self._stop_heartbeat()
        else:
            self._start_heartbeat()

    def _start_heartbeat(self) -> None:
        settings = self._heartbeat_settings_from_widgets()
        errors = validate_heartbeat_settings(settings)
        if errors:
            msg = "Heartbeat not started:\n- " + "\n- ".join(errors)
            self._heartbeat_error = "; ".join(errors)
            self.status_label.setText(msg)
            self._refresh_heartbeat_display()
            QMessageBox.warning(self, "Heartbeat settings", msg)
            return
        try:
            save_heartbeat_settings(settings, clock_script_path=self.hb_clock_edit.text().strip())
        except OSError as exc:
            print("Could not save heartbeat settings:", exc)
        self._heartbeat_error = ""
        self._heartbeat_found_earlier = False
        self._submit_heartbeat_job("starting", lambda: self.heartbeat_controller.start(settings))

    def _stop_heartbeat(self, force: bool = False) -> None:
        self._heartbeat_error = ""
        self._submit_heartbeat_job(
            "stopping", lambda: self.heartbeat_controller.stop(timeout_s=15, force=force))

    def _submit_heartbeat_job(self, kind: str, fn) -> None:
        """Run a blocking controller call (start waits up to ~3 s, stop up to 15 s) off the GUI thread."""
        self._heartbeat_job_kind = kind
        self._heartbeat_job = self._heartbeat_pool.submit(fn)
        self.heartbeat_job_timer.start(100)
        self._refresh_heartbeat_display()

    def _poll_heartbeat_job(self) -> None:
        job = self._heartbeat_job
        if job is None or not job.done():
            return
        self.heartbeat_job_timer.stop()
        kind = self._heartbeat_job_kind
        self._heartbeat_job = None
        self._heartbeat_job_kind = None
        try:
            result = job.result()
        except HeartbeatError as exc:
            self._heartbeat_error = str(exc)
            self.status_label.setText("Heartbeat: " + heartbeat_error_first_line(str(exc)) + " (details: click the Heartbeat chip)")
            self._heartbeat_state = self._safe_heartbeat_running()
            self._refresh_heartbeat_display()
            return
        except Exception as exc:  # noqa: BLE001
            self._heartbeat_error = f"{type(exc).__name__}: {exc}"
            self.status_label.setText("Heartbeat: " + heartbeat_error_first_line(self._heartbeat_error) + " (details: click the Heartbeat chip)")
            self._heartbeat_state = self._safe_heartbeat_running()
            self._refresh_heartbeat_display()
            return
        if kind == "starting":
            self._heartbeat_state = result
            self._refresh_heartbeat_display()
            return
        # stopping
        self._heartbeat_state = self._safe_heartbeat_running()
        if result.stopped:
            self.status_label.setText(heartbeat_stop_summary(result))
            if result.stop_record is False:
                self._heartbeat_error = heartbeat_stop_summary(result)
            self._refresh_heartbeat_display()
            return
        self._refresh_heartbeat_display()
        answer = QMessageBox.question(
            self, "Heartbeat did not stop",
            f"{result.message}\n\nForce-stop it? A forced stop kills the process, so the heartbeat log "
            "will have NO \"stop\" record.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._stop_heartbeat(force=True)
        else:
            self.status_label.setText(result.message)

    def _safe_heartbeat_running(self):
        try:
            return self.heartbeat_controller.running()
        except Exception:  # noqa: BLE001
            return None

    def closeEvent(self, event):
        """Ensure all hardware and timers are properly stopped."""
        try:
            self._close_calibration_window()
        except Exception as e:
            print("Error closing the calibration window:", e)
        self.settings_dialog.close()  # a visible non-modal window would keep the application running
        self.rec_blink_timer.stop()
        self.reference_timer.stop()
        self._reference_pool.shutdown(wait=False, cancel_futures=True)
        self._auto_setup_pool.shutdown(wait=False, cancel_futures=True)
        # The heartbeat is deliberately NOT stopped here: it runs detached and outlives this window.
        self.heartbeat_timer.stop()
        self.clock_timer.stop()
        self.clock_poll_timer.stop()
        self._clock_pool.shutdown(wait=False, cancel_futures=True)
        self.heartbeat_job_timer.stop()
        self._heartbeat_pool.shutdown(wait=False)
        try:
            release_keep_awake()
        except Exception as e:
            print("Error releasing sleep prevention on close:", e)
        # Stop recording/preview/camera first
        try:
            if self.state == AppState.RECORDING:
                if self._session_audio is not None:
                    try:
                        self._session_audio.stop()
                    except Exception as exc:
                        print("Error stopping audio on close:", exc)
                    self._session_audio = None
                if self.cameras is not None:
                    self.cameras.stop_recording_all()
        except Exception as e:
            print("Error stopping recording on close:", e)
        try:
            if self.preview_running:
                self.timer.stop()
                self.preview_diagnostics_timer.stop()
                self._stop_preview_diagnostics_logging()
        except Exception as e:
            print("Error stopping timer on close:", e)
        try:
            if self.cameras is not None:
                result = self.cameras.stop_all()
                if not result.ok:
                    print(f"[camera] stop() deferred cleanup on close: {result.message}")
        except Exception as e:
            print("Error stopping camera on close:", e)

        try:
            self.power_status_timer.stop()
            self._stop_mic_preview()
            self.mic_level_timer.stop()
        except Exception as e:
            print("Error stopping mic preview on close:", e)

        super().closeEvent(event)

def main():
    app = QApplication(sys.argv)
    window = MainWindow()

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

#!/usr/bin/env bash
# Open the "Satellite camera computer" window (starts Thalamus, the camera and the clock logger by itself).
# Any arguments are passed on, e.g.:  satellite/camera_pc_window.sh --screenshot /tmp/w.png --quit-after 10
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE/.."
exec "$HOME/venv-thalamus-new/bin/python" satellite/camera_pc_window.py "$@"

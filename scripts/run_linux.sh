#!/usr/bin/env sh
# Start the simulator (backend + built UI) on http://127.0.0.1:${PORT:-8765} (loopback only). Ctrl+C stops it cleanly
# (sessions, experiments, the native host and any physical transport are shut down by the server's lifespan).
#   sh scripts/run_linux.sh
#   PORT=8780 sh scripts/run_linux.sh --dev-origin http://127.0.0.1:5173
#   sh scripts/run_linux.sh --hardware-config examples/hardware/02_legacy16_led_virtual.json
#   sh scripts/run_linux.sh --allow-container-launch     # start constrained runs from the Performance lab (ADR-0017)
set -eu
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { echo "error: .venv is missing; run: sh scripts/setup_linux.sh" >&2; exit 1; }
PYTHONPATH=backend exec .venv/bin/python -m medt_sim --port "${PORT:-8765}" "$@"

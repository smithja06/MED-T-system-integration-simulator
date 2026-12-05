#!/usr/bin/env sh
# Desktop setup on Linux / WSL / macOS (the dashboard simulator). Creates .venv, installs the pinned Python
# dependencies (requirements*.txt + constraints.txt), builds the frontend if npm is available, and builds the native
# firmware host if a C++ compiler is available. Nothing is installed system-wide.
#
#   sh scripts/setup_linux.sh          # runtime
#   sh scripts/setup_linux.sh --dev    # + pytest and Playwright Chromium (browser tests)
#   PYTHON=python3.14 sh scripts/setup_linux.sh
#
# Raspberry Pi (headless deployment runner only): use requirements-pi.txt instead; see docs/raspberry-pi.md.
set -eu
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
DEV=0
[ "${1:-}" = "--dev" ] && DEV=1

step() { printf '\n==> %s\n' "$1"; }

command -v "$PY" >/dev/null 2>&1 || { echo "error: $PY not found. Install Python >= 3.12 (validated 3.14.2)." >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' || {
  echo "error: $("$PY" --version 2>&1) is too old: numpy 2.5.5 needs Python >= 3.12 (validated 3.14.2)." >&2; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)' ||
  echo "warning: $("$PY" --version 2>&1) has not been validated (validated: 3.14.2)." >&2
"$PY" -c 'import venv, ensurepip' 2>/dev/null || {
  echo "error: the venv module is missing (Debian/Ubuntu: sudo apt install python3-venv)." >&2; exit 1; }

if [ ! -d .venv ]; then step "create .venv"; "$PY" -m venv .venv; fi
VPY=.venv/bin/python
step "upgrade pip"; "$VPY" -m pip install --upgrade pip --quiet
REQ=requirements.txt; [ "$DEV" = 1 ] && REQ=requirements-dev.txt
step "install $REQ (with constraints.txt)"; "$VPY" -m pip install -r "$REQ" -c constraints.txt --quiet

if command -v npm >/dev/null 2>&1; then
  step "frontend: npm ci + build"
  (cd frontend && npm ci --no-audit --no-fund && npm run build)
  [ "$DEV" = 1 ] && (cd frontend && npx playwright install chromium)
elif [ -f frontend/dist/index.html ]; then
  echo "note: npm not found; using the existing frontend/dist." >&2
else
  echo "warning: npm not found and frontend/dist is missing: the API runs but the browser UI will not load." >&2
  echo "         Install Node.js 24 LTS (validated 24.13) and re-run." >&2
fi

CXX="${MEDT_SIM_CXX:-g++}"
if command -v "$CXX" >/dev/null 2>&1; then
  step "native firmware host ($CXX)"; "$VPY" scripts/build_native.py --cxx "$CXX"
else
  echo "warning: no C++ compiler ($CXX): the native legacy16 firmware receiver will be reported unavailable." >&2
  echo "         Debian/Ubuntu: sudo apt install g++   (then: .venv/bin/python scripts/build_native.py)" >&2
fi

step "check"
if "$VPY" scripts/doctor.py; then
  printf '\nSetup complete. Start the simulator with:\n  sh scripts/run_linux.sh\nthen open http://127.0.0.1:8765\n'
else
  printf '\nSetup finished with missing items (FAIL above). Fix them, then re-run this script or scripts/doctor.py.\n' >&2
  exit 1
fi

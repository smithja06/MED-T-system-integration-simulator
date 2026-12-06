# Setup (Windows, Linux, Docker)

Release 0.10.0rc2. Raspberry Pi (headless runner): [raspberry-pi.md](raspberry-pi.md). Example hardware
configurations: [examples/hardware/](../examples/hardware/).

Validated on 2026-11-29 with Windows 11 Pro, **Python 3.14.2**, **Node 24.13** and npm 11.21. These are the only versions that have been exercised. Docker is **not** required.

## 1. Prerequisites

| Tool | Validated | Hard floor from locked dependencies | Needed for |
|---|---|---|---|
| Python | 3.14.2 | >= 3.12 (numpy 2.5.5) | backend |
| Node.js + npm | 24.13 / 11.21 | build: `^20.19 \|\| >=22.12` (Vite 8.4); dev/test tools: `^22.13 \|\| ^24 \|\| >=26` (Vitest 5.1, jsdom 29.1) | building and testing the UI. Not needed at runtime once `frontend/dist` exists. |
| Git | any | | cloning |
| Webcam | optional | | live input |
| g++ (C++14) | MinGW.org 6.3.0 | C++14 | Native firmware host (Phase 3). **Optional:** without it the legacy native receiver shows as *unavailable*; everything else works. |

Versions between the floor and the validated version have **not** been tested. The setup script refuses versions below the floors and warns on unvalidated ones.

**Reproducibility limits:**
- The frontend is locked (`package-lock.json`, `npm ci`).
- Python: `requirements*.txt` pin the direct dependencies and `constraints.txt` pins the transitive set validated on the Windows host. Both setup scripts and the container build install with `-c constraints.txt`. Setup upgrades pip itself, and there are no hashes (a hash-locked environment remains deferred).
- `python scripts/doctor.py` checks an installation (Python, pinned packages, OpenCV DIS, frontend build, Node, native host, Docker, media, port) and prints the fix for anything missing. It installs nothing.

## 2. One-command setup (PowerShell)

```powershell
git clone <this repository> medt-sim
cd medt-sim
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1        # runtime only
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Dev   # + pytest + Playwright Chromium
```

The script creates `.venv`, installs the pinned `requirements*.txt`, runs `npm ci` and `npm run build`, and with `-Dev` installs Playwright Chromium.

To pick an interpreter, pass a path (spaces are fine) or the `py` launcher:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Python "C:\Program Files\Python314\python.exe"
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Python py -PythonArgs "-3.14"
```

## 2a. Linux / WSL

```sh
sh scripts/setup_linux.sh            # PYTHON=python3.14 to choose the interpreter; --dev for pytest + Playwright
sh scripts/run_linux.sh              # PORT=8780 / --dev-origin / --hardware-config also work
```

Same steps as the Windows script: `.venv`, pinned dependencies with constraints, `npm ci && npm run build` (skipped
with a warning if npm is missing and `frontend/dist` exists), the native host if `g++` is present, then `doctor.py`.
Prerequisites it reports but never installs: `python3-venv`, Node.js, `g++`.

## 3. Manual setup (any shell)

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt -c constraints.txt     # Linux/macOS/WSL: .venv/bin/python
cd frontend && npm ci && npm run build && cd ..
```

## 3a. Native firmware host (Phase 3)

```powershell
.\.venv\Scripts\python.exe scripts\build_native.py            # compiler from $env:MEDT_SIM_CXX or g++
```

- **Output:** `build/native/medt_fw_host.exe` (git-ignored).
- **Integrity check:** the script refuses to build if the vendored sketch's sha256 differs from its manifest.
- **Compiler errors** are printed verbatim.
- **Discovery:** the simulator looks only at `MEDT_SIM_FW_HOST` or that default path.
- **Automatic build:** `setup_windows.ps1` runs this step when a compiler is found.

Details: `docs/native-firmware-host.md`. Testing: `docs/communications-testing.md`.

## 4. Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1
# or:  $env:PYTHONPATH="backend"; .\.venv\Scripts\python.exe -m medt_sim
```

Open http://127.0.0.1:8765. **Stop with Ctrl+C**: the server shuts down the physical transport, experiments, the
integrated session, the engine and the native host, in that order. `-HardwareConfig file.json` (Linux:
`--hardware-config`) activates a saved configuration at start.

- The server binds to **127.0.0.1 only**. Requests with a non-localhost `Host` header are rejected (400).
- `--host` can change the bind address, but the API is unauthenticated, so the program prints a warning.

### Frontend development (hot reload)

The backend only accepts browser requests from its own origin unless a development origin is allowed explicitly (ADR-0012):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1 -DevOrigin http://127.0.0.1:5173
cd frontend
npm run dev            # http://127.0.0.1:5173, proxies /api and /ws to :8765
```

### Integrated pipeline (Phase 4B)

1. Pick a source in the configuration panel (synthetic scene, a video in `media/`, or the webcam). Do not start the Live engine.
2. Open **Integrated pipeline**. Choose the receiver profile (`Experimental ERM · 6×4` or `Native legacy LED firmware · 4×4`, which needs the native host from §3a), the classifier, mapping and transport faults.
3. **Start integrated.** Profile, classifier, mapping, UART and motor settings are pinned until **Restart**; normalization and vision settings (except the grid) stay live.
4. **Stop** before using the Live or Communications controls again: while an integrated session owns the engines they return `409 integrated_session_active`.

All classifiers, mappings and motor parameters are examples. Details: `docs/integrated-runtime.md`.

## 4a. Security model (summary of ADR-0012)

- The server binds to **loopback only**. `--host` with a non-loopback address is refused.
- Browsers: only `http://127.0.0.1:<port>`, `http://localhost:<port>` and explicitly allowed dev origins may call the API or open `/ws/live`.
- Every state-changing request (start, stop, pause, resume, restart, config change, camera probe) needs the per-process control token in `X-MEDT-Token`. The UI fetches it automatically. It is never logged or written to disk.
- **Scripts and non-browser clients:** prefer the in-process tools (`scripts/benchmark.py`). For HTTP control, choose the token at launch with `$env:MEDT_SIM_TOKEN="<secret>"`, then send that header. Without it, script requests are rejected (403), including WebSocket connections.

## 4b. Benchmarks

```powershell
.\.venv\Scripts\python.exe scripts\benchmark.py --source synthetic --duration 30
.\.venv\Scripts\python.exe scripts\benchmark.py --source video --video IMG_4228.MOV --duration 10 --compensation homography_orb
.\.venv\Scripts\python.exe scripts\benchmark.py --source video --video IMG_4228.MOV --playback every_frame --frames 242 --grid 4x4 --cv-threads 1
```

- Output is JSON: host metadata, a single common throughput window after warm-up, session accounting, and per-stage p50/p95/p99/max.
- Add `--events-out events.jsonl` to keep the raw event log (bounded by `--max-events`).
- Results are host measurements, never CM4 figures.

## 4c. Performance laboratory (Phase 5A)

- Open **Performance lab** in the dashboard. Configure a run, press **Run experiment**, and compare or export stored results. See `docs/performance-lab.md`.
- Results are local JSON files in `results/experiments/` (gitignored; override with `MEDT_SIM_RESULTS_DIR`). Delete them from the history table or remove the directory.
- Desktop baselines A–E and the instrumentation-overhead runs:

```powershell
$env:PYTHONPATH="backend"
.\.venv\Scripts\python.exe scripts\run_baselines.py --warmup 2 --measure 15 --repeats 3   # about 5 minutes; writes results/baselines/
```

- All figures are desktop host measurements, never CM4.

## 4d. Docker and constrained experiments (Phase 5B)

Optional. Needs Docker Desktop (WSL2 backend) running. Build and run the complete simulator in a Linux container, on
loopback only:

```powershell
docker compose build
docker compose up        # http://127.0.0.1:8765
```

Constrained experiments (resource profiles, verified limits, external monitoring) and the embedded CM4-intended
workload run from the host with `python scripts/medt_container.py`. See `docker.md` and `container-profiles.md`.
The native Windows workflow above is unchanged and does not need Docker.

## 5. Video files

Videos are listed only from the media directory: `media/` by default, or `MEDT_SIM_MEDIA_DIR`. It is git-ignored, and the UI selects files by name only (no paths).

To use the MED-T reference clip (14.7 MB, Apache-2.0, 1080×1920 portrait, 30 FPS, 242 frames):

```bash
git clone --depth 1 --branch Full-Pipeline-LED-Array https://github.com/McMaster-MED-T/MEDT_SensorySubstitution.git ../medt-ref
cp "../medt-ref/MedT-ESP32 test/scripts/DepthMetricTesting/IMG_4228.MOV" media/
```

## 6. Webcam

- Select **Live webcam** in the configuration panel and press **Probe** to list cameras 0-3.
- On Windows the `auto` backend uses DirectShow, which opens faster than Media Foundation.
- If the camera is in use by another application, or blocked by Windows privacy settings (*Settings → Privacy & security → Camera → Let desktop apps access your camera*), starting fails with "camera N is not accessible". The engine stays idle.
- The requested FPS is a request. Many webcams deliver fewer frames in low light. The UI shows the measured capture FPS.

## 7. Tests

```powershell
$env:PYTHONPATH="backend"
.\.venv\Scripts\python.exe -m pytest                       # backend: unit, runtime, API, contracts
cd frontend
npm run typecheck; npm test                                 # TypeScript + Vitest
npm run build; npx playwright test                          # browser tests (starts its own backend on :8799)
```

Optional suites:

| Suite | Enable with |
|---|---|
| Reference compatibility | `MEDT_REFERENCE_ROOT` (Full-Pipeline-LED-Array checkout) and `MEDT_REFERENCE_MAIN_ROOT` (main checkout). See `PROVENANCE.md`. |
| Physical webcam | `MEDT_SIM_TEST_WEBCAM=1` (opens camera 0 for about 3 s; stores nothing) |

## 8. Changing contracts

After editing `backend/medt_sim/contracts.py`:

```powershell
.\.venv\Scripts\python.exe scripts\export_schemas.py
cd frontend; npm run gen:types
```

`backend/tests/test_contracts.py` fails if you forget.

## 9. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| UI shows "Backend unavailable" | The backend isn't running on :8765, or you opened the Vite dev server without starting the backend. |
| `GET /` returns 404 JSON | `frontend/dist` is missing. Run `npm run build`. |
| 403 `missing_or_invalid_token` from a script | Expected: set `MEDT_SIM_TOKEN` when launching the server and send `X-MEDT-Token` (section 4a). |
| 403 `forbidden_origin` while using `npm run dev` | Start the backend with `-DevOrigin http://127.0.0.1:5173`. |
| 422 `invalid_geometry` | The processed size is below 32 px per side or gives patches under 8 px. Increase the processing width, or use a less extreme aspect ratio. |
| `ConnectionResetError [WinError 10054]` in the server log | Windows asyncio noise when a browser tab closes a WebSocket abruptly. Harmless. |
| Very low processing FPS with `reference_stretch` 720×960 | Expected: about 4× the pixels of the 320-px default. |
| Video file not listed | Wrong directory or extension. Check `GET /api/sources` → `media_dir_configured`. |

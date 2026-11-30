# Setup and Windows Development

Validated on 2026-11-29 with Windows 11 Pro, Python 3.14.2, Node 24.13 and npm 11.21. Docker is **not** required.

## 1. Prerequisites

| Tool | Version | Needed for |
|---|---|---|
| Python | 3.11 or newer (3.14.2 validated) | backend |
| Node.js + npm | 20 or newer (24.13 validated) | building the UI. Not needed at runtime once `frontend/dist` exists. |
| Git | any | cloning |
| Webcam | optional | live input |

## 2. One-command setup (PowerShell)

```powershell
git clone <this repository> medt-sim
cd medt-sim
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1        # runtime only
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Dev   # + pytest + Playwright Chromium
```

The script creates `.venv`, installs the pinned `requirements*.txt`, runs `npm ci` and `npm run build`, and with `-Dev` installs Playwright Chromium.

## 3. Manual setup (any shell)

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements-dev.txt     # Linux/macOS/WSL: .venv/bin/python
cd frontend && npm ci && npm run build && cd ..
```

## 4. Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1
# or:  $env:PYTHONPATH="backend"; .\.venv\Scripts\python.exe -m medt_sim
```

Open http://127.0.0.1:8765.

- The server binds to **127.0.0.1 only**. Requests with a non-localhost `Host` header are rejected (400).
- `--host` can change the bind address, but the API is unauthenticated, so the program prints a warning.

### Frontend development (hot reload)

Run the backend as above, then in another terminal:

```powershell
cd frontend
npm run dev            # http://127.0.0.1:5173, proxies /api and /ws to :8765
```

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
| `ConnectionResetError [WinError 10054]` in the server log | Windows asyncio noise when a browser tab closes a WebSocket abruptly. Harmless. |
| Very low processing FPS with `reference_stretch` 720×960 | Expected: about 4× the pixels of the 320-px default. |
| Video file not listed | Wrong directory or extension. Check `GET /api/sources` → `media_dir_configured`. |

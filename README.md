# MED-T System Integration Simulator

[![Release](https://img.shields.io/github/v/release/smithja06/MED-T-system-integration-simulator?include_prereleases&sort=semver)](https://github.com/smithja06/MED-T-system-integration-simulator/releases)

A local, browser-based engineering simulator for McMaster MED-T's Sensory Substitution project. It runs the MED-T
vision algorithms on synthetic scenes, recordings or a webcam. It classifies each patch of the image, encodes the
result as the project's V1 serial packets, sends them over a simulated UART to a receiver, and models the tactile
output (LEDs or vibration motors). It also measures performance under Raspberry Pi-like resource limits, and it
prepares the first physical tests with a Raspberry Pi and an ESP32.

![Integrated pipeline: source frame and patch grid, vision views, classification and modelled motors](docs/images/integrated-pipeline.png)

More screenshots: [Live simulation](docs/images/live-simulation.png) · [Starting a constrained run](docs/images/constrained-launch.png) ·
[Frame review](docs/images/frame-review.png). All use the synthetic scene.

**Version 0.10.0rc2: software release candidate (2026-12-06).** This is an **engineering development and
testing platform. It is not a clinical or medical device.** Nothing has yet been run on a physical Raspberry Pi,
ESP32, LED matrix or motor. Motor, PCA9685 and receiver behaviour in the app is **modelled**. Container and
ARM64-emulated figures are never Raspberry Pi performance.

## Contents

1. [Features](#1-features)
2. [Requirements](#2-requirements)
3. [Install and run](#3-install-and-run)
4. [Using the dashboard](#4-using-the-dashboard)
5. [Hardware configuration](#5-hardware-configuration)
6. [Configuration reference](#6-configuration-reference)
7. [Command-line tools](#7-command-line-tools)
8. [Physical deployment (Raspberry Pi and ESP32)](#8-physical-deployment-raspberry-pi-and-esp32)
9. [Safety and limitations](#9-safety-and-limitations)
10. [Files, data and privacy](#10-files-data-and-privacy)
11. [Troubleshooting](#11-troubleshooting)
12. [Development and tests](#12-development-and-tests)
13. [Documentation map](#13-documentation-map)
14. [Licence](#14-licence)

---

## 1. Features

| Area | What you get | Maturity |
|---|---|---|
| **Inputs** | a deterministic synthetic scene (uniform, static shapes, translating object, global translation), prerecorded videos from `media/`, or a live webcam | implemented |
| **Preprocessing** | aspect-preserving resize (default 320 px wide) or the reference stretch used by MED-T's `DIS.py`; explicit orientation | implemented |
| **Vision** | edge density (Canny) and DIS optical flow, both production-derived from the MED-T repository and reference-tested; optional ORB + RANSAC ego-motion compensation | implemented; compensation is **experimental** |
| **Grids** | 6×4 (24 patches, default) and 4×4 (16 patches, legacy) | implemented |
| **Classification** | four example strategies (`combined_table`, `combined_weighted`, `edge_only`, `motion_only`) with example mappings to receiver states | implemented; mappings are **examples** |
| **Communications** | V1 packets (COBS + CRC-8/SMBUS) over a virtual 115200-baud UART with fault injection (delay, drop, corrupt, truncate) | implemented |
| **Receivers** | **legacy16**: the official ESP32 LED sketch compiled unmodified and run as a native process; **experimental24**: a virtual 24-patch ERM receiver | legacy16 is production firmware; experimental24 is **experimental** |
| **Tactile output** | ERM motor response model (direct drive), or a register-level dual-PCA9685 PWM model driving the same ERM model | **modelled** |
| **Integrated pipeline** | camera → vision → classification → V1 → UART → receiver → motors, end to end, with per-stage metrics | implemented |
| **Performance lab** | repeatable experiments on the real integrated pipeline, one-field sweeps, live time series, history, comparison, CSV/JSON export | implemented; desktop measurements |
| **Docker** | the complete simulator in a hardened Linux container; resource-constrained experiments whose CPU, memory and swap limits are verified | implemented |
| **Hardware configuration** | compute module (Pi Zero, Zero 2 W, CM4, CM5, custom), RAM, resource budgets, OpenCV threads, compute mode, receiver, output, PCA9685 and serial settings; requested, applied and verified values shown separately | implemented; module values are **nominal labels** |
| **Physical transport** | V1 bytes to a real serial port (ESP32), TCP or a capture file, with an explicit arming policy | implemented, **not physically tested** |
| **Headless deployment** | preflight, a real-time runner and bridges for a Raspberry Pi with no browser | implemented, **not physically tested** |

## 2. Requirements

| Tool | Needed for | Validated version |
|---|---|---|
| Python **3.12 or newer** | everything | 3.14.2 |
| Node.js + npm | building and testing the browser UI (not needed to run once `frontend/dist` exists) | Node 24.13, npm 11.21 |
| A C++14 compiler (`g++`) | **optional:** the native legacy16 firmware receiver. Without it that receiver shows as unavailable and everything else works. | MinGW g++ 6.3.0 (Windows), g++ 14.2 (Debian) |
| Docker Desktop / Docker Engine | **optional:** containers and constrained experiments | 29.10.1 |
| Webcam | optional | — |

Validated platforms:

- **Windows 11** (native);
- **macOS** (Apple Silicon, on GitHub's macOS runner, by the `macOS` workflow);
- **Debian Linux** (in a container);
- **Docker Desktop**.

WSL2 and other distributions should follow the Linux path but have not been validated.

**macOS notes:**

- Use the Linux scripts (`sh scripts/setup_linux.sh`, `sh scripts/run_linux.sh`). Apple's command-line tools provide
  `g++` for the native receiver.
- OpenCV on macOS can run with **automatic** threads or **1** thread only. A configuration requesting 2 or more OpenCV
  threads is refused with the reason.
- Allow Terminal to use the camera for webcam input.

## 3. Install and run

### Windows (PowerShell)

```powershell
git clone <this repository> medt-sim
cd medt-sim
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1          # add -Dev for pytest + Playwright
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1
```

`setup_windows.ps1` does the following:

- creates `.venv`;
- installs the pinned Python packages with `constraints.txt`;
- runs `npm ci` and `npm run build`;
- builds the native firmware host if `g++` is found.

It installs nothing system-wide. To choose an interpreter, use `-Python "C:\path\python.exe"` or
`-Python py -PythonArgs "-3.14"`.

### Linux / WSL / macOS

```sh
sh scripts/setup_linux.sh            # PYTHON=python3.14 to choose the interpreter; --dev for pytest + Playwright
sh scripts/run_linux.sh
```

The steps are the same as on Windows. Prerequisites that the script reports but never installs: `python3-venv`,
Node.js, `g++`. It exits with an error if a required item is missing.

### Docker (optional)

```sh
docker compose build
docker compose up                    # Ctrl+C, then: docker compose down
```

The simulator is published on `127.0.0.1` only, and runs as a non-root user with a read-only filesystem and no
capabilities. `media/` is mounted read-only, and results go to `results/container/`. Set `MEDT_SIM_PORT` to change
the published port. Docker is never required for native use.

### Open, check and stop

- Open **http://127.0.0.1:8765**.
- Check an installation at any time with `python scripts/doctor.py` (Windows: `.venv\Scripts\python scripts\doctor.py`).
  It checks:
  - Python and the pinned packages;
  - OpenCV's DIS optical flow;
  - the UI build and Node;
  - the native host, Docker, media and the port.

  It prints the fix for anything missing and changes nothing.
- **Stop with Ctrl+C.** The server then shuts down, in this order:
  1. the physical transport;
  2. experiments;
  3. the integrated session;
  4. the vision engine;
  5. the native receiver.

### Run options

```powershell
scripts\run_windows.ps1 -Port 8780                                          # another port
scripts\run_windows.ps1 -HardwareConfig examples\hardware\02_legacy16_led_virtual.json   # activate a configuration at start
scripts\run_windows.ps1 -DevOrigin http://127.0.0.1:5173                    # allow the Vite dev server (see §12)
scripts\run_windows.ps1 -AllowContainerLaunch                               # start constrained runs from the Performance lab
```

On Linux, the equivalents are:

- `PORT=8780 sh scripts/run_linux.sh`;
- `sh scripts/run_linux.sh --hardware-config <file>`;
- `--dev-origin <origin>`;
- `sh scripts/run_linux.sh --allow-container-launch`.

Directly, from the repository root: `PYTHONPATH=backend python -m medt_sim [--port N] [--hardware-config F] [--dev-origin O] [--allow-container-launch]`.

### Manual setup

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt -c constraints.txt     # Linux/macOS: .venv/bin/python
cd frontend && npm ci && npm run build && cd ..
.venv/Scripts/python scripts/build_native.py                                   # optional (needs g++)
```

## 4. Using the dashboard

The top bar shows the engine state, the selected source, the configuration revisions (requested and applied) and the
hardware profile label. Its **Start / Pause / Resume / Restart / Stop** buttons control the Live vision engine. The
left navigation switches between the workspaces below. The **Configuration** panel is shared: changes are made in a
draft, and **Apply** or **Revert** them.

### Configuration panel

| Section | Settings |
|---|---|
| **Source** | **Synthetic** (scene, size, FPS, object speed); **Prerecorded video** (a file from the media directory; playback **Realtime**, which is paced and keeps the newest frame, or **Every frame**, which is deterministic with no drops; maximum FPS); **Live webcam** (device, backend: auto, DirectShow, Media Foundation or V4L2; resolution and FPS; **Probe** lists cameras 0–3) |
| **Preprocessing** | **Preserve aspect** (processing width in px) or **Reference stretch** (fixed width × height, as in MED-T's `DIS.py`) |
| **Features** | Canny low/high thresholds; DIS preset (ultrafast, fast, medium); compensation (**None** or **ORB + RANSAC homography**, experimental); preview FPS and vector scale |
| **Hardware profile** | **Desktop host (measured)**, or the **Raspberry Pi CM4 1 GB** label (a label only; no performance model) |

### Live simulation

Watch the vision pipeline frame by frame:

- **Views:** source frame, preprocessed grayscale, Canny edges, edge-density heatmap, DIS optical-flow vectors, motion
  magnitude, and compensated flow (when compensation is on).
- **Grid:** 6×4 or 4×4.
- **Scale:**
  - **Absolute**: edge 0–1, motion 0–20 px per frame;
  - **Frame-relative**: display only.
- **Patch inspector:** click any patch to see its edge, motion and compensated values.
- **Performance panel:**
  - throughput and latency (frame age at processing start and at publish);
  - per-stage timing;
  - queue occupancy, and discarded frames by reason;
  - process CPU and memory.

  All figures are measured on this computer.

Videos are listed from the media directory only, by file name. Use **Every frame** playback for reproducible runs.

### Communications

Test the serial link and the receivers without the vision pipeline:

1. Choose the **receiver profile**:
   - **legacy16**, the native LED firmware, which needs the native host;
   - **experimental24**, the virtual receiver.
2. Set the transport:
   - **baud**, **send Hz**, **delay µs**;
   - **drop / corrupt / truncate** probabilities;
   - a **seed**, so faults are reproducible.
3. **Start comms**. Build states with a **pattern** (manual, fill, sequential, checkerboard, single, moving, random),
   **Fill all** or **Single patch**, then **Send packet**, or send continuously. **Advance 1 period** lets one send
   period of virtual time pass without sending.
4. Inspect:
   - the **packet history**: transmitted bytes, header, packed states, wire frame id, and result (accepted, rejected
     or applied);
   - the **receiver output**: the LED states the firmware decoded, or the experimental receiver's state.

Legacy state = (brightness << 2) | depth. **State 0 is not off** (it is 25 % brightness, blinking at 1 Hz).

### Integrated pipeline

The whole chain, live:

1. Pick a source in the configuration panel. Do not start the Live engine.
2. Choose:
   - the **profile**: *Experimental ERM · 6×4 (24 patches)* or *Native legacy LED firmware · 4×4*;
   - the **classifier strategy**;
   - the **experimental** and **legacy mappings**;
   - the **unavailable policy** (*no command for the batch*, or *the mapping's explicit entry*);
   - the **transport faults** and **motor timeout**.
3. **Start integrated.** The panels show:
   - **Vision:** source, preprocessed, edges, edge density, flow, motion magnitude;
   - **Results:** raw and normalized edge density and motion per patch, intended wire state, motor command;
   - **Packets** and **Transmission:** what was sent, what the receiver decoded and authorized;
   - **Tactile output:** the modelled motor response, PWM per channel, and the PCA9685 view when that output is
     active;
   - **Pipeline metrics:** vision FPS, classification time, virtual timing.
4. **Pause source / Resume source**, **Restart**, **Stop**. Profile, classifier, mapping, UART and motor settings are
   fixed until Restart. Normalization and vision settings (except the grid) apply live.

While an integrated session runs, the Live and Communications controls return `409 integrated_session_active`. Stop
it first. Motors are driven only by commands the receiver actually applied.

### Performance lab

Repeatable measurements on the real integrated pipeline:

- **Experiment configuration:**
  - name, input (synthetic, video or webcam; webcam results are observational, not reproducible) and playback;
  - processing width, Canny, DIS preset, compensation;
  - receiver profile, strategy, send rate, transport faults and seed;
  - warm-up and measurement duration (or a frame count);
  - instrumentation (`full` or `reduced`).
- **Sequential sweep:** vary one field over a list of values (process width, strategy, compensation, receiver
  profile, send rate, DIS preset or instrumentation). It is never a Cartesian product.
- **Run.** Progress and live time series are shown while it runs:
  - capture, processing, classification and send rates;
  - superseded frames;
  - UART FIFO;
  - packets accepted / rejected / dropped;
  - backend and native-host CPU and memory.
- **Experiment history:** every run with its status (completed, failed, cancelled, incomplete), stage timing, vision,
  classification, communications and motors. Inspect, delete, or export **JSON**.
- **Comparison:** pick runs and a baseline; differences are shown per metric; export **CSV**.
- **Constrained runs:** records from Docker experiments (§7):
  - **start a run** of the embedded workload from the dashboard (server started with `--allow-container-launch`):
    choose a board (every CM4 and CM5 RAM size, Pi Zero, Pi Zero 2 W, or your saved configurations), a resource
    profile or this computer, and a synthetic scene or a video (not a webcam); watch the progress and the container's CPU and memory; cancel it.
    The host's own sessions are locked while it runs;
  - **review it frame by frame:** timelines of processing time, CPU and memory with the external samples; step or
    play through the frames; each frame is rebuilt on the host with the patch overlay (category and motor state) and
    marked **verified** when it matches the frame the run processed; stage timings, CPU, memory, the nearest external
    sample, the patch values and the packet bytes;
  - compare previous runs, export CSV, import a record, or **delete** runs (their records and saved frames); a footer
    repeats these actions (except import) when the list's toolbar scrolls away. Saved frames survive restarts;
  - inspect the requested limits and what Docker configured and the kernel observed (verified only if all three
    match);
  - see the resource use, CPU throttling, memory peak and the outcome.

If a hardware configuration is active, experiments use its receiver, grid and output. A run that contradicts it is
refused with the reason. Each record stores the configuration that applied.

### Hardware

Describe the target hardware and how the software should run against it. Every change is made in a **draft**:
**Activate** applies it (only when the system is idle), **Revert to active** discards it.

| Section | What you set or see |
|---|---|
| **A · Compute module** | module (Pi Zero / Zero W, Pi Zero 2 W, CM4, CM5, custom), nominal RAM (only the published variants), and its specifications (SoC, CPU, cores, ISA). Custom modules take a board name, cores and architecture. **Start from a preset…** loads a starting point. |
| **B · Resource allocation** | application memory budget (default 75 % of RAM), CPU quota, cpuset, OpenCV threads (automatic or a number), swap. Shown as **Nominal / Requested / Actual (this process)**. |
| **C · Execution mode** | compute mode (**virtual desktop**, **Docker**, **physical Pi**) × receiver (**virtual**, **physical ESP32**), with the receiver firmware. Each combination shows its availability, and unsupported combinations show the reason. **Host-side commands** shows the exact commands to run yourself; this workspace never runs them. |
| **D · Physical transport** | serial port (typed in, never auto-probed), **List ports**, baud. **Connect** (sends nothing) → **Arm** (motor-capable output also needs the shutdown acknowledgement) → **Disarm** → **Disconnect**. Shows bytes written by the sender, refused or dropped frames, and errors. Receiver confirmation is always "none": V1 has no acknowledgement. |
| **E · Output hardware** | **Legacy LED**, **direct ERM**, or **dual PCA9685** (controller A/B addresses, requested and effective carrier, oscillator, I²C speed, failure policy). The PCA9685 view shows per-channel requested, commanded and effective duty, output enable, and the modelled motor response. Test controls: **Enable / Disable outputs**, **Fail next write**, **Recover**. |
| **F · Mapping inspector** | patch index → row/column → controller and channel. |
| **G · Saved configurations** | **Save draft**, **Load**, **Delete**. Files live in `results/hardware/` (or `MEDT_SIM_HARDWARE_DIR`). |

Details: [§5](#5-hardware-configuration) and [docs/hardware-configuration.md](docs/hardware-configuration.md).

## 5. Hardware configuration

A hardware configuration is a JSON file (`schema_version: 1`). Example (`examples/hardware/06_pi_zero_budget.json`):

```json
{
 "schema_version": 1,
 "name": "Pi Zero-inspired budget - 1 CPU, 384 MiB, 1 thread",
 "module": "pi_zero",                       // pi_zero | pi_zero_2_w | cm4 | cm5 | custom
 "ram_mib": 512,                            // must be a published variant of the module
 "custom": null,                            // {name, cores, architecture} for module "custom"
 "resources": {
  "app_memory_mib": 384,                    // null = 75 % of ram_mib
  "cpu_quota": 1.0,                         // null = all nominal cores
  "cpuset": null,                           // e.g. "0-1" (CPU affinity, separate from the quota)
  "cv_threads": 1,                          // null = automatic (never above the CPU quota)
  "swap": "disabled"
 },
 "compute_mode": "docker",                  // virtual_desktop | docker | physical_pi
 "receiver_mode": "virtual",                // virtual | physical_esp32
 "receiver_firmware": "legacy_led_sketch",  // legacy_led_sketch | user_test_firmware_24
 "output": "legacy_led",                    // legacy_led (legacy16) | direct_erm | dual_pca9685 (experimental24)
 "pca9685": {"address_a": 64, "address_b": 65, "carrier_hz": 1000.0, "oscillator_hz": 25000000.0,
             "i2c_hz": 400000, "failure_policy": "hold"},          // hold | disable_outputs
 "serial": {"port": null, "baud": 115200, "write_timeout_s": 0.2}  // port: e.g. "COM5", "/dev/ttyUSB0"
}
```

(The comments are for this README only; JSON files cannot contain them.)

**Ready-made examples** in [examples/hardware/](examples/hardware/):

| File | Purpose |
|---|---|
| `01_desktop_experimental24` | default desktop simulation, 24 patches, direct ERM |
| `02_legacy16_led_virtual` | the native legacy LED firmware receiver |
| `03_cm4_1gb_constrained`, `04_cm4_2gb_constrained`, `11_cm4_4gb_constrained`, `12_cm4_8gb_constrained` | Docker-constrained CM4 budgets (every CM4 RAM size) |
| `05_cm5_2gb_constrained`, `13_cm5_4gb_constrained`, `14_cm5_8gb_constrained`, `15_cm5_16gb_constrained` | Docker-constrained CM5 budgets (every CM5 RAM size) |
| `06_pi_zero_budget` | 1 CPU, 384 MiB, 1 OpenCV thread (an x86 container, **not** ARMv6) |
| `16_pi_zero_2_w_constrained` | Pi Zero 2 W: 4 CPUs, 384 MiB (an x86 container, **not** a Cortex-A53) |
| `07_dual_pca9685_virtual` | the virtual dual-PCA9685 output |
| `08_physical_legacy16_serial_bench` | desktop → physical ESP32 with the legacy LED sketch (type your port first) |
| `09_headless_compute_only` | Pi compute-only runs (`deploy --target none`) |
| `10_pi_to_esp32_legacy16` | Pi → physical ESP32 LED bench test |

To use one, do one of the following:

- copy it into `results/hardware/` and **Load → Activate** it in the Hardware workspace;
- start the server with `--hardware-config <file>`;
- pass it to `medt_container.py`, `preflight` or `deploy`.

None has a serial port, none is armed, and none is a physical motor configuration.

**Three layers, never mixed:**

- **nominal**: the module's published specifications, which are labels only;
- **requested**: your budgets;
- **applied/verified**: what this process or the container kernel actually has.

A Docker CPU quota is never ARM processor speed.

## 6. Configuration reference

### Server options (`python -m medt_sim`)

| Option | Default | Meaning |
|---|---|---|
| `--port N` | 8765 | HTTP port |
| `--host ADDR` | 127.0.0.1 | loopback addresses only; anything else is refused (the API has no network authentication) |
| `--dev-origin URL` | — | extra allowed browser origin (repeatable), e.g. the Vite dev server |
| `--hardware-config FILE` | `MEDT_SIM_HARDWARE_CONFIG` | activate a saved hardware configuration at start |
| `--container` | — | bind 0.0.0.0 inside the container image only |
| `--allow-container-launch` | `MEDT_SIM_ALLOW_CONTAINER_LAUNCH=1` | let the Performance lab start constrained runs of the embedded workload (runs `scripts/medt_container.py`; ADR-0017). Refused with `--container` |

### Environment variables

| Variable | Meaning |
|---|---|
| `MEDT_SIM_TOKEN` | fixed control token for scripts (otherwise a random token per start; the UI fetches it automatically) |
| `MEDT_SIM_MEDIA_DIR` | video directory (default `media/`) |
| `MEDT_SIM_RESULTS_DIR` | experiment results (default `results/experiments/`) |
| `MEDT_SIM_HARDWARE_DIR` | saved hardware configurations (default `results/hardware/`) |
| `MEDT_SIM_CONSTRAINED_DIR` | constrained-run records shown in the Performance lab |
| `MEDT_SIM_HARDWARE_CONFIG` | same as `--hardware-config` |
| `MEDT_SIM_DEV_ORIGINS` | comma-separated extra browser origins |
| `MEDT_SIM_FW_HOST` | path to the native firmware host (default `build/native/medt_fw_host[.exe]`) |
| `MEDT_SIM_CXX` | C++ compiler for the native build (default `g++`) |
| `MEDT_SIM_PORT` | published port for `docker compose`; port checked by `doctor.py` |
| `MEDT_SIM_COMMIT` | commit recorded in container builds and results |
| `MEDT_SIM_IMAGE_TAG` | image used by `medt_container.py` and dashboard-started runs (default `medt-sim:local`) |
| `MEDT_SIM_ALLOW_CONTAINER_LAUNCH` | `1` = same as `--allow-container-launch` |

### Security model

- The server binds to **loopback only**.
- Browsers may call it only from its own origin (`http://127.0.0.1:<port>`, `http://localhost:<port>`) or from
  explicitly allowed development origins. No CORS.
- Every state-changing request needs the per-process token in `X-MEDT-Token`. The token is never logged or written to
  disk.
- Scripts: start the server with `MEDT_SIM_TOKEN=<secret>` and send that header.
- The simulator never talks to Docker. With `--allow-container-launch` (off by default) it may start the host launcher
  `scripts/medt_container.py embedded` with validated arguments (no shell); a container never gets the Docker socket.

## 7. Command-line tools

Run from the repository root with the project venv, and `PYTHONPATH=backend` for `medt_sim` modules.

| Command | Purpose |
|---|---|
| `python scripts/doctor.py [--json]` | installation check |
| `python scripts/smoke_test.py` | end-to-end check of an installation: server, UI, integrated session, shutdown, headless tools (software targets only) |
| `python scripts/build_native.py` | build the native legacy16 firmware host (refuses if the vendored sketch's hash differs) |
| `python scripts/benchmark.py --source synthetic --duration 30` | in-process vision benchmark (JSON; `--source video --video F`, `--grid`, `--cv-threads`, `--compensation`) |
| `python scripts/run_baselines.py --warmup 2 --measure 15 --repeats 3` | desktop baselines (about 5 min; `results/baselines/`) |
| `python scripts/medt_container.py simulator --hardware-config F.json --measure-s 15` | **constrained Mode A:** the full simulator in a container with limits derived from the configuration (or `--profile cm4_budget`, `--cpus`, `--memory-mib`); runs an experiment and stores a verified record in `results/constrained/` |
| `python scripts/medt_container.py embedded ...` | **Mode B:** the embedded workload (the production pipeline only) under limits |
| `python scripts/medt_container.py deploy --hardware-config F.json --port 9750 --duration-s 60 --arm` | the headless runner in a container, bridged to a host serial port |
| `python scripts/medt_container.py env` / `verify` / `endurance` | Docker environment report / limit verification / bounded fault experiment |
| `python -m medt_sim.hardware.preflight --config F.json --smoke [--json]` | device report, dependencies, requested vs detected, short pipeline smoke run |
| `python -m medt_sim.hardware.deploy --target T [--hardware-config F.json] ...` | real-time headless runner. Targets: `none`, `file:cap.v1`, `serial:PORT`, `tcp:HOST:PORT`, `tcp-listen:BIND:PORT`. Options: `--source synthetic\|video\|webcam`, `--duration-s`, `--cv-threads`, `--profile`, `--strategy`, `--width/--height/--fps`, `--arm`, `--out result.json` |
| `python -m medt_sim.hardware.transport list-ports` | list serial devices (opens nothing) |
| `python -m medt_sim.hardware.transport send-test --target serial:loop:// --profile legacy16 --count 3 --arm` | send a few V1 test frames |
| `python -m medt_sim.hardware.bridge receiver --listen 0.0.0.0:9750 --bind-lan --profile legacy16` | virtual receiver on the desktop for a remote runner (`--replay cap.v1` for captures) |
| `python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 --serial COM5 --profile legacy16 --arm` | forward a runner's bytes verbatim to a serial port (`--replay cap.v1` to replay) |

Resource profiles, verification and Mode A/B: [docs/docker.md](docs/docker.md), [docs/container-profiles.md](docs/container-profiles.md).

## 8. Physical deployment (Raspberry Pi and ESP32)

| Guide | Covers |
|---|---|
| [Bench checklist](docs/bench-checklist.md) | the bench day in stages A–G (inventory, desktop, ESP32 comms, Pi preflight, embedded workload, hybrid/replay, end to end), each with a fallback |
| [Raspberry Pi guide](docs/raspberry-pi.md) | identifying the model (Zero / Zero 2 W / CM4 / CM5), install, preflight, compute-only and video workloads, OpenCV threads, V1 capture, Pi → desktop receiver, Pi → ESP32, the ARMv6 reduced replay path, stop and cleanup |
| [ESP32 guide](docs/esp32.md) | board and firmware identification, compatible profiles, baud and V1 format, the legacy16 send-test, capturing bytes, transport errors, stop and disconnect |
| [Physical deployment](docs/physical-deployment.md) | the safety rules and the compute × receiver combinations C–F |

The Pi needs no browser. Install with `requirements-pi.txt` and use `preflight` and `deploy` (§7).

## 9. Safety and limitations

- **Connecting never transmits.** Bytes are written only after an explicit **arm**. Motor-capable output (`direct_erm`,
  `dual_pca9685`, any 24-patch frames) on a physical port also needs the shutdown acknowledgement: the workspace
  checkbox, `output_shutdown_verified: true`, or `--i-have-verified-output-shutdown`. That is **your statement**, not
  an electrical verification. If the output cannot be determined, arming is refused.
- **"Written" is not "received".** V1 has no acknowledgement. Only what you observe on the hardware confirms output.
- **Legacy state 0 is not off**, and there is **no all-off packet**. Stopping or disconnecting the software does not
  stop the receiver: it keeps its last state. Cutting power is the only verified stop.
- **Serial targets:**
  - device paths (and `spy://`) are physical;
  - `loop://` and `socket://` are for software tests;
  - other pySerial handlers are refused.

  `file:` captures accept new or existing regular files only (symbolic links, devices, pipes and directories are
  refused). `--target none` cannot be armed. Packets are never resized, so 24-patch frames are refused for a 16-patch
  configuration.
- **Firmware:** this project never flashes a board and never edits the vendored sketch. The legacy sketch targets a
  **classic ESP32**, not an ESP32-S3. No 24-patch firmware exists here; experimental24 is a virtual receiver.
- **Not modelled:** current, power, supply droop, back-EMF, heat. You need a correctly sized supply, a common ground,
  flyback diodes and a reachable power switch.
- **Not verified:** any physical device; the original Pi Zero (ARMv6); performance on any Raspberry Pi.
- Classifiers, mappings, normalization and motor parameters are **examples**, not validated clinical settings.

## 10. Files, data and privacy

| Path | Contents | In Git? |
|---|---|---|
| `media/` | your videos (read only by name) | **never** (gitignored) |
| `results/experiments/`, `results/constrained/`, `results/hardware/`, `results/baselines/`, `results/container/` | experiment records, constrained-run records, saved configurations, baselines, container outputs | **never** (gitignored) |
| `build/native/` | native firmware host | no |
| `frontend/dist/`, `frontend/node_modules/` | built UI, npm packages | no |
| `examples/hardware/` | example configurations | yes |

Everything stays on your computer; nothing is uploaded. Delete results from the Performance lab (experiment history or constrained runs) or by
removing the directory. To use the MED-T reference clip (Apache-2.0), see [docs/setup.md §5](docs/setup.md#5-video-files).

## 11. Troubleshooting

| Symptom | Fix |
|---|---|
| UI shows "Backend unavailable" | the server is not running on that port; start it, or check `doctor.py` |
| `GET /` returns 404 JSON | the UI is not built: `cd frontend && npm ci && npm run build` |
| legacy16 receiver "unavailable" | build the native host: `python scripts/build_native.py` (needs `g++`) |
| 403 `missing_or_invalid_token` from a script | start with `MEDT_SIM_TOKEN=...` and send `X-MEDT-Token` |
| 403 `forbidden_origin` with `npm run dev` | start the server with `--dev-origin http://127.0.0.1:5173` |
| 409 `integrated_session_active` | stop the integrated session first |
| 422 `invalid_geometry` | processed size too small: increase the processing width |
| Video not listed | wrong directory or extension; check `GET /api/sources` |
| "camera N is not accessible" | the camera is in use, or blocked by OS privacy settings |
| Port already in use | another instance is running; stop it or use `--port` |
| Serial port won't open | close the Arduino serial monitor; on Linux, join the `dialout` group and log in again |

More: [docs/setup.md §9](docs/setup.md#9-troubleshooting).

## 12. Development and tests

```sh
PYTHONPATH=backend .venv/Scripts/python -m pytest -q          # backend (Linux: .venv/bin/python)
cd frontend && npm run typecheck && npm test && npm run build # TypeScript, Vitest, production build
cd frontend && npx playwright test                            # Chromium end-to-end (starts its own backend on :8799)
```

For UI hot reload, run `run_windows.ps1 -DevOrigin http://127.0.0.1:5173`, then `cd frontend && npm run dev`, and
open http://127.0.0.1:5173.

Do not run the backend suite alongside builds or benchmarks: some timing tests are load-sensitive. Tests marked
`timing` assert this machine's real-time rates and deadlines (`-m "not timing"` excludes them). They are
informational on shared CI runners (TD-06). The `macOS` GitHub workflow runs setup, `doctor.py`, `smoke_test.py`,
the backend suite, the frontend checks and Chromium on Apple Silicon.

Layout:

| Path | Contents |
|---|---|
| `backend/medt_sim/` | `vision/`, `comms/`, `tactile/`, `integration.py`, `perf/`, `hardware/`, `api.py`, `contracts.py` |
| `frontend/src/` | the React/TypeScript UI |
| `scripts/` | tools |
| `docs/` | documentation |

Contributor rules are in [AGENTS.md](AGENTS.md); the developer guide is [docs/developer-guide.md](docs/developer-guide.md).

## 13. Documentation map

| | |
|---|---|
| Start | [Setup](docs/setup.md) · [Release notes 0.10.0rc2](docs/release-0.10.0rc2.md) · [0.10.0rc1](docs/release-0.10.0rc1.md) · [Launch and frame review handoff](docs/phase-08-handoff.md) · [Release notes 0.9.0rc1](docs/release-0.9.0rc1.md) · [Release handoff 0.9.0rc1](docs/phase-07-release-handoff.md) · [Developer guide](docs/developer-guide.md) |
| Hardware | [Hardware configuration](docs/hardware-configuration.md) · [Hardware profiles](docs/hardware-profiles.md) · [Examples](examples/hardware/) |
| Bench | [Bench checklist](docs/bench-checklist.md) · [Raspberry Pi](docs/raspberry-pi.md) · [ESP32](docs/esp32.md) · [Physical deployment](docs/physical-deployment.md) |
| Runtime | [Integrated runtime](docs/integrated-runtime.md) · [Tactile components](docs/tactile-components.md) · [Native firmware host](docs/native-firmware-host.md) · [Virtual UART](docs/virtual-uart.md) · [Binary protocol](docs/binary-protocol.md) · [Communications testing](docs/communications-testing.md) |
| Experiments | [Performance lab](docs/performance-lab.md) · [Docker](docs/docker.md) · [Container profiles](docs/container-profiles.md) |
| Design | [Architecture](docs/architecture.md) · [System contracts](docs/system-contracts.md) · [ADRs](docs/adr/) · [Limitations](docs/simulation-limitations.md) · [Technical debt](docs/technical-debt.md) · [Provenance](PROVENANCE.md) |
| History | phase handoffs `docs/phase-*-handoff.md` |

## 14. Licence

Apache License 2.0 ([LICENSE](LICENSE)), the same licence as the MED-T repository. Code derived from
McMaster-MED-T/MEDT_SensorySubstitution keeps its upstream attribution: see [NOTICE](NOTICE) and
[PROVENANCE.md](PROVENANCE.md). The vendored firmware sketch is hash-pinned and unmodified.

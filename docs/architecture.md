# Simulator Architecture

Status: **implemented through 0.10.0rc2.** The structure dates from Phase 2; later phases are added in §4-7 and their own documents.

- Sections 1-3 and 5-8 describe code that exists in this repository.
- Section 4 (firmware and virtual hardware) is the original Phase 1 plan. What was built is in `native-firmware-host.md`, `virtual-uart.md`, `tactile-components.md` and `integrated-runtime.md`.
- Evidence for upstream behaviour is in `repository-audit.md`; decisions are in `adr/`.

## 0. Phase 1.1 amendments (summary)

| Topic | Decision | Record |
|---|---|---|
| Frontend | React + TypeScript + Vite, with Canvas for high-frequency drawing. Supersedes ADR-0005. | ADR-0007 |
| Grids | Two processing grids: `6x4` (intended system, default) and `4x4` (legacy validation). Features are computed directly on the selected grid; no truncation of 24 to 16. Camera grid, logical patch ids, physical motor placement and firmware channel mapping are kept separate. | ADR-0008 (amends ADR-0006) |
| Protocol | V1 (COBS, CRC-8, LE frame id, explicit count, 4-bit states, 0x00 delimiter, 115200 8N1) is the compatibility baseline. The `main` 17-byte skeleton is **not** adopted. Native legacy 16-patch firmware and any experimental 24-patch receiver will be distinguished. New state semantics need a new protocol version. | ADR-0009 |
| Combined pipeline | Not in any visible branch, though reportedly demonstrated on 2026-11-24. Edge density and DIS run as independent extractors, and a `CombinedStrategy` extension point accepts a combined implementation later. No combined classifier ships. | ADR-0010, `combined-pipeline-integration.md` |
| CV | Depth Anything V2 is excluded. Aspect ratio is preserved by default; frames are never mirrored unless explicitly configured; compatibility modes are labelled. | §3 |
| Compensation | Uncompensated DIS is the baseline. The production ORB + homography method is an optional experimental mode with explicit status. | §3.3 |
| Classification | Not part of Phase 2; implemented in Phase 4 (`tactile-components.md`). The contract stays extensible: nine-state, configurable levels and patterns, explicit off, weighting. | `system-contracts.md` §5 |
| Instrumentation | Real measurements from Phase 2 onwards. The CM4 profile labels only and never estimates. | §5.1 |
| Hardware | CM4 1 GB, ESP32-S3-WROOM-1, DFR1154, 5 V ERM. Windows native; Docker is optional and not required. Proposed (2026-12-04, not final): 24 per-motor MOSFET ERM modules on 2× PCA9685 (I2C 0x40/0x41). Phase 6A adds a register-level PCA9685 model; the electrical design is not simulated. | `hardware-profiles.md` §4.3 |

## 1. Pipeline: upstream versus simulator

**Upstream (disjoint scripts):** see `repository-audit.md` §2. No committed code combines edge density with DIS.

**Simulator (implemented, Phase 2):**

```text
FrameSource (synthetic | video | webcam)
  └─ capture thread ──▶ LatestSlot (capacity 1)
                          └─ processing thread
                               preprocess (rotate → [mirror] → resize → gray)        shared grayscale
                               ├─ EdgeDensityExtractor  (Canny → edge px / valid px)   production-derived
                               ├─ DisFlowExtractor      (DIS → per-patch |flow|, dx, dy) production-derived
                               │     └─ [HomographyCompensator → residual]             experimental, optional
                               └─ FeatureFrame (one per frame id; both feature sets)
                                     └─ [CombinedStrategy]                              extension point, none by default
  publisher thread (preview_fps) ──▶ LiveMessage JSON ──▶ /ws/live ──▶ React UI (Canvas)
```

## 2. Module layout (actual)

```text
backend/medt_sim/
  contracts.py          Pydantic models (authoritative); JSON Schema exported for the frontend
  sources.py            SyntheticSource, VideoFileSource (media dir only), WebcamSource, probe
  vision/
    preprocessing.py    rotation, explicit mirror, aspect-preserving or reference-stretch resize, gray
    grid.py             6x4 / 4x4 linspace grids, row-major ids, pixel bounds
    edge_density.py     EdgeDensityExtractor
    optical_flow.py     DisFlowExtractor (owns previous frame + reset rules), aggregation, vector subsampling
    motion_compensation.py  HomographyCompensator (experimental) + plausibility checks
    pipeline.py         FeaturePipeline: shared preprocessing → extractors → FeatureFrame
    reference/          production-derived functions with provenance headers (Apache-2.0)
  extensions.py         CombinedStrategy protocol + registry
  engine.py             threads, LatestSlot, control, config revisions, publisher
  telemetry.py          rolling stats, rate meters, psutil sampler, host provenance
  perf/                 Phase 5A: stats (type-7 percentiles, reservoirs, definitions), resources (psutil),
                        live (event bus, rolling live metrics), experiments (runner, store, compare, CSV);
                        Phase 5B: embedded (headless CM4-intended workload), cgroup (cgroup v2 parsing),
                        container (HOST-side controller: profiles, verification, Engine-API monitoring, outcomes),
                        constrained (Laboratory read/compare/import of constrained records), limitcheck, endurance
  api.py                FastAPI REST + /ws/live, localhost-only
backend/tests/          pytest (unit, runtime, API, reference compatibility, opt-in webcam)
frontend/src/
  contracts/            schema.json + generated.ts (generated, never hand-edited)
  api/ hooks/           REST client, WebSocket hook
  visualization/        imperative canvas drawing (heatmaps, vectors, grid, hit-testing)
  components/ workspaces/  React layout, config, inspector, performance
frontend/e2e/           Playwright tests against the real backend
scripts/                export_schemas.py, setup_windows.ps1, medt_container.py (host-side Docker launcher),
                        run_phase5b_matrix.py, report_phase5b.py, compare_embedded.py
Dockerfile, compose.yaml, .dockerignore, constraints.txt   Phase 5B Linux container (ADR-0015, docs/docker.md)
```

Boundaries:

- `vision/*` and `sources.py` do not import `engine`, `api` or `telemetry`.
- `engine` does not import `api`.
- `perf` observes the engines through events and snapshots. It changes state only through `IntegrationCoordinator` (`configure_and_start`, `stop(owner)` and the gated config routes).
- The browser is a passive subscriber: it can change configuration and control the engine through validated REST calls, but it cannot affect the processing rate.
- Phase 5B: `perf/container.py` runs only on the host (it shells out to the Docker CLI and reads the Engine API). The simulator never imports it for control; `perf/constrained.py` imports only its record schema constant. `perf/embedded.py` composes `vision.pipeline`, `tactile.classify`, `integration.export_wire_states` and `comms.v1`, and adds no algorithm of its own.

## 3. Computer vision

### 3.1 Reuse (ADR-0002, unchanged)

Function bodies are reproduced unchanged in `vision/reference/`. Module globals became keyword parameters with the production defaults. `test_reference_compat.py` checks these against the original files loaded with `ast` (see `PROVENANCE.md`).

### 3.2 Stages as implemented

| Stage | Implementation | Reference relationship |
|---|---|---|
| Rotation | `rotation_deg` ∈ {0, 90, 180, 270}, explicit | simulator |
| Mirror | Off by default; `mirror_horizontal` is a compatibility option | `main` edge pipeline mirrors (line 368) |
| Resize | `preserve_aspect` (default): width = `process_width`, height from aspect, `INTER_AREA` when downscaling. **No padding and no cropping**, so the valid region is the whole processed image. `reference_stretch`: `cv2.resize(img, (w, h))` with default `INTER_LINEAR`, exactly as `DIS.py:390`. | DIS.py stretches 9:16 to 3:4 |
| Grayscale | Once, after resizing; shared by both extractors | edge pipeline converts at full resolution |
| Grid | `np.linspace` bounds over the valid region (from `main` `patch_means`); every pixel in exactly one patch; ids `row*cols+col` | `DIS.py` floor-divides and drops remainder pixels (documented test) |
| Edge density | `cv2.Canny(gray, low, high)`, then `count_nonzero / patch.size` per patch | numerically equal to `edge_density_patch_values` (atol 1e-6) |
| DIS | `DISOpticalFlow_create(preset)` created once per flow config, then `calc(prev, cur, None)` | ULTRAFAST is the reference preset |
| Aggregation | mean `cv2.magnitude` over finite pixels; also mean dx, dy and px/s; a patch is invalid if < 50 % of its pixels are finite | equal to `calculate_dense_flow_grid` when bounds coincide |
| Compensation | `estimate_global_camera_flow` (ORB 1000, ratio 0.75, RANSAC 3 px), then plausibility checks (inlier ratio ≥ 0.3, max predicted shift ≤ 100 px), then residual | upstream falls back to raw flow silently; the simulator reports `null` plus a status |

### 3.3 Flow history and discontinuities

`DisFlowExtractor` stores the previous grayscale frame with its frame id, source index and source time. Flow is computed only if every one of the following holds:

- a previous frame exists;
- it has the same processed shape;
- the source index has increased;
- `0 < dt ≤ max_frame_gap_s` (default 0.5 s).

Otherwise the frame carries `flow_reset_reason`, and its motion values are `null`. Explicit resets:

- new session or source;
- restart;
- video loop wrap (`source_discontinuity`);
- preprocessing or flow config change;
- webcam resume after pause.

Grid changes do **not** reset flow: the flow field is computed on the full image and only re-aggregated.

Dropped frames: in realtime mode the processor takes the newest frame, so a flow pair can span several source frames. `flow_interval.frame_gap` and `dt_s` record this exactly. `motion_raw_px` is displacement per *processed pair*; `motion_raw_px_per_s` divides by the source-time interval. The two must not be confused.

### 3.4 Compensation evaluation

Implemented in Phase 2: `none` (baseline) and `homography_orb` (production-derived, experimental).
The *median* and *affine* rows below are still proposals; they are not implemented.

Measured cost of `homography_orb` at 320×569 on the desktop host is about 9-17 ms per frame (p50), see the Phase 2 handoff. This answers the Phase 1 note "unmeasured; expected to be the most expensive".

| Method | Cost | Handles | Fails on |
|---|---|---|---|
| Disabled | 0 | — | Any head motion floods every patch with flow. This is the baseline, kept for comparison. |
| Median flow subtraction | about 1 ms (median of a subsampled field) | pure translation-like image shift (yaw or pitch at long range) | roll (rotation about the optical axis), zoom or forward motion (radial field), and a foreground object covering more than half the frame (the median follows the object) |
| Robust affine (RANSAC on about 300 DIS vectors from a grid; `estimateAffinePartial2D`) | about 1-2 ms | yaw, pitch, roll, small scale | strong parallax (near and far scenes don't share one affine), wide-angle distortion (the field is not affine near the edges), low texture |
| ORB + homography (production `DIS_SubtractRotation.py`) | ORB detect ×2 + match + full-frame `perspectiveTransform`. **Unmeasured; expected to be the most expensive.** | pure rotation (a homography is exact for rotation about the camera centre) and planar scenes | translation with depth variation, few features, repeated texture. Its fallback silently uses raw flow. |
| Essential matrix (`Odemetry.py`) | sparse LK + RANSAC | gives R and scale-free t | needs calibrated intrinsics (only guessed today) and enough parallax. Not baseline. |

**Recommendation.**

- Ship `none`, `median` and `affine_ransac` as simulator-specific methods, and `homography_orb` as the production-derived method.
- Report a per-frame `status` and inlier ratio, and let classification optionally **suppress output** when compensation fails, rather than presenting raw flow as residual.
- Future work (Phase 5+, only if measured to be needed):
  - IMU-aided rotation compensation, since the DFR1154 has no IMU (verify);
  - lens undistortion after DFR1154 calibration;
  - foreground-mask exclusion from the global estimate.

### 3.5 What the metrics mean

Unchanged:

- **Edge density** is a texture proxy.
- **DIS magnitude** is apparent image motion.
- Neither metric is depth or distance.

## 4. Firmware and virtual hardware (Phase 3: implemented; ERM still a plan)

> **Phase 3 as built (2026-11-30).** The implementation differs from the plan below in these places:
> - **Paths:** `backend/medt_sim/comms/{v1,uart,states,receivers,native_host,runtime}.py`, with the host and mocks in `comms/native/`.
> - **IPC:** `RX <t0_us> <byte_us> <hex>` / `RUN <until_us>` / `STATE` / `QUIT`.
> - **Timing:** virtual time advances one send period per tick.
> - **Faults:** drop, single-bit corrupt, truncate and FIFO overflow only.
> - **I2C time:** not modelled.
> - **24 patches:** option (a), a Python experimental receiver.
>
> See `docs/native-firmware-host.md`, `docs/virtual-uart.md` and `docs/phase-03-handoff.md`.
> §4.4 (ERM) remains a Phase 4 plan.

> **Phase 4B (integrated pipeline).** `backend/medt_sim/integration.py` (`IntegrationCoordinator`, ADR-0014) runs vision → Phase 4A classification → canonical export → V1 → virtual UART → receiver → receiver-authorized output as one session. It coordinates one vision session and one comms session through their accepted lifecycles and refuses standalone control while it owns them. The modeled `ErmArray` (Phase 4A, illustrative parameters) is driven only from the comms runtime's receiver-applied log, at receiver virtual time; the legacy profile shows the native firmware's own LED output. See `docs/integrated-runtime.md`.

> Phase 1.1: Phase 3 must label "native legacy 16-patch firmware (unmodified)" separately from any "experimental 24-patch receiver". The compatibility adapter or derived sketch described below falls under the latter. See ADR-0009.

### 4.1 Native execution of the real firmware (ADR-0003). **Feasible; demonstrated in Phase 1.**

The V1 sketch touches hardware only through `Serial.available/read`, `millis`, `delayMicroseconds`, `pinMode`, `digitalWrite`, `Wire.begin` and `Adafruit_PWMServoDriver::{begin,setPWMFreq,setPin}`. The Phase 1 spike compiled it **unmodified** with g++ 6.3 against mock headers and ran `setup()`, `receiveDepthData()` and `loop()`.

Production design:

- **Firmware host** (`firmware/native/host_main.cpp`): one executable per sketch variant. It `#include`s the vendored sketch and implements the mock HAL.
  - **Virtual clock:** `micros_now`. `delayMicroseconds(n)` advances it by n, `delay` advances it by ms, and `millis()` = `micros_now/1000`.
  - Every `digitalWrite` and `setPin` is appended to a trace with `t_us`.
  - **I²C cost:** each `setPin` can optionally advance the clock by a configurable I²C transaction time (default 0; PCA9685 at 100 kHz is about 0.5 ms per write, provisional). This matters because the multiplex loop does 16 `setPin` writes per frame.
  - **stdin protocol** (line-oriented): `RX <hex>` queues UART bytes. `RUN_US <n>` calls `loop()` until the virtual clock has advanced by n µs, draining the RX queue byte by byte at the configured baud. `STATE` dumps `depthGrid`/`brightnessGrid`.
  - **stdout:** JSON-lines trace records.
- **Bridge** (`firmware/bridge.py`): owns the subprocess and advances virtual time in lock-step with wall time (or faster, for offline replay).
- **Why a subprocess, not a ctypes DLL:**
  - sketches use global state, so one process per instance resets cleanly;
  - no ABI issues across MinGW, MSVC and WSL;
  - a crash in firmware code can't take down the server;
  - it works identically under WSL2 and Docker.
- **Reject reasons:** the sketch drops bad packets silently. The host can classify them **without modifying the sketch** by running the same checks on a copy of the bytes in the host (labelled "host-side diagnosis"). It must never claim that firmware reported them.

### 4.2 Where the real firmware can't be used

| Need | Real firmware? | Plan |
|---|---|---|
| 16-patch V1 → 4×4 LEDs | **Yes**, unmodified | native host |
| 24-patch V1 | **No.** `num_LED` is a compile-time `const int` derived from `num_rows=4`, `num_cols=4`, with no override hook. | (a) `compat_decoder.py`: a Python **compatibility adapter**, labelled as such, golden-tested to match the native decoder byte for byte at N=16 and the encoder at N=24; **or** (b) a mechanically derived sketch variant with `num_cols` changed, kept in `vendored/derived/` with a diff and justification. Option (b) only if the team confirms a 24-channel V1 board is intended (Q-03). |
| ERM firmware | **Does not exist** | The ERM output model consumes `ChannelDrive` derived from whichever firmware output is selected. It is labelled "ERM model driven by LED firmware PWM", not "ERM firmware". |
| Legacy JSON `src/main.cpp` | Possible (needs an ArduinoJson host build) | Deferred, not in the MVP. |

### 4.3 Virtual UART

- **Serialisation time:** `len(wire) * bits_per_byte / baud`, with `bits_per_byte = 10` for 8N1 (configurable). A 19-byte packet takes 1.65 ms at 115200.
- **Bounded TX buffer** (default 256 B, configurable). Policy when full: drop the newest packet (default) or block. Drops are counted.
- **Fault injection,** using a seeded RNG for reproducibility:
  - drop per packet with probability p;
  - bit-flip per byte with probability q;
  - fixed plus jitter delay;
  - burst loss;
  - byte duplication;
  - mid-packet truncation.
- **Delivery:** bytes go to the firmware host in time order, chunked at the byte rate.
- **Decoder errors** are observed as "packet not applied" from the firmware trace, plus host-side diagnosis.

### 4.4 ERM response model (provisional)

- **Commanded:** `duty_c(t) ∈ [0,1]` per channel, from the PCA trace (time-averaged over the PWM period and the multiplex cycle).
- **Estimated physical response:** a first-order lag with a start-up threshold.
  - `target = 0` if `duty_c < d_start`, else `(duty_c - d_start)/(1 - d_start)`.
  - `τ_up` while accelerating, `τ_down` while decelerating.
  - Output: `speed_frac`, plus an optional vibration amplitude proxy ∝ speed².
- **Provisional defaults,** flagged `model_calibrated=false` until measured on the real 9 000 RPM motor module: `d_start = 0.25`, `τ_up = 40 ms`, `τ_down = 80 ms`. These are placeholders, not datasheet values.
- **Multiplexing caveat:** the LED firmware time-multiplexes 4 rows at 1 ms each. A row-multiplexed ERM would see 25 % duty bursts at 250 Hz, which an ERM low-pass filters. The model shows this effect, but **it does not mean the ERM driver will be multiplexed**. The topology is unconfirmed.

### 4.5 LED output

`output/led_matrix.py` reconstructs the perceived brightness per LED from the trace:

- the row GPIO is HIGH and the column `setPin` value is below 4096 (active-low inverted);
- averaged over a 20 ms window.

It renders the physical 4×4 with the firmware transpose applied. A physical LED board can be driven later by sending the same bytes over PySerial (HIL).


## 5.0 Phase 2.1 revision

Sections 5-5.1 below describe Phase 2. Phase 2.1 replaced the lifecycle and accounting:
- **ADR-0011:** session-scoped engine, lifecycle lock, transactional source switch, continuity generations, worker-owned sources, bounded shutdown.
- **ADR-0013:** common-window throughput, disjoint accounting, frame-identity presentation in the UI.
- **ADR-0012:** local browser security.
- **CV-02:** `vision/geometry.py` validates processed geometry.

Where 5-5.1 disagree with these ADRs, the ADRs win.

## 5. Real-time execution model (ADR-0004, implemented)

| Thread | Responsibility | Bounded by |
|---|---|---|
| `capture` | Reads the source. **realtime:** paced at nominal FPS for seekable sources; `LatestSlot.put` overwrites, and the superseded frame counts as `superseded_by_newer_frame`. **every_frame:** `put_wait` blocks until the slot is empty, with no drops. Webcams are always realtime. | `LatestSlot` capacity 1 |
| `processing` | Takes the newest frame. Applies a pending config **between** frames, so every `FeatureFrame.config_revision` matches the parameters used. Runs the pipeline and stores `latest`. Optional `max_fps` rate limit. | — |
| `publisher` | At `preview_fps`: JPEG-encodes previews, subsamples flow vectors, builds a telemetry snapshot and serialises **one** JSON message. Lives for the engine's lifetime. | one cached message |
| asyncio (uvicorn) | REST handlers run engine calls in `asyncio.to_thread`. Each WebSocket client loop sends the latest cached message when its sequence number changes. A slow client delays only its own coroutine. | per-client 1 message |

- **Accounting:** after `stop()`, `captured == processed + dropped` (tested). Drop reasons: `superseded_by_newer_frame`, `discarded_on_stop`, `discarded_on_restart`.
- **Monotonic time:** `perf_counter_ns`, reported relative to `epoch_wall_time`.
- **Shutdown:** a stop event, joins with a 5 s timeout (an error if exceeded), source `release()`, and the FastAPI lifespan calls `engine.shutdown()`. `test_start_stop_repeatedly_without_leaks` checks this 20 times.
- **No multiprocessing:** measured processing at 320 px wide takes about 3-6 ms per frame (§`phase-02-handoff.md`), well within a 33 ms budget. Revisit only if profiling on the CM4 shows GIL contention.

### 5.1 Instrumentation (implemented)

Capture, processing and publish FPS (2 s window). Per-stage ms (last, mean, p50, p95, p99 and max over a 10 s window):

- `preprocess`
- `edge_density`
- `dis_flow`
- `flow_aggregation`
- `motion_compensation`
- `combined_strategy`
- `total`

Also reported:

- frame age at processing start and at publish;
- captured, processed and dropped counts, with drops by reason;
- slot occupancy and capacity;
- process CPU % (psutil; sum over cores) and RSS;
- host provenance (CPU, threads, OS, Python, OpenCV).

`measurement_class` is always `desktop_measured`. The `cm4_1gb` profile changes only the label and the warning text, and **never** produces estimated values.

## 6. Application stack (as built)

| Component | Status |
|---|---|
| Python 3.14.2, OpenCV 5.1 (headless), NumPy 2.5 | used; pinned in `requirements.txt` |
| FastAPI 0.165, uvicorn, Pydantic 2.14, psutil | used |
| React 19, TypeScript 7, Vite 8 | used (ADR-0007) |
| Canvas 2D | all images, heatmaps, vectors and overlays |
| Vitest + Testing Library (jsdom) | component and hook tests |
| Playwright 1.65 (Chromium) | browser tests against the real backend |
| json-schema-to-typescript | generates `generated.ts` from Pydantic JSON Schema |
| Native C++ firmware host (g++ C++14, subprocess) | Phase 3 (built by `scripts/build_native.py`) |
| PySerial 3.5 | Phase 6A physical transport (`hardware/transport.py`); the integrated runtime still uses the virtual UART |
| Docker / WSL2 | optional, not required (Docker is not on PATH on the dev machine) |

### 6.1 Phase 6A hardware layer (ADR-0016)

`backend/medt_sim/hardware/`:

- **Configuration.** The `HardwareConfig` registry and `HardwareManager` handle activation at idle boundaries and
  apply OpenCV threads in Mode A.
- **Output stage.** A virtual dual PCA9685 + I²C stage sits between the receiver-authorized ERM commands and a second
  instance of the existing ERM model. It is used only when `IntegrationConfig.output = dual_pca9685`.
- **Transport.** `PacketTransport` is the single boundary for V1 bytes leaving the process. Inputs are the comms
  runtime's `packet_tap` (Mode A) and the `Workload` sink (Mode B deployment runner). Outputs are serial, TCP or file.
- **Host-side tools.** Bridges and preflight are host-side command-line tools.

The application never runs a shell and never talks to Docker itself. The one exception to "you run the commands" is
opt-in (`--allow-container-launch`, ADR-0017): the Performance lab may start the host launcher
`scripts/medt_container.py embedded` with validated arguments. See [hardware-configuration.md](hardware-configuration.md).

## 7. UI

**Live workspace (implemented):**

- Application shell: status pills, and controls (start, pause/resume, restart, stop) enabled per state.
- Seven synchronised canvas views:
  - source frame;
  - grayscale;
  - Canny edges;
  - edge-density heatmap;
  - DIS vectors;
  - DIS magnitude heatmap;
  - compensated flow (experimental).
- Display options: grid, patch-id and value overlays, and absolute or frame-relative heat scale (display only).
- Patch inspector, with selection shared across all views and the table.
- Performance panel.
- Configuration panel, validated by the backend.

**Integrated pipeline workspace (Phase 4B, implemented):** session controls, vision views of the integrated session, classification grid, packets linked to results, receiver-authorized tactile output (modeled ERM or firmware LEDs), patch inspector and wall-clock/virtual metrics. See `docs/integrated-runtime.md` §10.

**Other workspaces (implemented):**

- Communications (Phase 3): packets, virtual UART and receivers;
- Performance lab (Phase 5): experiments, sweeps, comparison, and constrained runs with frame review (ADR-0017);
- Hardware (Phase 6A): hardware configuration, physical transport and the PCA9685 view.

The originally planned "tactile lab" and "experiments" workspaces were absorbed by the Integrated pipeline and the
Performance lab.

## 8. Repository organisation and future integration (ADR-0001, unchanged)

- Production-derived code lives only in `backend/medt_sim/vision/reference/`, with provenance headers, `PROVENANCE.md` and `LICENSES/Apache-2.0.txt`.
- Paths are package-relative.
- The media directory is configurable with `MEDT_SIM_MEDIA_DIR`.
- Reference checkouts are needed only for the compatibility tests (`MEDT_REFERENCE_ROOT`, `MEDT_REFERENCE_MAIN_ROOT`).

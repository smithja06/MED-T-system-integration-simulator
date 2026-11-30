# Simulator Architecture

Status: Phase 1 proposal. Evidence for existing behaviour is in `repository-audit.md`. Decisions are recorded in `adr/`.

## 1. Pipeline as it actually exists versus as intended

**Exists in source.** These are disjoint scripts, and nothing connects them end to end.

```text
[file/webcam] ─ resize 720x960 (stretch) ─ gray ─ DIS ULTRAFAST ─ 6x4 mean |flow| ─ imshow        (DIS.py)
[file/webcam] ─ resize 580x720 ─ gray ─ DIS ─ minus ORB+RANSAC homography flow ─ 6x4 ─ imshow      (DIS_SubtractRotation.py)
[webcam] ─ flip ─ Depth Anything V2 + Canny edge density ─ 6x4 ─ percentile 3-level ─ e*3+d ─ SK17 bytes ─ print   (main: EdgeDensity/…)
[webcam] ─ gray ─ 4x6 mean ─ min/max 3-level ─ b<<2 ─ V1 packet (24) ─ print / COM6   (brightnessThreshold.py)
[webcam] ─ Depth Anything 4x4 + gray 4x4 ─ (b<<2|d) ─ V1 packet (16) ─ UART 115200 ─▶ ESP32 V1 decoder ─ PCA9685 4x4 LEDs
                                                                                  (Heatmap_Create&Send.py → ESP32_CodeForHeatmap.cpp)
```

**Intended (from the brief):** Camera → preprocess → CM4 → edge density + DIS → compensation → 24-patch features → classification → binary packet → UART → ESP32 → ERM array.

The simulator **composes the intended pipeline from the existing production pieces**. It labels each composition step that does not exist upstream as simulator-specific.

## 2. Process and module layout

```text
simulator/                    # Python package, importable without the UI
  contracts/                  # Pydantic models (authoritative), JSON-Schema export
  sources/                    # webcam, video file, synthetic patterns; capture worker
  cv/
    production/               # production-derived functions, with provenance headers
      dis_flow.py             #   from DIS.py (calculate_dense_flow_grid, DIS params)
      homography_comp.py      #   from DIS_SubtractRotation.py (estimate_global_camera_flow)
      edge_density.py         #   from main:EdgeDensity/... (patch_means, edge_density_patch_values,
                              #     percentile_thresholds, classify_three_level)
      brightness.py           #   from brightnessThreshold.py (adaptive min/max)
    compensation.py           # simulator: none / median / affine-RANSAC (+ wraps homography)
    features.py               # simulator: builds PatchFeatures from production functions
    classify.py               # simulator: presets, smoothing, hysteresis
  protocol/
    codecs.py                 # state codecs (v1_bd_nibble, sk17_dense, intensity5_experimental)
    v1.py                     # production-derived V1 encoder (byte-identical to fixtures)
    fixtures/                 # golden fixtures + manifest (reference SHA, generator version)
  transport/
    virtual_uart.py           # baud timing, bounded buffer, drop/corrupt/delay, seeded RNG
    serial_port.py            # PySerial adapter for HIL (Phase 8)
  firmware/
    bridge.py                 # spawns native firmware host, steps virtual time, parses trace
    native/                   # C++: mock HAL + host main; production sketch included by path
      mock_arduino/  host_main.cpp  CMakeLists.txt or build.py
    vendored/                 # pinned copy of production sketch(es) + NOTICE + SHA
    compat_decoder.py         # labelled compatibility adapter (24-patch V1) when no firmware exists
  output/
    led_matrix.py             # reconstruct LED duty from PCA/GPIO trace
    erm_model.py              # first-order ERM response, provisional constants
  runtime/
    engine.py                 # workers, queues, scheduler, shutdown
    telemetry.py              # metrics ring buffers, percentiles, resource sampling
  server/
    app.py                    # FastAPI: REST config + WebSocket telemetry/preview
    static/                   # browser UI (no build step for MVP; see ADR-0005)
configs/                      # hardware profiles, experiment presets (JSON)
tests/                        # pytest; native tests run via the bridge
```

Boundaries:

- `simulator.cv`, `protocol`, `transport`, `firmware` and `output` have **no dependency** on `server` or `runtime`. Each can be tested headless.
- The runtime depends on them. The server depends only on the runtime's public API.
- Nothing hard-codes a repository location. The production sketch path comes from `simulator/firmware/vendored/` (default) or the `MEDT_REFERENCE_ROOT` env var for compatibility runs.

## 3. Computer vision architecture

### 3.1 Reuse strategy (ADR-0002)

None of the production CV files can be imported: each runs its capture loop at module import. The functions themselves are pure and small. Therefore:

- **Vendor the needed functions** into `simulator/cv/production/` with:
  - a provenance header (source path, branch, SHA, line range, Apache-2.0 notice);
  - the **unchanged function body**, with module globals turned into parameters and defaults equal to the production constants.
- **Compatibility tests** load the original functions from the reference checkout via `ast` extraction (the same technique as the Phase 1 spike). They assert numerically identical outputs on frames from `IMG_4228.MOV`. These tests are skipped when `MEDT_REFERENCE_ROOT` is unset, so the simulator stays self-contained.
- Everything else (resize policy, compensation variants, normalisation, hysteresis) is simulator-specific and labelled as such.

### 3.2 Stages

| Stage | Baseline (production-derived) | Configurable / experimental (simulator) |
|---|---|---|
| Resize | stretch to 720×960 (`DIS.py`) | letterbox or crop to preserve aspect; any size, default 240×320 for CM4 realism |
| Grey | `cv2.cvtColor` BGR→GRAY | — |
| Edge density | Canny(60,150) fraction per patch (`main:…:132-138`) | Sobel mean (`main:…:124-129`), thresholds |
| Dense flow | `DISOpticalFlow_create(ULTRAFAST)`, defaults | other presets; `setFinestScale`/`PatchSize` etc. (commented in `DIS.py:45-48`) |
| Compensation | none | median subtraction; affine (partial 2D, RANSAC) on a sparse grid of DIS vectors; ORB homography (production-derived) |
| Aggregation | mean of |flow| per patch | mean of signed residual; robust (trimmed mean); with MIN/MAX clamps |
| Normalisation | `percentile_frame`, `minmax_frame` | `fixed`, `running` |
| Smoothing | — | EMA per patch |
| Hysteresis | — | separate enter/exit thresholds per level |
| Classification | 3-level per metric → V1 nibble | 5-intensity preset (simulator only), custom presets |

### 3.3 Ego-motion compensation evaluation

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

### 3.4 What the metrics mean

- **Edge density** is the fraction of Canny edge pixels: a texture and clutter proxy.
- **DIS magnitude** is apparent image motion in pixels per frame. After compensation the residual is dominated by **parallax and independent motion**, which correlates with proximity *only under translation*, and only relative to scene depth.
- **Neither metric provides metric depth or obstacle distance.** The UI and docs must not label these values as "depth" or "distance". The upstream "Depth" naming refers to Depth Anything, which is not in the baseline.

## 4. Firmware and virtual hardware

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

## 5. Real-time execution model (ADR-0004)

```text
 capture thread ──▶ [latest-frame slot, size 1, overwrite] ──▶ processing thread
                                                                │ TactileCommand (valid_until)
                                                                ▼
                                             [command slot, size 1, overwrite]
                                                                │
                              output scheduler thread (fixed rate, default 20 Hz = upstream 50 ms)
                               ├─ stale check: now > valid_until → send nothing / send "safe" state (configurable)
                               ├─ encode → virtual UART (bounded byte FIFO) → firmware bridge
                               └─ or PySerial (HIL)
 telemetry: each stage pushes to a lock-free ring (deque maxlen); publisher at 10 Hz snapshots + percentiles
 preview:   processing thread publishes the latest annotated frame ref; WebSocket task JPEG-encodes at ≤ 10-15 FPS
```

- **Python threads, one process.**
  - OpenCV's `calc` / `Canny` / `resize` release the GIL, so threads give real parallelism for the heavy work and keep shared state simple.
  - `multiprocessing` is deferred until profiling shows GIL contention. It costs copies and complicates Windows spawn.
- **Latest-frame semantics everywhere:** a slow consumer never builds a backlog.
  - Every overwrite increments `dropped_frames` with its reason.
  - Video files offer two modes: `realtime` (paced by source FPS, frames dropped when processing is slow) and `every_frame` (deterministic, used by tests and experiments).
- **Monotonic time:** everything uses `perf_counter_ns`. Frame age = `now - capture_ns` at each stage. End-to-end latency = capture → packet applied in firmware virtual time (mapped back to wall time) → ERM 50 % response.
- **Stale commands:** each command carries `valid_until_ns = capture_ns + max_age` (default 150 ms). The scheduler never transmits a command older than that.
  - Upstream firmware has **no staleness timeout** and holds the last frame forever. The simulator reports "firmware would hold stale state", and it does not invent firmware behaviour.
- **Non-blocking telemetry:** the publisher thread reads snapshots, and WebSocket sends are fire-and-forget with a per-client queue of 1 (latest wins). The UI refresh rate is independent of the processing rate.
- **Shutdown:**
  1. A single `stop` `threading.Event`.
  2. Threads are joined with timeouts in reverse order: UI → scheduler → processing → capture.
  3. `cap.release()`, serial close, firmware subprocess `terminate` → `kill`.
  4. The FastAPI lifespan hook triggers it, along with SIGINT/SIGBREAK on Windows.

### 5.1 Instrumentation

| Metric | Definition |
|---|---|
| Input FPS | frames captured per second (EMA and 1 s window) |
| Processing FPS | `PatchFeatures` produced per second |
| Output FPS | packets handed to the transport per second, and packets applied by firmware per second |
| Stage time | per stage `end_ns - start_ns`: resize, grey, edge, DIS, compensation, aggregation, classification, encode |
| End-to-end latency | capture → firmware applied (and → ERM 50 %) |
| Frame age | at the processing start and at transmit |
| Percentiles | median, p95 and p99 over a rolling 10 s window (numpy over the ring) |
| CPU / memory | `psutil` process CPU % and RSS, sampled at 1 Hz |
| Queue depth | occupancy of the slots and of the UART FIFO bytes |
| Drops | frames overwritten, commands expired, packets dropped (buffer or fault), packets rejected by firmware |

Every sample is tagged with a `measurement_class`:

- `desktop`
- `desktop_constrained` (e.g. Docker `--cpus=4 --memory=1g`)
- `estimate_uncalibrated`
- `model_calibrated`
- `cm4_measured`

**A constrained desktop run is not a CM4 emulation.** The Cortex-A72 at 1.5 GHz, its memory bandwidth and NEON-versus-AVX OpenCV paths all differ. The UI shows the class next to every number.

## 6. Application stack evaluation

| Component | Verdict | Reason |
|---|---|---|
| Python, OpenCV, NumPy | **Adopt** | Every production CV script uses them. Pin `opencv-python` (or `-headless`) and numpy in `requirements.txt` (upstream has none). |
| FastAPI + uvicorn | **Adopt** | Minimal REST plus WebSocket, and Pydantic is native. |
| WebSockets | **Adopt** | Telemetry and preview push. |
| Pydantic v2 + JSON config | **Adopt** | Authoritative contracts (§system-contracts). |
| PySerial | **Adopt** (HIL only) | Already used upstream. |
| Native C++ firmware host | **Adopt** | Proven by the spike. Build with g++ (MinGW or WSL). A plain `build.py` invoking g++ is enough; CMake is optional later. |
| React + TS + Vite | **Defer** (ADR-0005) | For the Dec 1 MVP, use static ES-module JS with Canvas, served by FastAPI. There is no Node toolchain for subteams to install. Revisit in Phase 7 if UI complexity warrants it. |
| Canvas | **Adopt** | Patch grid, flow arrows, motor array. Low overhead at 10-15 Hz. |
| Pytest | **Adopt** | Main test runner, which also drives the native host. |
| Native C++ tests | **Adopt**, light | Run through pytest via the bridge. No separate framework. |
| Vitest / Playwright | **Defer** | Playwright smoke test in Phase 6-7 only. |
| Docker / WSL2 profiles | **Optional, Phase 5+** | Used for `desktop_constrained` measurements. Docker was not on PATH on the dev machine at audit time. |
| Depth Anything / torch | **Exclude from baseline** | Not part of the edge + DIS pipeline. Heavy for CM4 1 GB. Optional plugin later. |

No databases, cloud services or message brokers. Recordings are written as files: JSONL telemetry plus optional MP4/NPZ.

## 7. UI workspaces

MVP is Live simulation + Packet inspector. The rest is phased.

| Workspace | Content | Phase |
|---|---|---|
| Live simulation | source preview with 6×4 overlay, features, states, virtual LED/ERM array, latency strip | 2, 4 |
| CV lab | raw vs. residual flow, compensation status, threshold sliders, per-patch history | 2, 5 |
| Tactile lab | codec and preset selection, channel map, ERM model parameters, response plots | 4 |
| Packet inspector | live hex, decoded fields, CRC, accept/reject, fault injection controls | 3 |
| Performance | FPS, stage times, p50/p95/p99, CPU/RSS, drops, measurement class | 5 |
| Experiments | run a config over a video in `every_frame` mode, export CSV/JSONL, compare runs | 6 |
| System config | hardware profile and experiment JSON editor with validation | 6 |

## 8. Repository organisation and future integration (ADR-0001)

- **Now:** the simulator lives in this personal repository, self-contained.
  - Production-derived code is **vendored with provenance** (`vendored/` plus provenance headers) and pinned to the reference SHA in `simulator/PROVENANCE.md`. Phase 2 creates that file.
  - A `tools/check_provenance.py` compares vendored files against a reference checkout when `MEDT_REFERENCE_ROOT` is set, and reports drift. **This avoids silent manual sync.**
  - The copy is pinned, and drift is detected and reported. It is never silently edited.
- **Later (manual, by the project lead):** copy the `simulator/` tree into a dedicated branch of the MED-T repository.
  - At that point the vendored production files can be replaced by relative imports of the in-repo originals, once those originals are refactored into importable modules upstream.
  - Until then, vendored copies plus the drift check are the single-source-of-truth mechanism.
- **Path independence:** code uses package-relative paths only. There are no submodules and no external repository dependencies.
- **Branch caveat:** `Full-Pipeline-LED-Array` and `main` have unrelated histories (`repository-audit.md` §1.1). The target branch for integration must be chosen deliberately.

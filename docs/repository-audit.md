# Repository Audit: MED-T Sensory Substitution reference

Status: Phase 1, audited 2026-11-29. Evidence-based. Every claim below cites a file and line range in the reference checkout.

## 1. Audit scope and provenance

| Item | Value |
|---|---|
| Reference repository | https://github.com/McMaster-MED-T/MEDT_SensorySubstitution (public clone, no credentials needed) |
| Audited branch | `Full-Pipeline-LED-Array` @ `27a34f643021676ee48dc3649eaa1326e70ffb02` (2026-11-24) |
| Also inspected | `main` @ `50371a03a5a80c3a16b3c90bcea4d83441cb30b3` (2026-11-24); `system-control-led-tests` @ `d6607b640b0c60aa3b38c94ce792b0e7ce497d48` (2026-03-17) |
| Checkout location | A scratch directory outside this repository, read-only. Nothing was modified, branched, committed or pushed there. |
| Licence | Apache-2.0 (`LICENSE` on `main`; `MedT-ESP32 test/LICENSE` on the audited branch). |
| Simulator repository | `main` @ `58b1ba7` ("Initial commit"), clean, remote `origin` = personal GitHub repository. No prior implementation. |

Throughout this document, a path without a branch prefix is on `Full-Pipeline-LED-Array`, relative to `MedT-ESP32 test/`. `main:` marks a file that exists only on `main`.

### 1.1 Branch topology (important)

`Full-Pipeline-LED-Array` and `main` share **no common ancestor**. `git merge-base` returns nothing, and their root commits differ: `ec2817b` versus `fbb492b`. The integration branch is an independent history created on 2026-10-05, not a branch of `main`.

Consequences:

- The edge-density pipeline (`main:EdgeDensity/all_in_one_depth_edge_pipeline.py`, commit `50371a0`, 2026-11-24) is **not present** on the integration branch.
- The integration branch's DIS work is **not present** on `main`.
- A future "dedicated simulator branch based on the current integration branch" can't simply be merged with `main`. The project lead needs to decide which history the simulator integrates into (see risk R-02).

## 2. Headline findings

1. **No combined edge-density + DIS pipeline exists on any branch.** The brief says the branch "reportedly contains the combined edge-density and DIS pipeline". That is not supported by the source.
   - The integration branch has DIS scripts but no edge-density code (`git grep -i "canny|sobel|edge"` matches only a matplotlib `edgecolor` argument).
   - `main` has an edge-density pipeline, but it combines edge density with **Depth Anything V2** (a neural monocular relative-depth model), not with DIS.
2. **The binary protocol with a working decoder handles 16 patches (4×4 LEDs) only.**
   - The v1 COBS + CRC-8 decoder is compiled for `num_LED = 16`, at `scripts/Individual_Testing/ESP32_CodeForHeatmap.cpp:8-13, 88`.
   - 24-patch packets from the same encoder family are rejected. This was verified natively; see `binary-protocol.md` §7.
3. **There are two incompatible "9-state" binary formats:**
   - v1: COBS + CRC-8, sparse nibble `brightness<<2 | depth`.
   - `main` skeleton: `AA 55` marker, additive checksum, dense `edge*3 + depth`. Its own comments label it a placeholder.
4. **The production firmware for the 9-state LED path targets the classic ESP32, not ESP32-S3.**
   - The row pins `{23, 19, 18, 5}` include GPIO23, which does not exist on ESP32-S3.
   - GPIO19 is a USB D− pin on ESP32-S3.
5. **`src/main.cpp`, the PlatformIO entry point, is legacy.** It is a JSON whole-frame playback receiver for a 4-state Task D demo, not the binary heatmap decoder.
6. **No `platformio.ini`, `requirements.txt` or automated tests are committed on any branch.** Board, framework and library versions can't be determined from source.
7. **Patch grids disagree across scripts.**
   - The DIS scripts and the `main` edge pipeline use 6 rows × 4 columns.
   - `brightnessThreshold.py` and `DepthMetricTesting/Heatmap_Create_Send.py` use 4 rows × 6 columns.
   - The LED firmware displays a transposed 4×4.

## 3. File inventory and classification

Status legend:

- **Active-exp**: active experimental algorithm, the latest work, but never wired to an output.
- **Active-io**: the most complete demonstrated output path.
- **Legacy**: superseded.
- **Fixture**: data or media.

### 3.1 Computer vision

#### `scripts/DepthMetricTesting/DIS.py` (514 lines, commits `bec29d0`, `7377a20`)

- **Status:** Active-exp. Baseline DIS.
- **Purpose:** Dense DIS optical flow, with per-patch mean flow magnitude on a 6×4 grid.
- **Key symbols (lines):**
  - Settings 17-36: `GRID_ROWS=6`, `GRID_COLUMNS=4`, `DIS_PRESET=ULTRAFAST`, `PROCESS_WIDTH=720`, `PROCESS_HEIGHT=960`.
  - `calculate_grid_dimensions` 55-62 (floor division).
  - `calculate_dense_flow_grid` 69-109.
  - `draw_*` 116-292.
  - Main loop 363-503.
- **Inputs:** Video file `IMG_4228.mov` (hard-coded, line 17), read from the current working directory.
- **Outputs:** OpenCV windows only.
- **Dependencies:** cv2, numpy, optional psutil.
- **Reuse:** Wrap the algorithm functions; do not import the module. Top-level code (lines 43, 299-512) runs the capture loop on import.
- **Issues:**
  - Non-uniform resize: 1080×1920 (9:16) → 720×960 (3:4) distorts the aspect ratio by 33 %.
  - Integer cell sizes drop remainder pixels.
  - Line 201 `if relative_magnitude>100:100` is a no-op statement.
  - The "relative mag" normalisation (÷20 px) is display-only.
  - `MIN/MAX_FLOW_MAGNITUDE` filter only the drawn arrows, not the patch means.
  - "Processing FPS" includes drawing and `imshow`.

#### `scripts/DepthMetricTesting/DIS_SubtractRotation.py` (624 lines, commit `a81243c`)

- **Status:** Active-exp. Ego-motion compensation.
- **Purpose:** Same as `DIS.py`, but subtracts a global flow field predicted by an ORB + BFMatcher + RANSAC **homography**.
- **Key symbols:** `estimate_global_camera_flow` 73-168; residual subtraction 508-531.
- **Settings:** `PROCESS_WIDTH=580`, `PROCESS_HEIGHT=720`, `ORB_FEATURES=1000`, RANSAC threshold 3.0, `MINIMUM_GOOD_MATCHES=8`.
- **Dependencies:** cv2, numpy.
- **Reuse:** Wrap `estimate_global_camera_flow`. It uses module globals `orb` and `matcher`, which must be injected.
- **Issues:**
  - The header comment (line 1) says "average flow of the entire frame", but the code computes a homography, not a mean.
  - It builds a full-frame `meshgrid` and runs `perspectiveTransform` every frame, which is expensive.
  - On failure it falls back to raw DIS without telling downstream classification.

#### `scripts/DepthMetricTesting/Odemetry.py` (637 lines, commit `0e712f0`)

- **Status:** Active-exp. Alternative approach.
- **Purpose:** Sparse ORB detection, forward-backward Lucas-Kanade tracking, essential matrix and `recoverPose`, with per-patch sparse mean motion at 320×240.
- **Key symbols:** `detect_features` 64; `track_features` 83; `estimate_camera_pose` 156-203; `calculate_grid_averages` 206-256.
- **Dependencies:** cv2, numpy, psutil (hard requirement).
- **Reuse:** Not baseline. Candidate for a later compensation experiment.
- **Issues:**
  - The intrinsics are a guess: `FX = FY = 0.9 * width` (lines 37-47). No calibration exists for the DFR1154 lens.
  - The recovered translation is scale-free.

#### `main:EdgeDensity/all_in_one_depth_edge_pipeline.py` (511 lines, commit `50371a0`)

- **Status:** Active-exp. The only edge-density implementation.
- **Purpose:** Depth Anything V2 Small plus Canny edge density (or Sobel), each split into 3 levels by per-frame percentiles, combined into 9 states.
- **Key symbols:**
  - `ROWS=6`, `COLS=4` at 38-39.
  - `patch_means` 109-121 (`np.linspace` bounds, covers the full frame).
  - `edge_density_patch_values` 132-138: Canny 60/150, fraction of edge pixels.
  - `sobel_patch_values` 124-129.
  - `percentile_thresholds` 141-151 (33rd/67th percentile).
  - `classify_three_level` 154-167.
  - `combine_states` 170-187.
  - `pack_4bit_states` 190-204.
  - `checksum_byte` 207-212.
  - `build_packet` 215-223.
  - `run` 342-452.
- **Inputs:** Camera index or video path (CLI).
- **Outputs:** stdout, optional CSV, optional window. **Never transmits.** The module does not import pyserial.
- **Dependencies:** torch, transformers, PIL, cv2, numpy.
- **Reuse:** Wrap `patch_means`, `edge_density_patch_values`, `percentile_thresholds` and `classify_three_level` directly. They are pure functions. Depth Anything is excluded from the CM4 baseline (see hardware profiles).
- **Issues:**
  - Line 368 `cv2.flip(frame, 1)` runs **before** the `ok` check, so the script crashes when a video ends.
  - The frame is **mirrored horizontally**, which changes left/right patch semantics.
  - Percentile thresholds always yield roughly ⅓ per level, even in a uniform scene.

#### `scripts/Individual_Testing/brightnessThreshold.py` (365 lines, commit `a2683ea`)

- **Status:** Active-io (encoder only).
- **Purpose:** Webcam per-patch mean grey level with adaptive min/max thresholds (0.35/0.70 of range) in 3 levels. Packed as `level<<2` into v1 packets.
- **Key symbols:**
  - Config 12-29: `ROWS=4`, `COLS=6`, `VALID_STATES=(0,4,8)`, `SEND_INTERVAL=0.05`.
  - `pack_states` 36-46; `crc8` 49-61; `build_packet` 64-93; loop 131-359.
- **Outputs:** v1 packets. `USE_ESP32=False` by default (line 99), in which case it prints hex.
- **Dependencies:** cv2, numpy, pyserial.
- **Reuse:** Its encoder is one of the two golden encoder sources.
- **Issues:**
  - The grid is **4 rows × 6 columns**, conflicting with 6×4.
  - Its 24-patch packets can't be decoded by any committed firmware.

#### `scripts/DepthMetricTesting/Heatmap_Create_Send.py` (228 lines, commit `4e4d952`)

- **Status:** Legacy.
- **Purpose:** Depth Anything 4 rows × 6 columns in NEAR/MEDIUM/FAR (100/50/0), sent as ASCII CSV.
- **Issues:** Serial is commented out (lines 14, 216).

#### `scripts/Individual_Testing/Heatmap_Create&Send.py` (219 lines, commits `390456d`, `68222d7`)

- **Status:** Active-io (encoder).
- **Purpose:** Depth Anything 4×4 depth level plus grey-level brightness level, 9 states, sent as **v1 binary packets** at 115200.
- **Key symbols:** `PROTOCOL_VERSION`, `PACKET_HEADER`, `VALID_STATES` 10-12; `pack_states` 15-23; `crc8` 26-35; `build_packet` 38-56; send at 0.05 s intervals 204-208.
- **Dependencies:** torch, transformers, PIL, cv2, pyserial.
- **Reuse:** The **authoritative v1 encoder** (paired with the decoder below).

#### Other scripts

| File | Status | Notes |
|---|---|---|
| `scripts/taskD_Pipeline.py` (457 lines) | Legacy | Whole-frame brightness plus **simulated random IR** → KMeans 4 clusters → JSON playback. `smooth_states` 248-271 is a debounce filter; `add_pwm_envelope` 275-313 is the Python twin of `src/main.cpp` takeover logic. |
| `scripts/taskB.py`, `scripts/video_light_clustering.py` | Legacy | Feature extraction and KMeans for Task D. |
| `main:processing/*`, `main:script/pi_send_frame.py` | Legacy | `pi_send_frame.py` sends `[mode][25 bytes][XOR]` over I²C to address 0x28 (5×5 grid). Obsolete transport. |

### 3.2 Firmware (ESP32, Arduino framework)

#### `scripts/Individual_Testing/ESP32_CodeForHeatmap.cpp` (181 lines, commits `bd7fc7c`, `28e4387`)

- **Status:** Active-io. The **authoritative v1 decoder** and LED output.
- **Purpose:** COBS + CRC-8 v1 receiver. Drives a 4×4 LED matrix with a depth level → intensity of 25/60/100 % and a brightness level → blink at 1/2/4 Hz.
- **Key symbols:**
  - Pins 8-11.
  - Protocol constants 17-30.
  - `crc8` 51-64.
  - `applyPacket` 66-104 (COBS decode, validation, state apply).
  - `receiveDepthData` 106-121 (0x00-delimited framing, overflow discard).
  - `setColumnBrightness` 123-144.
  - `loop` multiplex 146-181.
- **Hardware:**
  - Row high-side on GPIO 23/19/18/5.
  - Column sinks on PCA9685 at I²C address 0x40, channels 8-11, 1 kHz PWM, active-low.
  - 1 ms per row means about a 250 Hz frame rate and 25 % maximum duty per LED.
- **Reuse:** **Compiles and runs natively unmodified** against mock headers (spike, §5). Hardware access goes only through `digitalWrite`, `pwm.setPin`, `millis`, `delayMicroseconds` and `Serial`.
- **Notes:**
  - `ledIndex = row + 4*col` (line 161) transposes the encoder's row-major order on purpose.
  - The frame ID is decoded but never used.

#### `scripts/DepthMetricTesting/ESP32_CodeForHeatmap.cpp` (137 lines)

- **Status:** Legacy.
- **Purpose:** ASCII CSV receiver, 16 values in 0-100 %.
- **Issue:** It doesn't match its 24-value sender (`Heatmap_Create_Send.py`): `count == num_LED` with 16 rejects every 24-value line (line 64).

#### Other firmware

| File | Status | Notes |
|---|---|---|
| `src/main.cpp` (248 lines) | Legacy | PlatformIO `src/` entry. JSON `{fps, num_frames, states[]}` receiver (`StaticJsonDocument<32768>`, line 139). Whole-array row selection for 4 states, takeover duty ramp 81-106, software PWM over 100 × 1 ms. |
| `test/single_row_activation.txt`, `test/single_row_scanning.txt` | Legacy | Bring-up sketches stored as `.txt`. Not PlatformIO tests. |
| `main:src/led_array_demo*.c` | Legacy | Raw-register PCA9685 demos. |

### 3.3 Host-side test helpers

| File | Status | Notes |
|---|---|---|
| `src/send_test.py` (26 lines) | Legacy | Sends a 36-state JSON payload to COM7 at 115200. Only exercises `src/main.cpp`. |
| `scripts/simulate_esp32.py` (44 lines) | Legacy | Prints and plots the Task D JSON states. It does **not** simulate firmware behaviour; it replays a list with `time.sleep`. |

### 3.4 Data and media

| File | Notes |
|---|---|
| `scripts/DepthMetricTesting/IMG_4228.MOV` | 14.7 MB, 1080×1920 portrait, 30.0 FPS, 242 frames. Head-motion walking clip. Used by the DIS scripts. |
| `videos/IMG_9333.MOV` | 28 MB, Task D clip. |
| `data/*.csv`, `data/video_1_esp32_payload.json`, `models/kmeans_model.json` | Task D artefacts (legacy). |

## 4. Capability matrix (what the brief asks for and what exists)

| Capability | Exists? | Evidence |
|---|---|---|
| Camera capture | Partial | `cv2.VideoCapture` with index or file in every script. No DFR1154 / ESP32-S3 camera streaming code. |
| Preprocessing | Minimal | Resize and grey conversion (`DIS.py:390-398`). Horizontal flip (`main:…pipeline.py:368`). No undistortion, denoise or exposure control. |
| DIS optical flow | Yes | `DIS.py`, `DIS_SubtractRotation.py` |
| Edge density | Yes (`main` only) | `main:…pipeline.py:132-138` |
| Edge + DIS combined | **No** | Not found on any branch |
| Motion compensation | Experimental | Homography (`DIS_SubtractRotation.py`), essential matrix (`Odemetry.py`). No median subtraction. |
| 24-patch aggregation | Yes, inconsistent | 6×4 in DIS and edge, 4×6 in brightness |
| Normalisation | Ad hoc | Per-frame percentile (edge), per-frame min/max (brightness), ÷20 px display only (DIS) |
| Temporal smoothing / hysteresis | Legacy only | `taskD_Pipeline.py:248`, `src/main.cpp:81` (whole-frame, 4-state) |
| Classification into 9 states | Two incompatible encodings | `Heatmap_Create&Send.py:159` versus `main:…pipeline.py:187` |
| Binary encoder | Yes (v1) | `Heatmap_Create&Send.py:38-56`, `brightnessThreshold.py:64-93` |
| Binary decoder | Yes (v1, 16 patches only) | `ESP32_CodeForHeatmap.cpp:66-121` |
| CRC and framing | CRC-8/SMBUS + COBS + 0x00 delimiter | §6 of `binary-protocol.md` |
| UART settings | 115200, Arduino default 8N1 | `ESP32_CodeForHeatmap.cpp:33`, encoder `serial.Serial(..., 115200)` |
| ESP32 platform config | **Missing** | No `platformio.ini` |
| GPIO and PWM output | LED matrix only | §3.2 |
| ERM firmware | **No** | Confirmed absent |
| Automated tests | **No** | `test/` holds only a template README and `.txt` sketches |

## 5. Verification performed (read-only on the reference)

See `spikes/phase1-protocol-verification/README.md` for exact commands.

1. **Golden encoder extraction.** `gen_fixtures.py` loads `pack_states`, `crc8`, `build_packet` and their constants from both production encoders via `ast`, without running their camera, serial or torch side effects. It generated 9 cases.
2. **Native decoder execution.** The unmodified `ESP32_CodeForHeatmap.cpp` was compiled with MinGW g++ 6.3 (`-std=c++14 -Wall`) against about 60 lines of mock `Arduino.h`, `Wire.h` and `Adafruit_PWMServoDriver.h`. Results:
   - **9 of 9** expectations passed: 5 accept, 4 reject. The 24-patch packets were rejected as predicted.
   - `loop()` also executed natively and produced the PCA9685 column values 3072, 1639, 0, 3072 for matrix row 3 after the ramp packet. That matches patches 3, 7, 11, 15, confirming the transposition.
3. **Desktop CV timing probe** on `IMG_4228.MOV`, 60 frames:
   - Hardware: AMD Ryzen AI 9 HX 370, 24 logical threads, Python 3.14.2, OpenCV 5.0.0.
   - DIS ULTRAFAST median **3.72 ms** at 720×960, **2.60 ms** at 580×720, **0.69 ms** at 240×320.
   - Canny median 1.85 ms, 1.09 ms and 0.39 ms at the same sizes.
   - **These are desktop measurements only, not CM4 estimates.**

## 6. What could not be inspected

- `platformio.ini`, board definition and library versions: not committed, so unknown.
- Any DFR1154 camera firmware or stream format: not present.
- Any ERM motor driver code or schematic: not present.
- Any Raspberry Pi CM4 deployment scripts: not present. The only Pi code is the obsolete I²C sender.
- Raw Depth Anything model behaviour and runtime were not executed. torch and transformers are not installed here, and the model is out of baseline scope.

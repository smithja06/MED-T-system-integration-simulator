# Simulation Limitations

This document is meant for every subteam using the simulator. It states what the simulator does **not** prove.

## 1. Fidelity levels

| Component | Fidelity | Notes |
|---|---|---|
| CV feature functions (edge density, DIS aggregation, homography compensation, brightness thresholds) | **Production-derived**, numerically checked against upstream | Only the functions are reused. Upstream scripts are not importable, so the surrounding loop, resize and pacing are simulator code. |
| Median and affine compensation, normalisation variants, EMA, hysteresis, 5-level preset | **Simulator-specific** | They have no upstream equivalent, so a good simulator result for them is a design proposal, not validation of existing behaviour. |
| V1 encoder | **Production-derived**, byte-identical to golden fixtures | — |
| V1 16-patch decoder and LED multiplexing | **Real firmware source**, compiled natively with a mock HAL | Timing comes from a virtual clock. It doesn't model the real ESP32's CPU speed, I²C bus time (unless configured), interrupts, Serial RX FIFO size or Wi-Fi/RTOS jitter. |
| 24-patch V1 decoding | **Compatibility adapter** (Python) unless a derived firmware variant is approved | It is not firmware. The UI labels it "compat adapter". |
| ERM firmware | **Does not exist** | — |
| ERM physical response | **Provisional first-order model** | Its constants are placeholders until bench measurements exist. |
| Virtual UART | Idealised byte-timing model with injected faults | No electrical effects, and no USB-CDC packetisation. |
| CM4 performance | **Not emulated** | Desktop numbers are tagged by measurement class. Only `cm4_measured` numbers are CM4 evidence. |
| Camera (DFR1154) | **Not modelled** | Webcam or video stand-in. FOV, rolling shutter, exposure, compression and lens distortion differ. |

## 2. Algorithmic caveats

- **Edge density and DIS do not measure depth or distance.**
  - Edge density measures texture.
  - DIS measures apparent motion. Its residual after compensation reflects parallax and independent motion, and is zero for a static camera looking at a static scene at any distance.
- **Per-frame relative normalisation** (`percentile_frame`, `minmax_frame`) always produces HIGH patches, even in a featureless or distant scene. Fixed or running normalisation is needed to represent "nothing nearby". This is a design question for the CV subteam.
- **Ego-motion compensation failure modes:**
  - low texture (too few features or vectors);
  - parallax (no single global model fits);
  - a foreground-dominant object (it becomes the "global" motion);
  - roll (median compensation can't remove it);
  - wide-angle distortion (homography and affine models break down near the edges);
  - motion blur.
- **Resize policy changes results.** Upstream `DIS.py` stretches 9:16 video to 3:4. The simulator defaults to aspect-preserving resize, and offers `stretch` for golden comparison.
- **Mirroring.** The upstream edge pipeline mirrors the frame. The simulator does not, so left/right patches differ from that script unless mirroring is configured.

## 3. Measurement caveats

- Python timing includes interpreter overhead that a CM4 deployment would also have. It does not include contention from the camera stack.
- `psutil` CPU % on Windows is process-wide and sampled at 1 Hz. It is coarse.
- A video in `realtime` mode is paced by its own FPS, so drops depend on host speed. Use `every_frame` mode for comparable experiment results.

- **PCA9685 output stage not simulated.** The proposed hardware architecture (`hardware-profiles.md` §4.3) is recorded only. The ERM model uses continuous duty with no 12-bit quantization, PWM carrier, I2C latency, controller failure or power model. Motor timing is the receiver-applied virtual time.

## 4. What a passing simulator run means

A passing run means the configured pipeline, codec and firmware logic are **mutually consistent**, and behave as specified under the configured virtual conditions.

It does not establish:

- real-time viability on the CM4;
- perceptual usefulness;
- motor or electrical safety;
- camera suitability.

## 5. Phase 2 specifics (implemented engine)

- **Implemented and tested:** the CV engine. **Not implemented:** protocol, UART, firmware, classification and ERM. The UI marks those workspaces as deferred.
- **4×4 vs 6×4:** both grids compute features over the full image. The 4×4 mode is for comparison with legacy 16-LED experiments; it is not the same as feeding the V1 board, which also needs Phase 3/4 channel mapping and transposition.
- **DIS bleeding:** DIS ULTRAFAST spreads flow into adjacent textureless regions (`test_translating_object_localised`), so per-patch motion near a moving object is not zero even in a static background.
- **Canny saturation:** at the reference thresholds (60/150), heavily textured scenes saturate near 0.38-0.39 density after non-maximum suppression. Lowering the thresholds does not raise density much; raising them reduces it.
- **Displacement depends on resolution:** `motion_raw_px` is in *processed* pixels. At width 320, motion is about 1/3.4 of the value at full 1080-px width. Compare runs only at equal `process_width`.
- **Webcam timing:** a webcam's `source_time_s` is the host monotonic time at `read()` return, not sensor exposure time. Driver buffering adds latency that the simulator cannot see.
- **Realtime video pacing:** the capture thread paces by wall clock. Under heavy load, a video is decoded in real time but processed frames are skipped (counted as `superseded_by_newer_frame`). Use `every_frame` for reproducible results.
- **Process CPU %:** this is psutil's sum over cores (it can exceed 100 %), sampled at 1 Hz, and includes the publisher and web server threads.
- **Total processing time** (`stage_ms.total`) covers preprocessing through per-patch record construction. It excludes `FeatureFrame` validation, engine bookkeeping, and publishing (JPEG and JSON encoding run on the publisher thread).
- **CM4 profile:** selecting `cm4_1gb` changes labels only. There is no CM4 timing model.
- **Windows asyncio:** `ConnectionResetError [WinError 10054]` log lines can appear when a browser tab closes. They are harmless.

## 6. Phase 2.1 specifics

- **Throughput vs totals:** dashboard rates use one common window (2 s, flagged `partial` early in a session and `frozen` after stop). Session totals are cumulative. Latency percentiles use a 10 s look-back. The three must not be mixed. Pipeline time is not camera-to-motor latency.
- **Paused sessions:** the throughput window keeps sliding while paused, so rates fall towards 0. This is expected.
- **Timing basis:**
  - Video uses container presentation timestamps when OpenCV reports them, finite and increasing (`video_pts`). Otherwise it uses nominal index/fps time, labelled `video_nominal_index`.
  - Webcam time is the host monotonic time when `read()` returns. The source frame gap is unavailable (`null`).
- **Mirroring:** display only. Canonical features match the `main` pipeline's mirrored output only approximately (Canny asymmetry, ≤0.0057 density on IMG_4228).
- **Geometry:** processed images below 32 px per side, or with patches below 8 px, are rejected. Very thin images could crash DIS natively.
- **Stuck camera driver:** if `read()` never returns, Stop reports an error after the join timeout, and the camera stays held until the driver returns.
- **Compensation:** a high-inlier homography may follow a dominant foreground object; the static background then shows large residual flow (reproduced in tests).
- **Security:** protections assume a standard browser (Origin, `Sec-Fetch-Site`). Only Chromium was tested. Other same-user processes are out of scope.

## 7. Phase 3 specifics (communications)

- **Native firmware fidelity.** The unchanged sketch runs on the host CPU against a mock HAL.
  - Not modelled: I2C/PCA9685 transaction time (`setPin` costs zero virtual time), ESP32-S3 clock behaviour, interrupts, and UART hardware FIFOs on the ESP32.
  - `loop()` timing (4000 us virtual) comes entirely from the sketch's own `delayMicroseconds` calls.
- **LED drive** is a duty fraction computed from the firmware's GPIO/PWM writes. It is not light output or current.
- **Rejection reasons** for the native firmware are host-inferred. The sketch rejects silently.
- **UART** is a modelled wire. Its faults are drop, single-bit corruption, truncation and FIFO overflow (drop-newest). There is no jitter, duplication or burst model.
- **24 patches** run only through the experimental Python receiver. It is not production firmware and has no output model.
- **No vision -> comms path.** States come from manual input or deterministic patterns. Classification is Phase 4.
- **Host timing.** Rates and IPC timings are host-measured on this development PC and do not predict ESP32-S3 or CM4 behaviour.
- **Browser traces.** A packet trace in the browser does not prove that any physical device received the packet.

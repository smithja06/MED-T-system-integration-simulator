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

## 4. What a passing simulator run means

A passing run means the configured pipeline, codec and firmware logic are **mutually consistent**, and behave as specified under the configured virtual conditions.

It does not establish:

- real-time viability on the CM4;
- perceptual usefulness;
- motor or electrical safety;
- camera suitability.

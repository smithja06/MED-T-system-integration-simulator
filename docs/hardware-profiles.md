# Hardware Profiles

Every value is tagged with a source:

- `[src]` means it was found in reference source code (with citation).
- `[brief]` means it was stated in the project brief and is unverified.
- `[doc]` means it is vendor documentation, which still needs to be checked against the physical hardware.
- `[prov]` means it is a provisional simulator default.
- `[unk]` means it is unknown.

**Phase 1.1 confirmed hardware** (project lead, 2026-11-29):

- Raspberry Pi CM4 with 1 GB RAM;
- ESP32-S3-WROOM-1;
- DFRobot DFR1154 ESP32-S3 AI CAM;
- intended 5 V ERM modules, advertised 9 000 RPM;
- Windows development. WSL2 and Docker are available in principle, but Docker is not on PATH and is **not required** for native Windows operation.

**Phase 2 implementation:** the `hardware_profile` config field takes `desktop_host` (default) or `cm4_1gb`. It is a **label only**: no profile produces estimated FPS or latency. JSON profile files under `configs/hardware/` are deferred to Phase 4/5, when profiles gain fields that affect behaviour (channel maps, motor model).

## 1. Processing host

| Field | Raspberry Pi CM4 1 GB (target) | Desktop dev machine (measured 2026-11-29) |
|---|---|---|
| CPU | 4× Cortex-A72 @ 1.5 GHz `[brief]`/`[doc]` | AMD Ryzen AI 9 HX 370, 24 logical threads |
| RAM | 1 GB `[brief]` | — |
| OS / Python / OpenCV | `[unk]`: no CM4 deployment files exist in the repository | Windows 11, Python 3.14.2, OpenCV 5.0.0, NumPy 2.4.4 |
| DIS ULTRAFAST timing (engine, Phase 2) | `[unk]`, **must be measured** | 0.69 ms @240×320, 2.60 ms @580×720, 3.72 ms @720×960 (median, 60 frames) |
| Canny timing | `[unk]` | 0.39 / 1.09 / 1.85 ms at the same sizes |
| Depth Anything V2 Small | `[unk]`. Expected to be far below 30 FPS and memory-tight at 1 GB. This is an **unmeasured expectation**, and Depth Anything is excluded from the baseline. | not run |

Previous target: Raspberry Pi Zero 2 W `[brief]`. Deprecated and not profiled.

## 2. Camera: DFRobot ESP32-S3 AI CAM (DFR1154)

| Field | Value |
|---|---|
| Documentation | https://wiki.dfrobot.com/SKU_DFR1154_ESP32_S3_AI_CAM `[brief]` |
| Sensor, lens FOV, resolutions, frame rates | `[unk]`. The wiki was not fetched during this audit, and these values must be confirmed against the wiki and the physical module. |
| Transport to CM4 (USB UVC? Wi-Fi MJPEG? UART?) | `[unk]`. **This blocks the HIL camera adapter.** |
| Intrinsics / distortion | `[unk]`. `Odemetry.py:37-47` uses a guessed `fx = 0.9·width`. |
| Simulator substitute | webcam or video file (`IMG_4228.MOV`: 1080×1920, 30 FPS, portrait `[src]` measured) |

## 3. Tactile controller

| Field | Value |
|---|---|
| Intended MCU | ESP32-S3-WROOM-1 `[brief]` |
| MCU the firmware was written for | **Classic ESP32**, inferred: the row pins GPIO 23/19/18/5 (`ESP32_CodeForHeatmap.cpp:10`) are the standard ESP32 DevKit pins. GPIO23 does not exist on ESP32-S3, and GPIO19 is USB D− there. `[src]` + `[doc]` |
| Build config | `[unk]`: no `platformio.ini` committed |
| Framework | Arduino (`#include <Arduino.h>`) `[src]` |
| Libraries | Adafruit PWM Servo Driver; ArduinoJson for legacy `src/main.cpp` `[src]`. Versions `[unk]`. |
| UART | 115200, default 8N1, no flow control `[src]`. Whether `Serial` is UART0 or USB-CDC on S3 is `[unk]`. |

## 4. Output profiles

### 4.1 `led_4x4_v1` (exists, demonstrated)

| Field | Value `[src]` `ESP32_CodeForHeatmap.cpp` (Individual_Testing) |
|---|---|
| Topology | 4 row high-side GPIO (23, 19, 18, 5) × 4 column sinks on PCA9685 at 0x40, channels 8-11 |
| PCA9685 | 1 kHz PWM, active-low (`setPin(ch, 4096)` = off, `0` = full on) |
| Multiplex | 1 ms per row (`delayMicroseconds(1000)`), about 250 Hz frame, maximum 25 % duty per LED |
| Patch → LED | `ledIndex = row + 4*col` (transpose) |
| Intensity levels | 25 / 60 / 100 % |
| Patterns | blink at 1 / 2 / 4 Hz |
| Patches accepted | exactly 16 |

### 4.2 `erm_24_provisional` (does not exist)

| Field | Value |
|---|---|
| Motor | advertised 5 V mini DC ERM module, 9 000 RPM, MOS driver `[brief]`. Part number `[unk]`. |
| Channel count | 24, matching the 6×4 camera grid `[brief]`. **The physical array geometry is `[unk]`.** |
| Driver topology | `[unk]`. One MOSFET per motor with direct GPIO or LEDC PWM? 2× PCA9685 (16 channels each)? Multiplexed? **Update 2026-12-04:** the hardware team proposes per-motor MOSFET modules on 2× PCA9685; see §4.3 (proposed, not final). |
| PWM frequency | `[unk]`, default 1 kHz `[prov]` (from the LED profile) |
| Start-up duty `d_start` | 0.25 `[prov]` |
| Spin-up τ / spin-down τ | 40 ms / 80 ms `[prov]` |
| Supply / current limit | `[unk]` (24 × ERM start current can exceed a USB supply) |
| Patch → motor map | identity `p → p` `[prov]` until the array layout is confirmed |

### 4.3 `erm_24_pca9685_proposed` (proposed hardware architecture, recorded 2026-12-04)

> **Status: proposed by the hardware team. Not a finalized electrical design and not simulated.** No simulator behaviour depends on this section. The accepted pipeline, canonical patch ordering, V1 protocol, integrated runtime and ERM model are unchanged.

**Proposed chain** `[brief]`:

```text
camera -> CM4 1 GB (vision + classification) -> V1 over UART -> ESP32-S3 (receives classified states)
       -> I2C bus -> PCA9685 @ 0x40 (16 ch) + PCA9685 @ 0x41 (16 ch)
       -> 24 individual MOSFET ERM motor modules (canonical 6x4 array)
motor power: separate regulated supply, common ground with the logic
```

| Field | Value |
|---|---|
| Prototype | One PCA9685 driving a 2×2 motor array `[brief]` |
| Intended final output | Canonical 6×4 array, 24 independently controlled motors `[brief]` |
| Processing host | Raspberry Pi CM4 1 GB, vision and classification `[brief]` |
| Tactile controller | ESP32-S3, receives classified states `[brief]`. No firmware for this architecture exists yet. The native legacy sketch (§4.1) remains the only production firmware in the simulator. |
| PWM controllers | 2× PCA9685 (16 channels each) on one shared I2C bus, proposed addresses **0x40** and **0x41** `[brief]`. 32 channels: 24 used, **8 unused** `[brief]`. |
| Driver topology | One MOSFET module per motor, driven directly by one PCA9685 channel `[brief]`. No row/column multiplexing, unlike the LED profile (§4.1). |
| Channel allocation | Patch → controller/channel assignment `[unk]`. Which 8 channels stay unused (all on one controller or split across both) `[unk]`. A mapping must preserve the canonical row-major `patch_id` (ADR-0008); physical routing is a separate table. |
| Physical pin assignments | ESP32-S3 SDA/SCL, PCA9685 OE wiring `[unk]` |
| Motor specification | Exact part, rated voltage/current, start current `[unk]`. Previously: advertised 5 V, 9 000 RPM `[brief]`. |
| MOSFET input compatibility | Whether the module's gate input accepts the PCA9685 output level and drive, and the output polarity (the LED profile drives active-low) `[unk]` |
| Flyback protection | `[unk]` |
| PWM carrier frequency | `[unk]` |
| Power supply | Regulated motor supply, rating `[unk]`. 24 simultaneous start currents are not yet characterised. |

**PCA9685 properties relevant to simulation** (`[doc]`, NXP PCA9685 datasheet; check against the actual modules):

- 16 channels; **12-bit** on/off counters (4096 steps). Duty resolution is 1/4096 ≈ 0.024 %.
- **One prescaler per device:** all 16 channels share one carrier frequency, roughly 24 Hz–1526 Hz with the internal 25 MHz oscillator.
- Address set by pins A0–A5 (0x40–0x7F range, minus reserved addresses).
- Channel registers are written over I2C (4 bytes per channel). Auto-increment allows multi-channel bursts, and an ALL_LED register exists.
- Active-low **OE** pin disables all outputs of a device. Output-change timing (on ACK or on STOP) is configurable.
- Totem-pole or open-drain output, configurable; output polarity can be inverted.

**Implications for future hardware-aware simulation (not implemented; not scheduled before Phase 5B):**

| Topic | What it would add | Relation to today's model |
|---|---|---|
| Channel mapping | `patch_id → (controller address, channel)` table with unused channels, validated as a bijection onto the 24 used channels | Today: identity patch → motor (§4.2). Canonical ordering stays the reference. |
| 12-bit quantization | Commanded duty → `round(duty·4096)` counts and back | Today the ERM model uses continuous duty. The quantization error (≤ 1/8192) is far below any perceptual mapping step, but should be explicit. |
| Carrier frequency | Configurable per controller (shared by its 16 channels) | Distinct from **vibration pattern timing** (pulse on/off, expiry in ms). The ERM model treats PWM duty as an averaged drive. The carrier is not a pattern and must not be modeled as one. |
| I2C updates and latency | Register writes per command (24 channels across two devices), bus speed (100/400 kHz), burst vs per-channel writes, update latency added to motor application time | Today: motor application at receiver-applied virtual time, no bus cost. The Phase 3 HAL already has an optional I2C transaction cost for the LED sketch (`architecture.md` §4). |
| Controller failure, OE | One controller NACKs or resets → its channels hold, stop or go undefined; OE asserted → all outputs off | Must be shown explicitly, never as a silent off (the "missing command is never an implied off" rule). |
| Power demand | Estimated supply current from duty × measured motor current | **Only after actual motor current measurements exist.** No invented currents. |

**Open questions** (status of Q-06, Phase 1): driver topology is now *proposed* (per-motor MOSFET, 2× PCA9685). Still open:
- array geometry;
- channel allocation;
- pins;
- motor specification;
- MOSFET input compatibility;
- flyback;
- PWM frequency;
- supply.

### 4.4 Phase 6A: configurable targets and the modeled PCA9685 stage

Phase 6A makes the processing host selectable and models the §4.3 controller layer in software:

- **Compute modules.** Pi Zero / Zero W, Zero 2 W, CM4 (1/2/4/8 GB), CM5 (2/4/8/16 GB) and a custom board, with nominal
  specifications kept apart from requested budgets.
- **Output profiles.** `legacy_led`, `direct_erm` (default) and `dual_pca9685`. The last is a virtual NXP PCA9685
  pair at 0x40/0x41 on a modeled I²C bus, driving the existing ERM model with the quantized effective duty.

See [hardware-configuration.md](hardware-configuration.md). §4.3 remains a **proposal**. The model does not
validate the electrical design, and nothing has been tested on the physical board.

## 5. Constraints for CM4 realism (simulator settings, not emulation)

| Profile | Purpose |
|---|---|
| `desktop` | Native speed, labelled as a desktop measurement. |
| `desktop_constrained` | Docker or WSL2 with `--cpus=4 --memory=1g` and `cv2.setNumThreads(4)`. Shows memory pressure and thread scaling only. **It is not a CM4 timing prediction.** |
| `cm4_estimate_uncalibrated` | Desktop stage times × a user-entered factor, labelled uncalibrated. |
| `cm4_calibrated` | Uses per-stage factors fitted from real CM4 runs of the same benchmark (Phase 8). |
| `cm4_measured` | Imported telemetry from a real CM4 run of `simulator.bench` (Phase 8). |

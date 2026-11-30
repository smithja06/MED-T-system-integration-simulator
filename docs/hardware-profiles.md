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
| Driver topology | `[unk]`. One MOSFET per motor with direct GPIO or LEDC PWM? 2× PCA9685 (16 channels each)? Multiplexed? |
| PWM frequency | `[unk]`, default 1 kHz `[prov]` (from the LED profile) |
| Start-up duty `d_start` | 0.25 `[prov]` |
| Spin-up τ / spin-down τ | 40 ms / 80 ms `[prov]` |
| Supply / current limit | `[unk]` (24 × ERM start current can exceed a USB supply) |
| Patch → motor map | identity `p → p` `[prov]` until the array layout is confirmed |

## 5. Constraints for CM4 realism (simulator settings, not emulation)

| Profile | Purpose |
|---|---|
| `desktop` | Native speed, labelled as a desktop measurement. |
| `desktop_constrained` | Docker or WSL2 with `--cpus=4 --memory=1g` and `cv2.setNumThreads(4)`. Shows memory pressure and thread scaling only. **It is not a CM4 timing prediction.** |
| `cm4_estimate_uncalibrated` | Desktop stage times × a user-entered factor, labelled uncalibrated. |
| `cm4_calibrated` | Uses per-stage factors fitted from real CM4 runs of the same benchmark (Phase 8). |
| `cm4_measured` | Imported telemetry from a real CM4 run of `simulator.bench` (Phase 8). |

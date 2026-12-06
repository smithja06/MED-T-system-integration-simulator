# Bench checklist (7–8 December physical sessions)

Release 0.10.0rc1. Work top to bottom and **stop at the first surprise**: write down what you saw before changing
anything. Each stage has a fallback so the day still produces evidence if a stage fails.

**Hard rule:** nothing beyond LEDs until the electrical checks and an independent shutdown path have been verified
**by you on the bench**. The software cannot verify wiring, current or shutdown.

Guides: [raspberry-pi.md](raspberry-pi.md), [esp32.md](esp32.md), safety [physical-deployment.md §8](physical-deployment.md#8-safety-read-before-anything-moves).

## A. Inventory (before power)

- [ ] Pi model read from the board **and** later from `/proc/device-tree/model` (Zero / Zero W / Zero 2 W / CM4 / CM5); power supply; SD card with 64-bit Pi OS Lite (32-bit only for an original Zero).
- [ ] ESP32 board type (classic ESP32 vs ESP32-S3), USB **data** cable, what firmware is flashed (and its source).
- [ ] LED matrix for the legacy sketch. Motors, drivers and motor supply **stay disconnected today** unless stage G's preconditions are met.
- [ ] Bench supply with an accessible off switch; common ground plan; flyback diodes if any motor will ever be connected.
- [ ] Desktop: repository at the release commit, `python scripts/doctor.py` all required OK, native host built.
- [ ] Notebook: commit SHA, config IDs, time of each step.

*Fallback:* unknown firmware or board → do stages B, D, E only (no transmission to the board).

## B. Desktop simulator (no hardware)

- [ ] Start the simulator (`run_windows.ps1` / `run_linux.sh`), open http://127.0.0.1:8765.
- [ ] Integrated pipeline with `02_legacy16_led_virtual.json` active, synthetic source: packets accepted by the native legacy receiver, receiver state visible.
- [ ] `transport send-test --target serial:loop:// --profile legacy16 --count 3 --arm` → `written_packets: 3`, `bytes_written: 45`.
- [ ] Capture `send-test --target file:legacy.v1 ... --arm`, replay `bridge receiver --replay legacy.v1 --profile legacy16`: 3 accepted.

*Fallback:* if the dashboard fails, the command-line checks alone prove the software path. Record the error.

## C. ESP32 communications (LEDs only, motor supply disconnected)

- [ ] `transport list-ports` unplugged/plugged → port identified.
- [ ] `send-test --target serial:<PORT> --profile legacy16 --count 3` **without** `--arm` → port opens, `written_packets: 0`.
- [ ] Same with `--arm --interval-s 0.5` → watch the LEDs; record what each packet did. Remember that state 0 is a dim 1 Hz blink, not off.
- [ ] Optional: dashboard, `08_physical_legacy16_serial_bench.json` with your port typed in → Activate → Connect → Arm → integrated synthetic run → LEDs follow; Disarm → Disconnect.

*Fallback:* port won't open → check permissions/serial monitor; LEDs don't react → confirm the sketch and pins with your Arduino tooling (no flashing by this software); keep the capture file for later analysis.

## D. Pi preflight

- [ ] Install (raspberry-pi.md §3, or §6 for an original Zero).
- [ ] `preflight --config examples/hardware/09_headless_compute_only.json --smoke --json > preflight.json`. Keep it.
- [ ] Check: DIS optical flow present, pydantic 2, smoke run completed, memory available.

*Fallback:* dependencies don't install (ARMv6) → skip E; use the Pi only as a serial link with replay (raspberry-pi.md §6) in F.

## E. Embedded workload (compute-only on the Pi)

- [ ] `deploy --hardware-config examples/hardware/09_headless_compute_only.json --target none --source synthetic --duration-s 30 --out e1.json`.
- [ ] Repeat with `--cv-threads 1` and with the default; optionally `--source video` with a clip in a media directory.
- [ ] Record the rates as **physical device** measurements (no comparison claims beyond that device).

*Fallback:* too slow → `--width 320 --height 240 --fps 10 --strategy edge_only`, and note it.

## F. Hybrid or replay

- [ ] Pi → desktop virtual receiver: `bridge receiver --listen 0.0.0.0:9750 --bind-lan --profile legacy16` on the desktop, `deploy --profile legacy16 --target tcp:DESKTOP_IP:9750 --arm --duration-s 30` on the Pi. Accepted counts vs prepared/sent.
- [ ] Or capture on the Pi (`--target file:cap.v1 --arm`) and replay on the desktop (`bridge receiver --replay cap.v1`), labelled replay.

*Fallback:* network blocked → capture-and-replay only.

## G. Physical end-to-end (Pi → ESP32)

LEDs, legacy16, the legacy sketch:

- [ ] `deploy --hardware-config examples/hardware/10_pi_to_esp32_legacy16.json --target serial:/dev/ttyUSB0 --source synthetic --duration-s 10 --arm --out g1.json` (your port).
- [ ] Watch the LEDs; compare with `g1.json` (`deployment.transport`, `written_packets`, `short_writes`).
- [ ] Stop with Ctrl+C mid-run once: the result is still written; the LEDs keep their last state (expected); unplug to stop them.

**Motors are not part of this release's bench plan.** They need, all verified by you: 24-patch firmware that you supply
(none exists here), the electrical checks (supply sized for all motors, common ground, flyback diodes, logic-level gate
drive), a tested power cut-off, and `--i-have-verified-output-shutdown`, which is your statement, not a verification.
Then one channel first.

*Fallback:* Pi cannot compute in real time → desktop compute to the ESP32 (stage C dashboard path) plus the Pi
results from E, reported separately.

## Record for every stage

Commit SHA · configuration `config_id` · command line · JSON output · photo/video of LEDs · supply voltage/current read
from the bench supply · anomalies with times. Labels: **physical device**, **constrained container**, **ARM64
emulated**, **modeled output**, **replay**; only what you observed is **confirmed output**.

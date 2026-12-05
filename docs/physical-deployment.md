# Physical deployment guide (Phase 6A, for the 7–8 December bench sessions)

Nothing in this guide has been run on a physical Raspberry Pi or ESP32 by this project. Every step is prepared and
tested against test endpoints (pyserial `loop://` and `socket://`, loopback TCP, capture files, a POSIX
pseudo-terminal in Linux containers) and against ARM64 **emulation**. The first bench session is the first physical
test.

Background: [hardware-configuration.md](hardware-configuration.md).

**Release 0.9.0rc1:** step-by-step guides now live in [raspberry-pi.md](raspberry-pi.md) (Pi identification, install,
preflight, workloads, ARMv6 reduced path), [esp32.md](esp32.md) (board, firmware, send-test, capture, errors) and
[bench-checklist.md](bench-checklist.md) (stages A–G with fallbacks). This document remains the reference for the
safety rules (§8) and the combinations C–F. Ready-made configurations: [examples/hardware/](../examples/hardware/).

## 1. What to bring

The parts:

- the Pi (Zero 2 W, CM4 + carrier, or CM5 + carrier), with its power supply and a microSD card or eMMC flashing setup;
- the ESP32 board and a USB data cable (not charge-only);
- for LED tests: the LED matrix used by the legacy sketch;
- for motor tests: ERMs, drivers, and a **separate bench supply with an accessible off switch**;
- a USB serial adapter if you will use GPIO UART;
- the desktop with this repository, `.venv`, Docker Desktop and the built native host (`python scripts/build_native.py`).

Saved configurations to export from the Hardware workspace (section G):

- `cm4_2gb` or `cm5_2gb`, with `compute_mode: physical_pi`;
- the legacy LED configuration (`receiver_mode: physical_esp32`, `output: legacy_led`).

## 2. Operating system

- Use **Raspberry Pi OS (64-bit) Lite**, Bookworm or later, on Zero 2 W, CM4 and CM5.
- Enable SSH in Raspberry Pi Imager and set the user, Wi-Fi and locale there.
- The original Zero / Zero W can only run the 32-bit (ARMv6) image; see §11.

## 3. Install on the Pi (64-bit)

```sh
sudo apt update && sudo apt install -y git python3-venv python3-dev
git clone <your copy of this repository> medt-sim && cd medt-sim
python3 -m venv ~/medt-venv
~/medt-venv/bin/pip install -r requirements-pi.txt          # minimum versions; desktop pins are in constraints.txt
sudo usermod -aG dialout $USER                               # serial access; log out and in again
```

- If pip cannot find an OpenCV wheel, use `sudo apt install python3-opencv` and recreate the venv with
  `--system-site-packages`.
- The dashboard is optional on the Pi (`pip install fastapi uvicorn` only if you want it). The deployment runner is
  headless.

Run everything below from the repository root with `PYTHONPATH=backend`.

## 4. Preflight (always first)

```sh
PYTHONPATH=backend ~/medt-venv/bin/python -m medt_sim.hardware.preflight --config cm4_2gb.json --smoke
```

The report covers:

- **Device:** model (from the device tree), architecture, 32- or 64-bit userland, OS, kernel, Python, and memory
  (total and available).
- **Dependencies:** numpy, OpenCV with DIS optical flow, pydantic 2, psutil, and pyserial.
- **Peripherals:** serial devices and cameras, **listed only**.
- **Configuration comparison:** requested versus detected values.
- **Smoke run:** a short real run of the production pipeline on synthetic frames.

Keep the JSON output (`--json > preflight.json`) with your notes. It is the first real measurement of that device.

## 5. Find the ESP32 serial port (do not transmit yet)

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport list-ports
```

- **On the Pi**, the port is usually `/dev/ttyUSB0` (CP210x or CH340 bridge) or `/dev/ttyACM0` (native USB). For GPIO
  UART it is `/dev/serial0`, after enabling it in `raspi-config` and disabling the serial console.
- **On Windows**, look for `COMn`.

Listing opens nothing and sends nothing. Plug and unplug the board to identify which device it is.

## 6. ESP32 firmware compatibility

| Firmware | Patches | Use with | Status |
|---|---|---|---|
| Legacy LED sketch (vendored, unchanged) | 16 (4×4) | `output: legacy_led`, profile legacy16 | Exists. Pins are for a **classic ESP32**; it is not portable to an ESP32-S3 as is (GPIO23 does not exist there). |
| 24-patch test firmware | 24 (6×4) | `direct_erm` / `dual_pca9685`, profile experimental24 | **Not in this repository.** Any such firmware is yours: keep it separate and labelled. The experimental24 virtual receiver is not firmware. |

- This project never flashes a board.
- Flash the legacy sketch yourself with the Arduino tooling you already use, and confirm the LEDs behave as expected
  before connecting this software.
- 24-patch packets are refused for a 16-patch configuration and never resized.

## 7. Wiring

- **Over USB**, the cable carries both data and power.
- **Over GPIO UART**, connect Pi TX (GPIO14) → ESP32 RX, Pi RX ← ESP32 TX, and GND–GND. Both sides are 3.3 V logic;
  never connect 5 V signals.
- The V1 settings are 115200 8N1.
- Proposed motor architecture: ESP32-S3 + 2× PCA9685 + 24 MOSFET ERMs. It is documented only
  ([hardware-profiles.md](hardware-profiles.md) §4.3), and the PCA9685 model here is virtual.

## 8. Safety (read before anything moves)

- **Prefer LEDs or a disconnected motor supply** for every first test.
- **Connecting does not send.** Nothing is written until you **arm**, in the workspace or with `--arm`.
- **One arming policy everywhere (Phase 6A.1).** The workspace, `send-test`, the deployment runner (with or without a
  saved configuration) and the serial bridge (forwarded or `--replay`ed frames) all apply the same rule on a physical
  serial port:
  - LED output (`legacy_led`, or 16-patch legacy frames) arms with `--arm`;
  - motor-capable output (`direct_erm`, `dual_pca9685`, or any 24-patch frames) also needs
    `--i-have-verified-output-shutdown` (or the workspace checkbox). **`--arm` alone is refused** and nothing is
    written;
  - if the output cannot be determined, arming is refused.
  The acknowledgement is your statement that an independent shutdown path was verified. The software cannot verify it
  electrically.
- **Serial targets (Phase 6A.2).** Use a device path (`/dev/ttyUSB0`, `/dev/ttyACM0`, `COM5`) for the ESP32. A
  `spy://` wrapper is treated as the same physical port. Other pySerial URL handlers (`alt://`, `rfc2217://`,
  `hwgrep://`, ...) and `file:` targets that name a device are refused. `loop://` is for software checks only.
  `file:` captures only regular files: symbolic links (whatever their spelling: `link`, `link/`, `link/.`) and
  any device, pipe, socket or directory are refused, and nothing is written to them.
- **`--target none` is compute-only.** It cannot be combined with `--arm`, because nothing would be written; the
  runner rejects it before starting.
- **Legacy state 0 is not "off"**: it shows 25 % intensity blinking at 1 Hz ([binary-protocol.md](binary-protocol.md)).
  V1 has **no all-off packet**, and this project does not invent one.
- **Disconnecting or stopping the software may not stop actuation.** The receiver keeps its last applied state.
  Cutting motor power is the only verified stop.
- **Electrical values are not simulated:** current, power, supply droop, back-EMF and heat. You need a motor supply
  sized for every motor at once, a common ground, flyback diodes, logic-level MOSFET gate drive, and a reachable power
  switch.
- Only one program may own a serial port at a time. Close the Arduino serial monitor before connecting.

## 9. Bench test 1: serial path without the ESP32 (desktop or Pi)

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:loop:// --profile legacy16 --count 3 --arm
```

The expected output is `written_packets: 3`, `bytes_written: 45`, `physical: false`. This proves the software path
only.

## 10. Bench test 2: three legacy LED packets to the ESP32

```sh
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:/dev/ttyUSB0 --profile legacy16 --count 3 --interval-s 0.5
#  -> not armed: offered 3, written 0 (checks that the port opens and that nothing is sent)
PYTHONPATH=backend python -m medt_sim.hardware.transport send-test --target serial:/dev/ttyUSB0 --profile legacy16 --count 3 --interval-s 0.5 --arm
```

- Watch the LEDs. "Written" means the OS accepted the bytes, not that the ESP32 applied them; only your observation
  confirms that.
- Record what you saw against the packet states printed by the tool.

## 11. Bench test 3: real-time pipeline on the Pi → ESP32 (combination F)

```sh
PYTHONPATH=backend python -m medt_sim.hardware.deploy --hardware-config legacy_led.json \
  --target serial:/dev/ttyUSB0 --source synthetic --duration-s 30 --arm --out deploy-1.json
#   --source video --video clip.mp4   or   --source webcam --webcam-device 0
```

What the runner does:

- It reuses the production pipeline (vision → classification → V1 encode) and the 20 Hz latest-valid send policy.
- Packets not sent before the next tick are counted as superseded.
- The result records the workload, the scheduler counts (prepared, sent, superseded) and the transport counts. It
  also records its own wall-clock rates, measured **on that device**.
- Motor outputs additionally need `--i-have-verified-output-shutdown`, also when only `--profile experimental24` is
  given (no saved configuration).
- The result separates `deployment.compute`, `deployment.transport` and `deployment.overall`. An armed run that wrote
  nothing (for example no bridge connected) is **failed** with exit code 1, even though the computation completed.

**Original Pi Zero / Zero W (ARMv6):**

- There is no PyPI OpenCV wheel, so install from apt. The apt `python3-pydantic` is version 1 and unusable; pydantic 2
  needs an armv6l `pydantic-core` wheel or a long Rust build. See `requirements-pi.txt`.
- ARMv6 compatibility is **unverified**, and ARM64 tests say nothing about it. Real-time vision is not promised.
- Reduced workflow:
  - run preflight first, then the serial tests (§9–§10), which need only pyserial and the encoder;
  - then a short synthetic run (`--duration-s 10`), with `--width 320 --height 240` if it is too slow;
  - to check bytes offline, capture with `--target file:cap.v1` and replay the file on the desktop
    (`bridge receiver --replay cap.v1`, labelled replay).

## 12. Bench test 4: Pi compute → virtual receiver on the desktop (combination E)

On the desktop:

```sh
PYTHONPATH=backend python -m medt_sim.hardware.bridge receiver --listen 0.0.0.0:9750 --bind-lan --profile legacy16
```

On the Pi:

```sh
PYTHONPATH=backend python -m medt_sim.hardware.deploy --profile legacy16 --target tcp:DESKTOP_IP:9750 --duration-s 30 --arm
```

- The desktop prints receiver counts (accepted and rejected, with host-inferred reasons for legacy16) every 2 s.
- Receiver time is wall-clock arrival time, not the virtual UART.
- Use `--bind-lan` only on a trusted bench network. For a replay, use `--replay cap.v1`; its output is labelled
  "replay (NOT live integration)".

## 13. Bench test 5: Docker-constrained compute → physical ESP32 (combination D)

Docker Desktop on Windows cannot pass USB serial into a container, so a host bridge forwards the bytes:

```sh
python scripts/medt_container.py deploy --hardware-config cm4_1gb.json --port 9750 --duration-s 60 --arm
# in a second terminal on the host:
PYTHONPATH=backend python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 --serial COM5 --profile legacy16 --arm
```

- The container publishes on 127.0.0.1 only and never sees the Docker socket. Its limits are verified as in Phase 5B.
- The bridge splits frames at the delimiter and forwards **the exact bytes**; it never decodes and re-encodes them.
- The bridge applies the same arming policy at the serial port: 24-patch (motor-capable) frames need
  `--i-have-verified-output-shutdown` on the bridge too, whatever the container did.
- A captured stream can be written to the port with `bridge serial --replay cap.v1 --serial COM5 --profile legacy16
  --arm` (labelled replay, paced by `--replay-hz`, default 20). This is replay, not live integration.

## 14. What to record each session

Record the following:

- `preflight.json`;
- the hardware configuration JSON (its `config_id`);
- the commit;
- each `deploy` / `bridge` JSON output;
- photos or video of the LEDs or motors;
- the supply voltage and current **read from the bench supply** (the software has none);
- any anomaly with its time.

Label results as follows:

- results from the device: **physical device**;
- container runs: **constrained container**;
- `--platform linux/arm64` runs on x86: **ARM64 emulated**;
- anything from the integrated runtime: **modeled output**.

Only what you observed on the hardware is **confirmed output**.

## First test sequence (in order; stop at the first surprise)

1. Desktop: `transport send-test --target serial:loop:// --arm` (§9). This checks the software only.
2. Pi: install (§3), then `preflight --smoke` (§4). Save the JSON.
3. Pi: `list-ports` with the ESP32 unplugged, then plugged in (§5).
4. ESP32 with the legacy LED sketch and LEDs only (motor supply disconnected). Run `send-test` without `--arm`: the
   port opens and nothing is written.
5. The same with `--arm --count 3`. Confirm visually.
6. `deploy --source synthetic --duration-s 10 --arm` to the LEDs (§11).
7. Optional: Pi → desktop virtual receiver (§12), to compare the accepted counts with what the LEDs showed.
8. Only after a verified power cut-off, and only with 24-patch test firmware that you supply: motors, one channel
   first, with `--i-have-verified-output-shutdown`.

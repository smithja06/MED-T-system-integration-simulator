# Raspberry Pi guide (headless deployment runner)

Release 0.10.0rc2. **Nothing here has been run on a physical Raspberry Pi by this project.** The commands are tested on
desktop Linux containers and ARM64 *emulation*; the first bench session is the first physical run. Safety rules:
[physical-deployment.md §8](physical-deployment.md#8-safety-read-before-anything-moves). Order of the whole bench day:
[bench-checklist.md](bench-checklist.md).

The Pi runs the **headless deployment runner** (`medt_sim.hardware.deploy`): the production pipeline (vision →
classification → V1 encode) in real time, writing V1 bytes to a target. The dashboard is not needed on the Pi.

## 1. Identify the Pi (the Zero variant matters)

```sh
cat /proc/device-tree/model; echo        # e.g. "Raspberry Pi Zero 2 W Rev 1.0" or "Raspberry Pi Zero W Rev 1.1"
uname -m                                 # aarch64 = 64-bit ARMv8; armv7l = 32-bit OS on ARMv8; armv6l = original Zero
getconf LONG_BIT                         # userland: 64 or 32
free -m                                  # total / available RAM
. /etc/os-release; echo "$PRETTY_NAME"   # Raspberry Pi OS release (Bookworm or later recommended)
python3 --version                        # 3.11 on Bookworm, 3.13 on Trixie
```

| You see | Board | Configuration `module` | Path |
|---|---|---|---|
| `Zero 2 W`, `aarch64` | Pi Zero 2 W, 64-bit OS | `pi_zero_2_w` (examples 09, 10) | §3 standard install |
| `Zero 2 W`, `armv7l` | Zero 2 W on a 32-bit OS | `pi_zero_2_w` | reinstall the **64-bit** Lite image if you can; otherwise §6 |
| `Zero` / `Zero W` / `Zero WH`, `armv6l` | original Zero (ARMv6, 1 core) | `pi_zero` (edit `module` in the example) | §6 reduced path; **unverified** |
| `Compute Module 4` / `5` | CM4 / CM5 | `cm4` / `cm5` with your RAM size | §3 |

The `module` and `ram_mib` values are nominal labels. Preflight (§4) records what the device actually reports.

## 2. Operating system

Raspberry Pi OS **Lite (64-bit)**, Bookworm or later, written with Raspberry Pi Imager (enable SSH, set the user,
Wi-Fi and locale there). The original Zero can only run the 32-bit image.

## 3. Install (64-bit Pi OS)

```sh
sudo apt update && sudo apt install -y git python3-venv
git clone <your copy of this repository> medt-sim && cd medt-sim       # or copy the release folder over SSH
python3 -m venv ~/medt-venv
~/medt-venv/bin/pip install -r requirements-pi.txt     # minimum versions (numpy, OpenCV headless, pydantic 2, psutil, pyserial)
~/medt-venv/bin/python -c "import cv2; print(cv2.__version__, hasattr(cv2, 'DISOpticalFlow_create'))"   # expect: <version> True
sudo usermod -aG dialout "$USER"                       # serial access; log out and back in
```

- `requirements-pi.txt` lists **minimum** versions. The validated desktop set is `requirements.txt` +
  `constraints.txt` and has not been tested on a Pi.
- No OpenCV wheel for your Python? `sudo apt install python3-opencv`, recreate the venv with
  `python3 -m venv --system-site-packages ~/medt-venv`, then install the rest of `requirements-pi.txt`.
- The Python requirement for the Pi runner is whatever its dependencies need (Bookworm's 3.11 is expected to work);
  only Python 3.14.2 on the desktop has been validated.

From here on, run commands from the repository root:

```sh
export PYTHONPATH=backend PY=~/medt-venv/bin/python
```

## 4. Preflight (always first; keep the JSON)

```sh
$PY -m medt_sim.hardware.preflight --config examples/hardware/09_headless_compute_only.json --smoke
$PY -m medt_sim.hardware.preflight --config examples/hardware/09_headless_compute_only.json --smoke --json > preflight.json
```

Reports device model, architecture, 32/64-bit userland, OS, kernel, Python, memory, the dependency versions
(including DIS optical flow), serial devices and cameras (**listed only, never opened**), requested versus detected
values, and a short smoke run of the real pipeline on synthetic frames. This is the first real measurement of that
device.

## 5. Compute-only workloads (nothing is transmitted)

```sh
# synthetic scene, 30 s, legacy16 profile, threads from the configuration
$PY -m medt_sim.hardware.deploy --hardware-config examples/hardware/09_headless_compute_only.json \
    --target none --source synthetic --duration-s 30 --out run-synthetic.json

# a recording: put it in a media directory first (never commit recordings)
MEDT_SIM_MEDIA_DIR=~/media $PY -m medt_sim.hardware.deploy --profile legacy16 --target none \
    --source video --video clip.mp4 --duration-s 30 --out run-video.json
```

- `--target none` is compute-only and **cannot** be combined with `--arm`.
- **OpenCV threads:** `--cv-threads N` (or `resources.cv_threads` in the configuration). Start with `1` on a Zero 2 W
  and compare with `2`/`4`; never more than the cores.
- **Receiver profile:** `--profile legacy16` (16 patches, the legacy LED sketch) or `experimental24`. A saved
  configuration decides it through its `output`.
- **Too slow?** `--width 320 --height 240`, `--fps 10`, `--strategy edge_only`.
- The JSON result separates `deployment.compute`, `deployment.transport` and `deployment.overall`, and records rates
  measured **on that device**. Label them "physical device".

## 6. Original Pi Zero / Zero W (ARMv6): reduced path

ARMv6 compatibility is **unverified** (TD-34) and ARM64 results say nothing about it. There is no PyPI OpenCV wheel
and Debian's `python3-pydantic` is version 1 (unusable).

```sh
sudo apt install -y python3-opencv python3-numpy python3-psutil python3-serial python3-venv
python3 -m venv --system-site-packages ~/medt-venv
~/medt-venv/bin/pip install "pydantic>=2.7,<3"   # needs an armv6l pydantic-core wheel (piwheels) or a long Rust build
```

If that works, run preflight and a **short** synthetic run (`--duration-s 10 --width 320 --height 240
--cv-threads 1`). Real-time vision is not promised on a single ARM11 core.

If pydantic 2 or OpenCV cannot be installed, the Zero can still be the **serial link**, using captured bytes:

1. **Capture on any machine that runs the pipeline** (desktop or a Zero 2 W):
   `python -m medt_sim.hardware.deploy --profile legacy16 --target file:cap.v1 --arm --duration-s 10`.
   A capture file is non-physical, so `--arm` only enables writing to it.
2. **Replay** those exact bytes to the ESP32: `python -m medt_sim.hardware.bridge serial --replay cap.v1 --serial
   /dev/ttyUSB0 --profile legacy16 --arm` (paced at `--replay-hz`, default 20).

This is **replay, not on-device vision**: it tests the transport and the receiver, never the Pi's ability to compute
the pipeline. Label it "replay". The bridge needs only the Python standard library and pyserial
(`sudo apt install python3-serial`), so it runs even where OpenCV and pydantic 2 cannot be installed. That import
path was checked with those packages blocked on the desktop, not on an ARMv6 board.

## 7. V1 capture and inspection

```sh
$PY -m medt_sim.hardware.deploy --profile legacy16 --target file:cap.v1 --arm --source synthetic --duration-s 10 --out cap.json
od -A d -t x1 cap.v1 | head          # raw bytes; frames end at the 0x00 delimiter
```

`file:` targets accept only a new or existing **regular** file (symlinks, devices, pipes and directories are refused).
On the desktop, `python -m medt_sim.hardware.bridge receiver --replay cap.v1 --profile legacy16` decodes the capture
with the existing virtual receiver and prints accepted/rejected counts (labelled replay).

## 8. Pi → virtual receiver on the desktop (combination E)

Desktop (trusted bench network only):

```sh
PYTHONPATH=backend python -m medt_sim.hardware.bridge receiver --listen 0.0.0.0:9750 --bind-lan --profile legacy16
```

Pi:

```sh
$PY -m medt_sim.hardware.deploy --profile legacy16 --target tcp:DESKTOP_IP:9750 --duration-s 30 --arm --out e.json
```

A TCP target is non-physical: `--arm` enables writing. Receiver time on the desktop is wall-clock arrival, not the
virtual UART.

## 9. Pi → ESP32 (combination F)

Follow [esp32.md](esp32.md) first (identify the port, `send-test` without and then with `--arm`). Then:

```sh
$PY -m medt_sim.hardware.deploy --hardware-config examples/hardware/10_pi_to_esp32_legacy16.json \
    --target serial:/dev/ttyUSB0 --source synthetic --duration-s 10 --arm --out f.json
```

`/dev/ttyUSB0` is an example: use the port you identified. LED output arms with `--arm`; motor-capable output also
needs `--i-have-verified-output-shutdown` and 24-patch firmware that this repository does not contain.

## 10. Stop and clean up

- **Ctrl+C** (SIGINT) or SIGTERM stops `deploy` at the next tick; it closes the transport and still writes its JSON
  result. `bridge` stops on Ctrl+C. Bounded runs also stop by themselves (`--duration-s`, at most 3600 s).
- Stopping the software **does not stop actuation**: the ESP32 keeps its last applied state, and legacy state 0 is
  not "off". Unplug the ESP32 or cut the LED/motor supply.
- Check nothing is left: `pgrep -af medt_sim` (should print nothing).
- Copy `preflight.json`, the run JSONs and your notes off the Pi. They are local files; nothing is uploaded.

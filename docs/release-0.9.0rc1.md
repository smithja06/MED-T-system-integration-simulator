# Release candidate 0.9.0rc1 (local manifest)

| | |
|---|---|
| Version | **0.9.0rc1** (Python / PEP 440); **0.9.0-rc.1** (frontend package, semver) |
| Status | release **candidate**, awaiting independent operational review. Not tagged, not published, not pushed. |
| Nature | engineering development and testing platform. **Not a clinical or medical device. Not validated on physical hardware.** |
| Baseline | Phase 6A approved at `d808114` |
| Software commit | `933c6a4` (the code the validation below ran on: `99c39f5` plus a setup-script message fix re-checked separately); this manifest and the guides are committed on top of it |
| Date | 2026-12-05 |

The commit of a running copy is reported by `GET /api/health` (version), recorded in constrained-run records
(`software_commit`, from the `MEDT_SIM_COMMIT` build argument), and printed by `git log -1`.

## Supported environments

| Environment | Status | Validated with |
|---|---|---|
| Windows 11, native | **validated** (clean clone: setup, doctor, backend, UI, Chromium, integrated, experiments, clean stop) | Python 3.14.2, Node 24.13.0 / npm 11.21, MinGW g++ 6.3.0 |
| Linux x86-64 (Debian trixie), native | **validated in a container** (setup_linux.sh, run_linux.sh, SIGINT stop, headless runner) without npm (frontend not built there) | Python 3.14.2 (`python:3.14.2-slim-trixie`), g++ 14.2 |
| Docker Desktop (WSL2), runtime image | **validated** (compose quick start, constrained Mode A with verified limits) | Docker 29.10.1; base images `python:3.14.2-slim-trixie`, `node:24.13.0-trixie-slim` |
| macOS 26 (Apple Silicon), native | **validated on GitHub's macOS runner** (`.github/workflows/macos.yml`): setup, doctor, smoke test, backend, frontend, Chromium. OpenCV threads: automatic or 1 only (Apple GCD), TD-41 | Python 3.14, Node 24, Apple clang |
| WSL2 / other Linux distributions | expected to follow the Linux path; **not validated** | — |
| Raspberry Pi OS 64-bit (Zero 2 W, CM4, CM5), headless runner | **prepared, not run on a device**; ARM64 tested only under emulation (earlier phases) | — |
| Original Pi Zero / Zero W (ARMv6) | **unverified**; reduced replay path documented | — |
| ESP32 (classic) with the official legacy LED sketch | **prepared, not run on a device** | — |
| ESP32-S3, 24-patch firmware, PCA9685 boards, motors | **not supported by this release** (no firmware; PCA9685 is a virtual model) | — |

## Dependencies and lockfiles

- **Python runtime** (`requirements.txt`, exact): fastapi 0.165.0, uvicorn[standard] 0.55.0, pydantic 2.14.4,
  numpy 2.5.5, opencv-python-headless 5.1.0.95, psutil 7.2.2, pyserial 3.5.
- **Python dev** (`requirements-dev.txt`): + pytest 9.2.0, httpx 0.29.0, websockets 17.4.
- **Transitive set** (`constraints.txt`): exact versions validated on the Windows host. Native setup (Windows and
  Linux) and the container build install with `-c constraints.txt`. There are no hashes (TD-39).
- **Raspberry Pi** (`requirements-pi.txt`): minimum versions only; not validated on a device.
- **Frontend** (`frontend/package-lock.json`, `npm ci`): React 19.3.1, Vite 8.4.0, TypeScript 7.0.2, Vitest 5.1.2,
  Playwright 1.65.1, jsdom 29.1.1, json-schema-to-typescript 16.0.0.
- **Floors** (from dependency metadata): Python ≥ 3.12; Node `^20.19 || >=22.12` to build, `^22.13 || ^24 || >=26`
  for the test tooling. Only the versions in the table above have been run.

## Native build prerequisites

- The native legacy16 firmware host needs a **C++14 compiler** (`g++`, or `MEDT_SIM_CXX`). It is optional: without
  it, the native legacy16 receiver is reported unavailable and everything else works.
- `scripts/build_native.py` refuses to build if the vendored sketch's SHA-256 differs from `vendored/PROVENANCE.json`.
- Output: `build/native/medt_fw_host[.exe]` and `build_info.json` (compiler, flags, sketch hash). Gitignored.

## Supported hardware (as configuration targets, all nominal)

Modules: Pi Zero / Zero W (512 MB), Pi Zero 2 W (512 MB), CM4 (1/2/4/8 GB), CM5 (2/4/8/16 GB), custom. Receivers: virtual, physical ESP32 (legacy LED
sketch). Outputs: legacy LED, direct ERM (modelled), dual PCA9685 (virtual register-level model). Module values are
labels, never performance; Docker quotas are never ARM processor speed. Ten examples: `examples/hardware/`.

## Platform limitations

- Docker Desktop on Windows cannot pass USB serial into a container; a host bridge forwards bytes (combination D).
- The server binds to loopback only and has no network authentication; `--bind-lan` on the bridge is for a trusted
  bench network only.
- Webcam behaviour depends on the OS camera backend (DirectShow on Windows).
- A few backend timing tests are load-sensitive (TD-06): do not run the suite next to builds or benchmarks.

## What is not claimed

No physical Raspberry Pi, ESP32, LED or motor run. No electrical verification of anything, including shutdown. No
performance figure for any Pi. No clinical suitability. Experimental24 is a virtual receiver, not firmware.

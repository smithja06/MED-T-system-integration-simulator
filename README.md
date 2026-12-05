# MED-T System Integration Simulator

A local, browser-based engineering simulator for McMaster MED-T's Sensory Substitution project. It runs the MED-T
processing algorithms on synthetic scenes, recordings or a webcam, encodes the result as the project's V1 serial
packets, and stands in for the receiver and the tactile output. It also prepares the first physical tests with a
Raspberry Pi and an ESP32.

![Live workspace](docs/images/phase2-live-workspace.jpg)

## Maturity: release candidate 0.9.0rc1

**An engineering development and testing platform. Not a clinical or medical device**, and not validated on any
physical hardware: no Raspberry Pi, ESP32, LED or motor run has been performed by this project. Motor, PCA9685 and
receiver behaviour shown in the app is **modelled**. Container and ARM64-emulated figures are never Raspberry Pi
performance. Details: [release notes](docs/release-0.9.0rc1.md) · [release handoff](docs/phase-07-release-handoff.md)
· [technical debt](docs/technical-debt.md).

## What it does

| Area | State |
|---|---|
| Inputs: synthetic scenes, videos (`media/`), webcam | implemented |
| Vision: edge density (Canny) and DIS optical flow, production-derived from MED-T; combined strategies; optional ORB ego-motion compensation (experimental) | implemented, reference-tested |
| Classification and V1 packet encoding (COBS + CRC, 115200 8N1 virtual UART) | implemented |
| Receivers: native **legacy16** LED firmware host (the official sketch, compiled unchanged) and the **experimental24** virtual ERM receiver (6×4) | implemented; experimental24 is experimental |
| Tactile output models: direct ERM, virtual dual PCA9685 (register level) | modelled, examples only |
| Integrated runtime: camera → vision → classification → V1 → UART → receiver → motors | implemented |
| Performance laboratory: experiments, comparison, CSV/JSON export | implemented, desktop measurements |
| Docker: complete simulator, resource-constrained experiments with verified limits | implemented |
| Hardware configuration: module, RAM, budgets, threads, compute/receiver/output modes | implemented; values are nominal labels |
| Physical transport and headless deployment runner (Pi → ESP32) | implemented, **not physically tested** |

## Architecture (one paragraph)

A Python backend (`backend/medt_sim`: FastAPI, OpenCV, NumPy, pydantic) owns every session: the Live vision engine,
the communications runtime (virtual UART + receivers, including the native firmware host subprocess), the integrated
coordinator, the experiment runner, and the hardware manager with its physical transport. A React/TypeScript
frontend (`frontend/`, built with Vite) is served by the same process on **127.0.0.1 only**; state-changing calls need
a per-process token. Headless command-line tools (`medt_sim.hardware.preflight`, `.deploy`, `.transport`, `.bridge`)
reuse the same production pipeline on a Pi. `scripts/medt_container.py` is the only thing that talks to Docker.
Details: [architecture](docs/architecture.md) · [ADRs](docs/adr/) · [integrated runtime](docs/integrated-runtime.md).

## Quick start

| | Native Windows | Linux / WSL | Docker (optional) |
|---|---|---|---|
| Needs | Python 3.12+ (validated 3.14.2), Node 24 (build only), optional g++ (C++14) for the legacy16 receiver | same; `python3-venv` | Docker Desktop / Engine |
| Set up | `powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1` | `sh scripts/setup_linux.sh` | `docker compose build` |
| Check | `.venv\Scripts\python scripts\doctor.py` | `.venv/bin/python scripts/doctor.py` | — |
| Run | `powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1` | `sh scripts/run_linux.sh` | `docker compose up` |
| Stop | Ctrl+C | Ctrl+C | Ctrl+C, then `docker compose down` |

Open **http://127.0.0.1:8765**. Docker is never required for native use. Setup installs only into `.venv` and
`frontend/node_modules`; nothing system-wide. Raspberry Pi (headless, no dashboard): [docs/raspberry-pi.md](docs/raspberry-pi.md).
Full instructions and troubleshooting: [docs/setup.md](docs/setup.md).

## Using it

1. **Live** — pick a source, start the vision engine, watch per-patch edge/motion values.
2. **Communications** — V1 packets over the virtual UART to a receiver; inject transport faults.
3. **Integrated pipeline** — the whole chain end to end with a chosen receiver profile and classifier.
4. **Hardware** — choose the module (Pi Zero, Zero 2 W, CM4, CM5, custom) and RAM, resource budgets, OpenCV threads,
   compute mode (virtual desktop, Docker, physical Pi), receiver (virtual, physical ESP32) and output (legacy LED,
   direct ERM, dual PCA9685). Unsupported combinations are refused with the reason. Save, load and **Activate**;
   the status shows requested, applied and verified values separately. Ten ready-made
   [example configurations](examples/hardware/) cover the desktop, constrained CM4/CM5/Pi Zero budgets, the PCA9685
   model and the physical bench.
5. **Performance lab** — run experiments on the real integrated session (or constrained in Docker), compare, export
   CSV/JSON, inspect failed or incomplete runs. Results stay local in `results/` (gitignored).

Execution modes (compute × receiver): A desktop/virtual, B Docker/virtual, C desktop/physical ESP32, D Docker/physical
ESP32 (via a host bridge), E physical Pi/virtual receiver on the desktop, F physical Pi/physical ESP32. See
[hardware-configuration.md §4](docs/hardware-configuration.md#4-execution-modes-and-combinations).

## Physical deployment preparation

[Bench checklist (stages A–G)](docs/bench-checklist.md) · [Raspberry Pi guide](docs/raspberry-pi.md) ·
[ESP32 guide](docs/esp32.md) · [safety and combinations](docs/physical-deployment.md).

## Safety and compatibility limits

- **Connecting never transmits.** Output is written only after an explicit **arm**. Motor-capable output on a physical
  port also needs the shutdown acknowledgement (exactly `true`): your statement, never an electrical verification.
- "Written" means the operating system accepted the bytes. V1 has **no acknowledgement**; only observation confirms
  output. Legacy state 0 is **not off**, and there is **no all-off packet**. Stopping the software does not stop the
  receiver: cut the power.
- Serial targets: device paths (and `spy://`) are physical; `loop://`/`socket://` are for software tests; other
  pySerial handlers are refused. `file:` captures accept regular files only.
- The legacy sketch targets a **classic ESP32**; it is not assumed to work on an ESP32-S3. No 24-patch firmware exists
  in this repository; the experimental24 receiver is virtual. This project never flashes a board.
- No electrical model (current, droop, back-EMF, heat). Original Pi Zero (ARMv6) support is unverified.
- The server binds to loopback only and has no network authentication.

## Documentation

| | |
|---|---|
| Start | [Setup](docs/setup.md) · [Release notes 0.9.0rc1](docs/release-0.9.0rc1.md) · [Release handoff](docs/phase-07-release-handoff.md) · [Developer guide](docs/developer-guide.md) |
| Hardware | [Hardware configuration](docs/hardware-configuration.md) · [Hardware profiles](docs/hardware-profiles.md) · [Physical deployment](docs/physical-deployment.md) · [Examples](examples/hardware/) |
| Runtime | [Integrated runtime](docs/integrated-runtime.md) · [Tactile components](docs/tactile-components.md) · [Native firmware host](docs/native-firmware-host.md) · [Virtual UART](docs/virtual-uart.md) · [Binary protocol](docs/binary-protocol.md) |
| Experiments | [Performance lab](docs/performance-lab.md) · [Docker](docs/docker.md) · [Container profiles](docs/container-profiles.md) |
| Design | [Architecture](docs/architecture.md) · [System contracts](docs/system-contracts.md) · [ADRs](docs/adr/) · [Limitations](docs/simulation-limitations.md) · [Technical debt](docs/technical-debt.md) |
| History | phase handoffs `docs/phase-*-handoff.md` (latest: [Phase 7 release](docs/phase-07-release-handoff.md)) |

Agent guidance: [AGENTS.md](AGENTS.md).

## Licence

Apache License 2.0 ([LICENSE](LICENSE)), the same licence as the MED-T repository. Code derived from
McMaster-MED-T/MEDT_SensorySubstitution keeps its upstream attribution: see [NOTICE](NOTICE) and
[PROVENANCE.md](PROVENANCE.md). The vendored firmware sketch is hash-pinned and unmodified.

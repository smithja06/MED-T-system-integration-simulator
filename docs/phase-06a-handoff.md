# Phase 6A handoff: configurable hardware architecture, hybrid execution and hardware output modeling

**Status:** implemented and validated by the implementer on 2026-12-05, for operational review.

> **Superseded in part by [Phase 6A.1](phase-06a1-handoff.md)**, which corrects five operational findings: the arming policy, atomic activation, experiment hardware resolution, PCA9685 timing and the deployment outcome. §5's arming statement now applies to every entry point.

- **Phase 6A is not independently approved.**
- **Phase 6B has not started.** Nothing was flashed.
- **Nothing was run on a physical Raspberry Pi, ESP32, PCA9685 or motor.**

All execution evidence below comes from four environments:

- the development desktop (x86-64, Windows 11, Python 3.14.2);
- Docker Desktop containers (amd64, with verified limits);
- a `python:3.11-slim` container;
- ARM64 **emulation** (QEMU).

Base: `489e48c` (Phase 5C). Commits:

| Commit | Change |
|---|---|
| `6428077` | profiles + PCA9685 model + output stage |
| `338b4d0` | transport, deploy runner, bridges, preflight |
| `f0d996d` | manager, API, provenance, launcher |
| `45f74e9` | frontend workspace |
| `f247ec5` | test environment pinning |
| `433057e` | bridge reconnect / runner peer wait |

The docs commit follows. ADR: [0016](adr/0016-configurable-hardware-and-transport-boundary.md). References:
[hardware-configuration.md](hardware-configuration.md) and [physical-deployment.md](physical-deployment.md).

## 1. What was built

| Deliverable | Where |
|---|---|
| Module registry (Zero/Zero W, Zero 2 W, CM4 1/2/4/8 GB, CM5 2/4/8/16 GB, custom) with official sources, presets and validation | `hardware/profiles.py` |
| Nominal / requested / actual separation; 75 % illustrative app budget; enforcement text per compute mode | `HardwareConfig.describe()`, `HardwareManager.status()` |
| OpenCV threads in Mode A (TD-31): automatic or explicit, applied at an idle boundary, recorded requested/applied | `HardwareManager.activate` |
| Compute × receiver combinations A–F with honest statuses | `HardwareManager.capabilities` |
| V1 transport (pyserial serial, TCP, TCP listener, file, null): connect / arm / disarm / disconnect, exclusive ownership, bounded queue and write timeout, verbatim bytes, patch-count refusal | `hardware/transport.py` |
| Mode A physical mirror: the comms runtime's `packet_tap` feeds the armed transport | `comms/runtime.py`, `HardwareManager.connect` |
| Headless real-time deployment runner (Mode B workload + 20 Hz latest-valid scheduler; synthetic / video / webcam) | `hardware/deploy.py` |
| Host bridges: TCP → serial (verbatim), TCP or capture → existing receivers (replay labelled) | `hardware/bridge.py` |
| Pi preflight (device, architecture class, dependencies, serial devices, cameras, config comparison, real smoke run) | `hardware/preflight.py` |
| Virtual PCA9685 + I²C bus (NXP datasheet semantics), dual-controller mapping, fault injection, failure policy | `hardware/pca9685.py` |
| Output stage: tactile edges → PCA writes; effective duty → the existing ERM model | `hardware/output.py`, `integration.py` (`output`, default `direct_erm`) |
| API (token-protected writes), saved configurations | `api.py` `/api/hardware/*` |
| Experiment provenance, comparison conditions/warnings, CSV columns | `perf/experiments.py` |
| Launcher `--hardware-config` (embedded / simulator / deploy) and the `deployment_runner` workload (loopback-only publish) | `scripts/medt_container.py`, `perf/container.py` |
| Hardware workspace (sections A–G) | `frontend/src/workspaces/HardwareWorkspace.tsx` |
| Pi dependency file (minimum versions) | `requirements-pi.txt`; `pyserial==3.5` pinned in `requirements.txt` / `constraints.txt` |

The following are **unchanged**:

- Canny / DIS;
- the classification strategies;
- configuration-cache semantics;
- V1 encoding;
- the virtual receivers;
- the vendored sketch;
- the terminal-outcome policy;
- all defaults (`output` defaults to `direct_erm`).

## 2. Tests (real results)

| Suite | Result |
|---|---|
| Backend, full (Windows, Python 3.14.2), before the last fix commit | **1664 passed, 13 skipped** |
| `test_hardware_phase6a.py` after `433057e` (Windows) | **51 passed, 1 skipped** (the POSIX pseudo-terminal test) |
| Linux (`medt-sim:6a-test`, built at `f247ec5`): `test_hardware_phase6a.py` + `test_integration_phase4b.py` | **70 passed, 0 skipped** (pseudo-terminal serial test included) |
| Linux, full suite in the image built mistakenly from the test stage (see §6) | 1664 passed, 2 failed: environment-dependent provenance assertions, fixed in `f247ec5` |
| Frontend: `tsc -b`, `vite build` | pass |
| Vitest | **86 passed** (80 existing + 6 hardware; fixtures are real backend responses) |
| Chromium (`e2e/hardware.spec.ts`, real backend) | **2 passed** |

Mocked and test endpoints are labelled. pyserial `loop://` and `socket://` are reported as `physical: false`. None of
these tests is a physical hardware test.

## 3. Virtual validation (real integrated sessions through the API)

Each preset was activated and an integrated session started (synthetic `translating_object`), using this scratch
script: `.../scratchpad/6a/matrix.py`.

| Preset | Output | Tactile profile | Motor applications in about 1 s | PCA9685 |
|---|---|---|---|---|
| `pi_zero_512` | legacy LED | legacy16 (native firmware host) | 25 | — |
| `pi_zero_2_w_512`, `cm4_1gb`, `cm4_2gb`, `cm5_2gb`, `custom_example` | direct ERM | experimental24 | 24–27 | — |
| the same five | dual PCA9685 | experimental24 | 24–26 | both `ready`; 41–45 I²C transactions; effective carrier 1017.253 Hz (requested 1000) |

The presets keep OpenCV threads on automatic; this desktop applied 24. Fault controls (controller missing, OE,
injected failure, recover) were exercised:

- in `test_integrated_dual_pca9685_output_and_fault_controls`;
- in the Chromium spec, which includes screenshots.

## 4. Docker (real, `medt-sim:6a`, amd64; limits requested = Docker = kernel for every run)

| Run | Config | Verified limits | OpenCV threads | Throughput (desktop container) |
|---|---|---|---|---|
| embedded, throughput, 600 frames | CM4 1 GB (`001cc2015427e9c8`) | 4 CPU / 768 MiB / no swap | auto (4) | 270.4 FPS |
| embedded | CM5 2 GB (`a345b367eb5af09f`) | 4 CPU / 1536 MiB | auto (4) | 267.6 FPS |
| embedded | Zero-like: Zero 2 W, 1 CPU / 384 MiB / 1 thread (`b4e38a231e65c180`) | 1 CPU / 384 MiB | 1 | 244.8 FPS |
| Mode A simulator, 10 s | CM4 2 GB, dual PCA9685, 2 threads (`6ccac125e5c76f79`) | 4 CPU / 1536 MiB | requested 2, applied 2 | completed; `execution_class: container`; integration output `dual_pca9685` |
| deployment runner → host bridge → `socket://` → native legacy firmware (combination D, no hardware) | CM4 1 GB legacy LED | 4 CPU / 768 MiB | auto | 400 packets / 6000 B written; bridge forwarded 6000 B verbatim (1 proxy reconnect); **400 accepted, 0 rejected**; published `127.0.0.1:9750` only |

- CM4 and CM5 give the same container throughput because both are a 4-CPU quota on the same x86 host. **A quota is
  not ARM speed**, and none of these figures is Raspberry Pi performance.
- Records are in `results/constrained/` (gitignored).
- After the runs there were no containers, no listeners on the bench ports and no native host processes.

**ARM64 (emulated, `medt-sim:6a-arm64`):**

- preflight `--smoke`: ready, OpenCV 5.1.0, pyserial 3.5, 8/8 packets valid;
- deploy to a capture file: 97 packets;
- bridge replay through the aarch64 native legacy firmware: 97 accepted, 0 rejected;
- loopback serial send-test: 3 written.

Emulated timing (76 ms per frame) is meaningless as performance.

**Python 3.11** (`python:3.11-slim`, `requirements-pi.txt` only, no FastAPI; Bookworm's Python version):

- preflight ready;
- deploy, bridge and send-test work.

## 5. Safety and evidence (as implemented)

- **Arming.** Connect never transmits; only an armed transport writes. Arming a motor output needs the explicit
  verified-shutdown acknowledgement, from the API, the UI checkbox or `--i-have-verified-output-shutdown`.
- **Busy state.** The configuration is immutable while a transport is connected or any session is busy.
- **Evidence stops at `written`.** For a physical receiver, received, accepted and applied are unavailable, never
  inferred.
- **Patch counts.** 24-patch frames are refused for a 16-patch receiver.
- **Receiver state.** Legacy state 0 is not off, and there is no all-off packet. Disconnecting may not stop
  actuation. The UI, the CLI output and the docs all say so.
- **Docker control.** The application runs no Docker or shell command. The launcher command strings are shown for the
  user to run.

## 6. Deviations and issues found

1. **Wrong image target (fixed in the docs).** `docker build` without `--target runtime` builds the *test* stage,
   because the Dockerfile's last stage is `test`. Explicit-command workloads still ran, but the complete-simulator run
   executed pytest instead. The build command in `docs/docker.md` and the Phase 5C handoff now say `--target runtime`.
   The three embedded records and the simulator record from that image were deleted (not valid runs) and rerun on the
   runtime image.
2. **Docker Desktop port proxy (fixed in `433057e`).** The proxy accepts before the container listens. The bridge now
   reconnects if the peer closes before sending anything, and a listening runner waits for its peer before the
   workload starts (`--wait-peer-s`).
3. **Environment-dependent tests (fixed in `f247ec5`).** Inside the test image, `MEDT_SIM_CONTAINER=1` correctly
   classifies the process as a container. The tests now pin it.

## 7. Open debt and limits

- **TD-31: resolved**, then reopened by the review and closed again in Phase 6A.1 ([phase-06a1-handoff.md](phase-06a1-handoff.md)): activation was not atomic with respect to integrated Start.
- **TD-25: partially addressed.** Live container → bench receiver now goes over the transport; the integrated session
  is still not fed from a container.
- **New debt:**
  - TD-32: the Phase 5C direct-Python unhashable `int`-subclass behaviour, reproduced and non-blocking;
  - TD-33: nothing physical has been verified;
  - TD-34: ARMv6 is unknown;
  - TD-35: there is no 24-patch firmware;
  - TD-36: limits of the PCA9685 model;
  - TD-37: there is no electrical model.
- **Kept:** TD-28 and TD-29.

## 8. Next steps (bench, 7–8 December)

Follow [physical-deployment.md](physical-deployment.md), "First test sequence", starting with LEDs only and the motor
supply disconnected. Record what you observe on the device as *confirmed*, and the deploy runner's figures on the Pi
as *physical device* measurements.

## 9. Reproduction

```sh
docker build --target runtime -t medt-sim:6a --build-arg MEDT_SIM_COMMIT=$(git rev-parse --short HEAD) .
python scripts/medt_container.py embedded --image medt-sim:6a --hardware-config cm4_1gb.json --mode throughput \
  --scene global_translation --warmup-frames 30 --measure-frames 600
python scripts/medt_container.py simulator --image medt-sim:6a --hardware-config cm4_2gb_pca.json --measure-s 10
# combination D without hardware (three terminals):
python -m medt_sim.hardware.bridge receiver --listen 127.0.0.1:9761 --profile legacy16
python scripts/medt_container.py deploy --image medt-sim:6a --hardware-config cm4_1gb_legacy.json --port 9750 --duration-s 20 --arm
python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 --serial socket://127.0.0.1:9761 --profile legacy16 --arm
```

Configuration files come from the Hardware workspace (*Save draft*, stored in `results/hardware/`) or from
`profiles.preset(...)`. Set `PYTHONPATH=backend` for the module commands.

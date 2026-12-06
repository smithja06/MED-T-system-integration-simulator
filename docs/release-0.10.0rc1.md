# Release candidate 0.10.0rc1

| | |
|---|---|
| Version | **0.10.0rc1** (Python / PEP 440); **0.10.0-rc.1** (frontend package, semver) |
| Status | software release **candidate** (GitHub pre-release `v0.10.0rc1`) |
| Nature | engineering development and testing platform. **Not a clinical or medical device. Not validated on physical hardware.** |
| Previous | [0.9.0rc1](release-0.9.0rc1.md) |
| Date | 2026-12-06 |

Everything in 0.9.0rc1 still applies (supported environments, dependencies, native build, platform limitations).
This file lists what changed. Details: [phase-08-handoff.md](phase-08-handoff.md), [ADR-0017](adr/0017-ui-launched-constrained-runs.md).

## New

- **Start constrained runs from the dashboard** (Performance lab → Constrained runs → Start a run). Off unless the
  server is started with `--allow-container-launch` (`run_windows.ps1 -AllowContainerLaunch`,
  `run_linux.sh --allow-container-launch`).
  - Run on **a board** (Docker container with that board's core count and memory budget), **a resource profile**,
    or **this computer** (no Docker needed, no limits).
  - A summary sentence states exactly what will run before you press Run.
  - Live progress, verified limits, container CPU and memory; Cancel stops and removes the container.
  - Your other sessions are locked while a run is active.
- **Review a run frame by frame.** Every frame is recorded for the first 10 minutes. The viewer shows:
  - timelines of processing time, CPU and memory, with the external container samples;
  - step, play, jump to the slowest frame or a superseded frame;
  - the input frame rebuilt on the host with the patch overlay, marked **verified** only when it matches the frame
    the run processed;
  - stage timings, CPU, memory, the nearest external sample (never interpolated), patch values and packet bytes.
- **Every board size as a ready-made Docker example** (`examples/hardware/`):

  | Board | Examples |
  |---|---|
  | CM4 | 1 GB (`03`), 2 GB (`04`), 4 GB (`11`), 8 GB (`12`) |
  | CM5 | 2 GB (`05`), 4 GB (`13`), 8 GB (`14`), 16 GB (`15`; needs a Docker VM with more than 12 GiB) |
  | Pi Zero / Zero W | `06` (1 CPU, 384 MiB, 1 OpenCV thread) |
  | Pi Zero 2 W | `16` (4 CPUs, 384 MiB) |

  Budgets are 75 % of the nominal RAM unless a file sets one. A CPU quota copies the core count, **never** the speed
  of the ARM cores: container figures are never Raspberry Pi performance.

## Fixed

- Clipped dropdown text in the configuration panel (Resize, DIS preset), the Integrated pipeline form and the
  Experiments form. `e2e/layout.spec.ts` now checks every workspace for clipped or off-screen text at 1024 and
  1440 px.
- A local run (`medt_container.py embedded --local`) no longer needs the Docker command-line tool.
- Launcher values that look like numbers (a video named `2024clip.avi`) stay text.
- The Board dropdown never drops a board. With a server started before an upgrade it was empty; it now lists every
  board and asks you to restart the server to see the limits.
- "view frames" opens the frame viewer directly under *Start a run*, above the list of previous runs, and the list's
  Compare / Export / Import bar no longer floats over the viewer.
- Delete previous runs (confirmed in place; removes the run's record and frames). A footer with Compare, Export CSV
  and Delete appears at the bottom of the screen when the list's toolbar has scrolled away.
- Saved frames are kept across server restarts and sessions (each run's `frames.jsonl.gz` stays in its folder under
  `results/constrained/`); a run is offered "view frames" only while that file exists.

## Validation

- Windows 11 native with Docker Desktop 29.10.1, by the developer:
  - every new example run from the dashboard route as a real Docker run, with limits verified (requested = Docker =
    kernel), frames recorded and a rebuilt frame verified;
  - the CM5 2 GB and CM4 budget runs from the browser (progress, cancel, frame review).
- Test suites on Windows 11: backend 1789 passed, 19 skipped (platform skips); vitest 91 passed; Playwright
  (Chromium, real backend) 38 passed.
- macOS (GitHub Apple Silicon runner, `.github/workflows/macos.yml`): backend 1777 passed, vitest 91, Playwright 38.
  The machine-timing tests are informational there (TD-06).

## Open items

TD-42 to TD-45 in [technical-debt.md](technical-debt.md): coarse per-frame process CPU on Windows; a rebuilt video
frame from a container run is not yet checked; the cost of frame logging is not measured; external samples are aligned
through the container's clocks.

## What is not claimed

No physical Raspberry Pi, ESP32, LED or motor run. No performance figure for any Pi. No clinical suitability.

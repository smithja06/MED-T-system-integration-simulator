# Handoff: constrained runs from the dashboard, with frame-by-frame review (ADR-0017)

Follows `phase-07-release-handoff.md` (0.9.0rc1). Released as **0.10.0rc1** ([release notes](release-0.10.0rc1.md)); follow-ups in **0.10.0rc2** ([release notes](release-0.10.0rc2.md)).

## What was asked

- Start constrained runs from the Performance lab, the embedded workload only (the CM4/CM5-intended computation).
- Save each run and review it frame by frame, with CPU and memory recorded often enough to associate with the
  nearest frame. Frames are re-rendered on the host after the run instead of being stored.
- Cap long runs: keep every frame for the first 10 minutes and the summary beyond that.

## What was built

| Part | Where | Notes |
|---|---|---|
| Decision record | `docs/adr/0017-ui-launched-constrained-runs.md` | amends one ADR-0015 constraint (no launch API) |
| Launch manager | `backend/medt_sim/perf/launch.py` | `LaunchSpec` validation, argument list, ownership, progress, cancel, shutdown |
| Launcher protocol | `scripts/medt_container.py` (`--progress-json`, `--control-stdin`, `--out-root`), `perf/container.py` | `MEDT_PROGRESS {json}` lines; `cancel` or end of input on stdin cancels |
| Per-frame record | `backend/medt_sim/perf/framelog.py`, `perf/embedded.py` (`frame_log`, `frame_log_max_s`) | `frames.jsonl.gz` next to `result.json` |
| Reading and re-rendering | `backend/medt_sim/perf/frames.py` | series, windowed CPU, nearest sample, fingerprint verification |
| API | `backend/medt_sim/api.py` | launch routes and frames routes (see `performance-lab.md` §11) |
| Server flag | `backend/medt_sim/__main__.py` | `--allow-container-launch` / `MEDT_SIM_ALLOW_CONTAINER_LAUNCH=1`; refused with `--container` |
| Run scripts | `scripts/run_windows.ps1 -AllowContainerLaunch`, `scripts/run_linux.sh --allow-container-launch` | |
| Image label | `Dockerfile` (`medt-sim.frame-log="1"`) | the preflight refuses older images; rebuild them |
| UI | `frontend/src/workspaces/ConstrainedLaunch.tsx`, `FrameViewer.tsx`, `ConstrainedRuns.tsx` | inside the Constrained runs card |

## Rules (keep these)

- The simulator never talks to Docker. It starts `scripts/medt_container.py embedded` with an argument list built from
  a validated `LaunchSpec` (no shell, every option in `--opt=value` form). No Docker socket in any container; no other
  Docker or container route.
- Off unless the operator enables it; always refused inside a container; token required; one run at a time.
- A run holds experiment ownership from admission until the launcher exits. Standalone and integrated sessions,
  Laboratory experiments and hardware activation are refused meanwhile, and a launch is refused while any of them runs.
- The run's saved result and outcome come from the launcher exactly as for a terminal run (ADR-0015, 5B.1-5B.3). If the
  launcher exits without a finished event the UI shows `launcher_failed` with the last stderr lines.
- Per-frame lines are dropped (and counted) when the writer queue is full; processing never waits for the log. After
  `frame_log_max_s` (600 s) frames are counted, not logged.
- A rebuilt frame is shown as **verified** only when its fingerprint matches the recorded one; otherwise NOT verified
  (or unavailable, with the reason). External samples are associated with the nearest frame and never interpolated.
- Every figure is a desktop or container measurement, never CM4 or CM5 performance.

## Per-frame record

`frames.jsonl.gz` (schema `medt-sim/frame-log/1`): a header (spec, input identity, grid, usage sources, clocks), one
line per frame, and an end line with the counts.

- Completed frames (`k: "f"`) carry the frame id, source index and time, the measured flag, the stage timings, the
  input fingerprint, the per-patch values, the packet bytes and the usage at completion: process CPU time and RSS,
  and inside a container the cgroup `usage_usec` and `memory.current`.
- Superseded frames (`k: "s"`, real-time mode) carry the frame's identity only.

About 0.35 KiB per frame compressed (a 10-minute run at 30 fps is about 6 MiB).

The viewer reports CPU two ways, both counter differences: over the 250 ms ending at the frame, and since the previous
frame. On Windows the process CPU counter is coarse (TD-42), so the 250 ms figure is the one to read for local runs.

## End-to-end evidence (Windows 11, Docker Desktop 29.10.1)

Each part was tested end to end as it was built.

1. **Launch manager (API, real launcher, local runs).**
   - Refusals: 403 without the token; 422 for a bad name or a video outside the media folder; 409 while a vision
     session runs; 409 for a second launch.
   - During a run, integrated and standalone starts were refused (409 `experiment_active`).
   - Progress phases arrived and the frame counts rose. The run completed and was listed with its `frames.jsonl.gz`;
     the engines were released afterwards.
   - Cancel took 3.6 s and the result was `cancelled`. A cancel while idle got 409, and an integrated start worked
     after the cancel.
2. **Frame API.**
   - Logged lines = 180, the same as the file. Measured lines = 150, the same as the result's completed count.
     Nothing was dropped.
   - CPU and RSS were present on every frame.
   - Rebuilt images were verified (including a backwards seek); a tampered fingerprint gave `mismatch`.
   - A video named `2024clip.avi` verified forwards, backwards and on repeat. Changing the file gave 409 with the
     SHA-256 reason. This also fixed a launcher bug: names starting with digits were parsed as numbers.
3. **UI (Chromium).**
   - Live progress, Run disabled while running, completion, cancel.
   - The viewer opened with a verified image and 24 overlay cells.
   - On frame 4, the frame id, total time, packet bytes, patch 5 row and overlay patch 5 matched the API.
   - Play, slowest frame, timeline click-to-seek and arrow keys worked.
   - No horizontal page overflow and no console errors.
   - This found and fixed a crash on frames where a patch had no category yet.
4. **Real Docker runs from the UI** (image rebuilt with the label).
   - **CM5 2 GB example:** limits verified (4 CPU, 1536 MiB requested = Docker = kernel); 660 frames, all verified
     when rebuilt on the Windows host.
     - Per-frame container cgroup usage was present on every frame. There were 89 external samples, a median 0.259 s
       apart.
     - At frame 397 the nearest sample was 84 ms away. Its memory (53.38 MiB) equalled the frame's own cgroup
       reading, and its CPU (0.38 cores) was close to the frame's 250 ms figure (0.36).
   - **CM4 budget:** limits verified (4 CPU, 768 MiB). Cancelled from the UI while measuring: `cancelled` in 1.9 s,
     no container left behind, and the run's 107 frames were viewable.
5. **Regression (Windows):** backend 1785 passed, 19 skipped (platform skips, unchanged); vitest 89 passed;
   Playwright 36 passed. The macOS workflow runs on push.

## Tests added

- `backend/tests/test_perf_adr0017.py` (16 tests, no Docker):
  - the frame log against the result; the cap; superseded lines; queue overflow;
  - series, windowed CPU and the nearest sample on a synthetic record;
  - verified, mismatch and unavailable re-renders, including a changed video;
  - `LaunchSpec` validation; the argument list; `_spec_value`;
  - the launch manager driven by a fake launcher: ownership held and released, busy, cancel, completed, crashed;
  - disabled by default and inside a container; the frames API.
- `frontend/src/launch.test.tsx`: the disabled notice; the request body per target; live progress; the viewer's
  values, nearest sample, verification badge, a missing category, stepping and the slowest frame.
- `frontend/e2e/launch.spec.ts` (real backend; local runs, so CI needs no Docker): start, follow, refused standalone
  start, cancel, and viewer values against the API. `playwright.config.ts` enables launching for its server.

## Follow-up in 0.10.0rc1: every board, and no clipped text

- Shipped Docker examples now cover every CM4 (1/2/4/8 GB) and CM5 (2/4/8/16 GB) RAM size, the Pi Zero budget and
  the Pi Zero 2 W (`examples/hardware/11-16` are new). `perf/launch.py hardware_options` reads each file with
  `HardwareConfig` and returns the board, RAM, the limits the launcher will enforce and the receiver, examples first
  by board and RAM, then the user's saved configurations.
- The launch panel has three steps (Where, Input, Duration). The board dropdown is grouped by family and every option
  shows its limits. The run name follows the choice until the user types one. A summary sentence states what will
  run. The Docker check warns when a board's budget exceeds the Docker VM's memory.
- Each new example (and a saved configuration) was run through the launch route as a real Docker run on Windows: all
  completed with limits verified (CM4 4/8 GB and CM5 4/8 GB at 3072/6144 MiB, CM5 16 GB at 12288 MiB, Pi Zero 2 W
  at 4 CPUs/384 MiB with the legacy16 receiver), about 150 frames each with external samples, and a verified rebuilt
  frame.
- Clipped dropdown text existed before this work in the configuration panel (Resize, DIS preset), the Integrated
  pipeline form and the Experiments form; all fixed. `e2e/layout.spec.ts` checks every workspace and every launch
  state at 1024 and 1440 px for page scrolling, off-screen text, clipped text and dropdowns or inputs too narrow for
  their text. It was checked to fail on the old configuration-panel layout.

## Open items

- TD-42: per-frame process CPU is coarse on Windows.
- TD-43: a rebuilt video frame can differ from the processed one; it is detected, not prevented.
- TD-44: the cost of frame logging has not been measured separately.
- TD-45: external samples are aligned through the container's clocks.
- Not done: Mode A, deploy, endurance and limit checks remain terminal-only (ADR-0017 decision 3). A webcam cannot be
  re-rendered, so it is not offered.

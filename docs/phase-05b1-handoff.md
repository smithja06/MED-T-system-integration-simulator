# Phase 5B.1 handoff: container experiment integrity

**Status:** implemented and validated by the implementer, 2026-12-04, for independent (Codex) verification. **Phase 5B
is not independently approved; Phase 5C was not started.** No figure here is physical Raspberry Pi CM4 performance.

Reviewed checkpoint `3b52a18`; started from `d1a5d0d` (documentation only after the checkpoint, preserved). Scope: the
three operational blockers from the independent Phase 5B review, plus documentation corrections. Components that
passed review (TD-13, Linux execution, both receivers, resource enforcement, Mode B correctness, ARM64 emulated
compatibility, container security, Laboratory workflows) were not reopened.

## 1. Root causes

| Blocker | Root cause |
|---|---|
| Mode A failure became `cancelled` | On a launcher cancel, `_drive_simulator` posted the lab's Cancel and returned immediately with no result; the record never looked for the result the lab then saved (`sim/<id>.json`), and `classify` reported "no workload result". It also mapped a saved `completed` to `cancelled` when a cancel had been requested |
| Mode B real-time duration | `run_realtime` set `elapsed_s = spec.measure_s` regardless of how the run ended, and never checked `max_duration_s` |
| Verification at later result paths | Verification against the workload's own reading happened only when the first read was missing, and its outcome only added a flag: the status still came from the workload. The panel showed requested limits as the run's limits |
| Found during validation: Docker named-pipe race | The monitor thread and the controller opened the Engine API pipe at the same time; Windows named pipes then fail the second open (`OSError 22`), losing the run as a controller error. Seen when the first kernel read returns at once |

## 2. Changes

**Mode A / outcome (`perf/container.py`).**
- After a launcher cancel or deadline, the launcher posts the lab's Cancel and waits up to 30 s (`RESULT_WAIT_S`) for
  the lab's saved result over HTTP. If that fails, it reads the lab's own result file after the container stops.
- `classify` is result-first: a saved `failed`/`incomplete`/`completed` is kept whatever the launcher requested. Only
  a result that acknowledged the cancel is `cancelled`, and a deadline stop recorded as cancelled is `incomplete`. The
  Phase 5A failure-classification policy (in the lab) is untouched.
- Records add `workload_status` (inner), `launcher` (`requested_stop`, `cancel_requested`) and
  `workload_result_retrieval` (what was checked, the method, or an explicit note that no result was available).
- Unexpected exit and OOM classification are unchanged.
- Docker named-pipe requests are serialized per client, with a bounded open retry (`PIPE_OPEN_ATTEMPTS`).

**Mode B real time (`perf/embedded.py`).**
- The window is [start + `warmup_s`, min(scheduled end, actual monotonic end)].
- Rates divide by the actual interval. `requested_measure_s`, `elapsed_s`, `end` (`window_end`, `cancelled`,
  `input_ended`, `max_duration`, `error`), `run_elapsed_s` and `measurement_started` are recorded.
- `max_duration_s` is enforced in both modes. It covers warm-up plus measurement from the moment the input is open;
  reaching it is `incomplete`, with the partial window kept.
- Process CPU uses its own reading interval (`cpu.interval_s`). Captures after the end are not counted as offered.
- Source timestamps for optical flow and the vision and classification algorithms are unchanged.

**Verification (`perf/container.py`, `perf/constrained.py`).** `verify_observations` applies one policy to every
reading:
- the readings are the controller's start and end reads and the workload's `cgroup_start` / `cgroup_end`, each checked
  against Docker's configuration at that time (`docker_configured_end` is new);
- a reading is usable only if `cpu.max` and `memory.max` were readable;
- the states are `verified`, `mismatch` (any reading disagrees → `resource_limits_not_applied`, with the workload
  outcome kept for diagnosis) and `unavailable` (a completed workload becomes `incomplete`);
- an unusable first reading defers the decision instead of refusing the run.

Laboratory rows separate `requested_*`, `docker_*` and `kernel_*` limits, with `verification_state` and
`valid_constrained_trial`. Comparisons warn about mismatched or unverified runs and list them in `diagnostic_only`.
The CSV carries all of these fields. Records written before 5B.1 get a state derived from their checks.

**Frontend (`ConstrainedRuns.tsx`).**
- A "Resource limits" table shows Requested / Docker configured / Kernel observed. The kernel row says "Effective
  (kernel, verified)" only when verified, and "(MISMATCH)" or "unavailable (no kernel reading)" otherwise.
- The table shows MISMATCH / NOT verified, plus a "diagnostic" pill. Comparisons mark diagnostic-only runs. The
  profile text says "requested".

## 3. Before and after (real Docker, same script and scenarios)

Script: a scratch `validate_5b1.py`, kept out of the repository. It ran the "before" pass on the reviewed `3b52a18`
code (image `medt-sim:5b-before`, built from that checkout) and the "after" pass on the fixed code (image
`medt-sim:5b1`). Mode A ran under `cm4_ceiling` with legacy16 through the real Linux native firmware host. Mode B
ran under `cm4_budget`. Verification runs requested `severe` (1 CPU, 256 MiB). Where noted, Docker was really changed
to 2 CPU / 512 MiB with `docker update` immediately after `docker run`. An "initially unavailable" read was simulated
by making the controller's first read return nothing, as in the review reproducer.

| Scenario | Before (`3b52a18`) | After |
|---|---|---|
| A1 native host killed in warm-up, then launcher cancel | `cancelled`, "before the workload wrote a result", no result | `failed`, native EOF diagnostic, inner `cancellation.failure_preserved = true`, `acknowledged = true` |
| A2 native host killed, no cancel | `failed` (EOF) | `failed` (EOF), unchanged |
| A3 healthy cancel | `cancelled`, no result kept | `cancelled`, the lab's result kept ("cancelled during warm-up") |
| A4 normal completion | `completed` | `completed` |
| A5 container SIGKILLed, no result | `unexpected_exit` (137, no OOM) | `unexpected_exit` (137, no OOM), unchanged |
| B1 real time, 3 s | `completed`, 3.0 s | `completed`, 3.0 s (daemon markers 2.993 s), 30.0 FPS |
| B2 real time 12 s, cancelled ~1.2 s after the host saw measure start | `cancelled`, **12.0 s**, 4.25 FPS (markers 1.667 s) | `cancelled`, **1.509 s**, 30.48 FPS (markers 1.502 s), CPU interval 1.502 s |
| B3 finite video (24 frames at 20 fps), 2 s window | `incomplete`, **2.0 s**, 12.0 FPS (markers 1.159 s) | `incomplete`, `input_ended`, **1.158 s**, 20.72 FPS (markers 1.158 s) |
| B4 real time, `max_duration_s` 0.05 | **`completed`**, 1.0 s | **`incomplete`**, `max_duration`, 0.050 s (markers 0.050 s) |
| B5 throughput 300 frames | `completed`, 155.5 FPS | `completed`, 153.1 FPS (CPU interval = window) |
| V1 matching | `completed` | `completed`, `verified` |
| V2 mismatch at the initial check | `resource_limits_not_applied` | `resource_limits_not_applied` (`controller_start`), requested / docker / kernel shown |
| V3 mismatch only in the workload's readings | lost (pipe race); the review's run: **`completed` + `limits_unverified`** | **`resource_limits_not_applied`** (`workload_start`), workload `completed` kept for diagnosis |
| V4 initially unavailable, later matching | lost (pipe race) | `completed`, `verified` (`workload_start`) |
| V5 unavailable everywhere (cgroup hidden by a tmpfs) | lost (pipe race) | **`incomplete`**, "limits could not be verified", `limits_unverified` |
| Leftover experiment containers | 0 | 0 |

Notes:
- The independent clock for Mode B is the Docker daemon's timestamps of the workload's `MEDT_PHASE` markers.
- In B2, the host's own 1.2 s is measured from when it *saw* the start marker (log polling), so it lags the true
  start.
- In B4, 2 frames in 0.05 s gives 39.8 FPS: the rate is correct for the window, but the run is `incomplete` and the
  window is too short to be meaningful.
- The V3 "before" outcome from the review (`completed` with `limits_unverified`) was reproduced by Codex. My "before"
  pass lost V3–V5 to the named-pipe race described in §1, which the review's slow first read had avoided.

## 4. Representative constrained benchmark after the fix

Both runs: `scripts/medt_container.py`, image at `8e92f82` (`-dirty` = docs only), `cm4_budget`, `global_translation`.
Requested, Docker and kernel limits were 4 CPU / 768 MiB, and all three readings were verified.

| Mode | Window | Result | CPU | Memory | Threads |
|---|---|---|---|---|---|
| Throughput, 1,500 frames | 11.095 s (markers 11.095 s) | 135.2 FPS, total p50 7.05 ms | 1.65 CPU equivalents | 52.6 MiB peak | OpenCV 4 |
| Real time, 10 s | 10.0 s (markers 9.992 s) | 30.0 FPS, p50 8.40 ms | 0.44 CPU equivalents | 52.1 MiB peak | |

The throughput figure is about 10 % below the Phase 5B matrix (about 151 FPS). This is a single run made right after
image builds and test suites. No conclusion is drawn.

## 5. Validation

| Suite | Result |
|---|---|
| New `test_perf_phase5b1.py` (outcome, verification, fake-Docker launcher, real-time window, named pipe) | 20 passed |
| Perf, API and integration (`test_perf_phase5a*`, `5a_closure`, `5a1`, `5a2`, `5b`, `5b1`, `test_api`, `test_integration_phase4b*`) | 168 passed, 1 skipped |
| Frontend | `tsc -b` clean; Vitest 79/79; `vite build` OK |
| Chromium | `constrained.spec.ts` (new: requested / Docker / kernel display, mismatch, unverified, comparison, CSV), `performance.spec.ts`, `integrated.spec.ts`: 8/8. `constrained.spec.ts` was also run against the real after-run records (`MEDT_SIM_E2E_CONSTRAINED_DIR`): passed, with nothing imported |
| Real Docker | §3 (15 scenarios before and after) and §4 |
| Cleanup | 0 containers, no extra Docker networks, no listeners on experiment or e2e ports, no native host / QEMU / medt_sim processes |

Not repeated, as the brief directed: the full backend suite, the 34-run matrix, the TD-13 endurance investigation and
the ARM64 audit.

## 6. Documentation corrections

- `phase-05b-handoff.md` §7:
  - the scene was `global_translation`, not `translating_object`;
  - throughput runs measured 300–1,500 frames, by group;
  - OpenCV's default threads followed the quota (24 / 4 / 2 / 1);
  - external monitoring is not free.
- §10 records that the independent review reported the timing-sensitive ARM64 tests passing with review-only timing
  allowances. No review artifact with counts was available to me, and production IPC timeouts are unchanged.
- `container-profiles.md`:
  - the OpenCV threading default;
  - the system-wide monitoring cost;
  - the one-policy verification table;
  - the authoritative-result and outcome rules.
- `performance-lab.md` §11: the actual-interval real-time rates, `max_duration_s` scope and the limits display.
- `technical-debt.md`:
  - TD-20: external monitoring cost clarified;
  - TD-26: the premise is corrected (the default follows the quota); the item stays deferred to Phase 5C.
- `AGENTS.md`, `CLAUDE.md`: the 5B.1 rules and this handoff pointer.

## 7. Deferred

TD-25 (live split-process integration), TD-26 (OpenCV threading policy, Phase 5C) and TD-27 (native ARM64
validation) remain deferred, as do previously accepted unrelated items. TD-13 stays closed. No new threading policy,
algorithms, orchestration or PCA9685 modelling was added.

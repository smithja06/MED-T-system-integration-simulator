# Phase 6A.1 handoff: operational remediation of five review findings

**Status:** implemented and validated by the implementer on 2026-12-05, for an independent review of these five
findings only.

- **Not independently approved.** Phase 6A is not approved either.
- **Phase 6B has not started.** Nothing was flashed.
- **Nothing was run on a physical Raspberry Pi, ESP32, PCA9685 or motor.** "Physical endpoint" below means a POSIX
  pseudo-terminal (Linux container) or a recording sink classified as physical (Windows tests).

Base: `2d2e9c1` (Phase 6A docs). Commits:

| Commit | Finding | Change |
|---|---|---|
| `24aa1fc` | A | one physical-output admission policy (`transport.arm_admission`) |
| `671ef1e` | B | atomic activation under the operation gate (also: manager parts of A, C, D) |
| `902b655` | C | experiments use the activated hardware configuration; launcher reports refusals |
| `5042da5` | D | PCA9685 event timeline drives the ERM model |
| `3b5d8bc` | E | compute / transport / overall deployment outcome |
| `65d2ac8` | tests | `test_hardware_phase6a1.py` and updates to the 6A tests |

The docs commit follows. The commits are split by finding; the tests land in one commit, so only the final state was
tested.

## 1. Root causes

| Finding | Root cause |
|---|---|
| A | The motor acknowledgement was checked by each entry point separately: the API compared with `is False`, so `"false"`, `"true"` and `1` armed; send-test, the serial bridge and a profile-only deploy (`motors` was derived only from a saved configuration) armed with `--arm` alone. |
| B | `activate` checked idleness and then updated the integration configuration and the process-global thread count outside the coordinator's operation gate, so an integrated Start could run between the steps and the thread count changed under a running session. |
| C | `ExperimentSpec.profile` defaulted to `experimental24` and ignored the activated configuration, so a saved `legacy_led` configuration ran experimental24 / direct ERM while the record said `legacy_led`. |
| D | The output stage drove the motors from the chips' *latest* state at each pending write's STOP time, so a queued later write reached the motor at the earlier STOP; `disable_outputs` changed chip state with no transition, so the motor kept its input while diagnostics showed 0. |
| E | The deploy runner copied the workload's status to the top level, so an armed run that wrote nothing (no peer) was `completed` while exiting 1. |

## 2. What changed

- **A.** `arm_admission` resolves the output class:
  - first from the configured output profile;
  - otherwise from the transport's patch count: 16 → LED, 24 → motor-capable;
  - anything else is unknown.

  `PacketTransport.arm` applies it, so every entry point does too: the API, send-test, the deployment runner (which
  also checks before opening anything), and the serial bridge, for both forwarded and `--replay`ed frames. On a
  physical endpoint:
  - a motor-capable output needs exactly `True`;
  - an unknown output is refused;
  - LED output arms with `--arm`.

  The record is labelled a user acknowledgement, not an electrical verification. Details:
  [hardware-configuration.md](hardware-configuration.md) §11.
- **B.** `activate` runs entirely inside `IntegrationCoordinator.exclusive` (the operation gate). Lock order: gate →
  manager lock → coordinator lifecycle lock. It verifies profile, output, PCA9685 settings and
  `cv2.getNumThreads()`, and rolls everything back on failure. `busy_reason` relies on experiment ownership; reading
  the runner's status under the gate would have inverted the runner-lock → gate order. TD-31 is closed again.
- **C.** `ExperimentRunner.resolve_hardware` maps the activated output through the registry (`integration_output`).
  - Omitted fields are inherited; contradicting overrides are rejected (API 422).
  - Admission re-checks the configuration identity under the gate.
  - Records gain `applied_hardware`, read back after start; comparisons use the applied output.
  - The launcher now reports the simulator's refusal as `failed` with the reason. Before, a refused run was a bare
    `unexpected_exit`.
- **D.** `DualPca9685` queues writes, OE changes, the failure policy and recovery resets as timed events and records
  effective-output transitions. `PcaOutputStage` drives the existing ERM model from those transitions.
- **E.** The result has a `deployment` block with `compute`, `transport` and `overall` outcomes. The top-level status
  and the exit code follow `overall`, and the launcher's classification is unchanged and agrees.

## 3. Before / after reproduction

The script is `scratchpad/6a1/repro.py`, kept outside the repository. Linux image `medt-sim:6a-test`. "Before" is a
worktree at `2d2e9c1`; "after" is the working tree, mounted at `/app/backend`. Pseudo-terminals stand in for the
serial device.

| Check | Before (`2d2e9c1`) | After |
|---|---|---|
| A: send-test, 24-patch, `--arm` only | rc 0, **57 bytes** on the pty | rc 3, 0 bytes |
| A: profile-only deploy `experimental24 --arm` | rc 0, **361 bytes** | refused (exit 2), 0 bytes |
| A: serial bridge, 24-patch, `--arm` only | **76 bytes** | refused, 0 bytes |
| A: API `output_shutdown_verified` = `false` / `"false"` / `"true"` / `1` / `null` / `true` | 409 / **200** / **200** / **200** / 409 / 200 | 409 / 422 / 422 / 422 / 409 / 200. Only `true` writes (19 bytes = one V1 frame). |
| B: integrated Start while activation is paused mid-way | **completed during the pause**; threads changed under the running session | Start waits at the gate and then runs with the published configuration (threads 1) |
| C: saved `legacy_led`, run without an override | applied **experimental24 / direct_erm**; record said `legacy_led` | applied legacy16, grid 4x4, `applied_hardware.output_profile` legacy_led, consistent |
| D: queued writes 0.25 then 0.75 (100 kHz bus) | motor duty at the first STOP (10560 µs) **0.75** | 0.25, and 0.75 from the second STOP (11120 µs) |
| D: `disable_outputs` after a failed write | reported 0.0 but **motor input 0.5** | reported 0.0, motor input 0.0 |
| E: armed `tcp-listen`, no peer | exit 1, top status **completed** | exit 1, `failed`; deployment {compute completed, transport failed, overall failed}; reason `no_peer (written 0 of 20 sent)` |

In C, `applied.integration.output` still reads `direct_erm` for legacy16. That field is the unused motor-stage setting
of the legacy path, and `applied_hardware` records what actually runs.

## 4. Tests (real results)

| Suite | Result |
|---|---|
| Backend, full (Windows, Python 3.14.2), final code | **1723 passed, 14 skipped** |
| `test_hardware_phase6a1.py` + `test_hardware_phase6a.py` (Windows) | 108 passed, 2 skipped (POSIX pseudo-terminal) |
| Linux (`medt-sim:6a-test`, working tree at `/app/backend`): 6A.1, 6A, 4B, 4B.1, 5A, 5A.1, 5A.2, 5A closure | **205 passed, 0 skipped** (pseudo-terminal tests included) |
| Launcher (5B, 5B.1, 5B.3) + hardware tests after the launcher change | 199 passed, 2 skipped |
| Frontend: `tsc -b`, Vitest | pass; 86 passed |
| Chromium `e2e/hardware.spec.ts` (real backend) | 2 passed |

One full-suite run failed `test_phase23.py::test_benchmark_unique_publications_count_distinct_frames`. That was
because I ran the frontend checks at the same time. It passed alone, both here and at `2d2e9c1`, and the rerun without
concurrency was clean.

## 5. Mode A in Docker (real, `medt-sim:6a1` runtime image, built from the working tree)

- Every run used a CM4 2 GB configuration with verified limits: 4 CPU / 1536 MiB / no swap (requested = Docker =
  kernel). The simulator measured for 8 s, or 6 s for the override runs.
- Records are in `results/constrained/` (gitignored).
- These are container figures, not Raspberry Pi performance.

| Saved output | `--run` | Outcome | Applied |
|---|---|---|---|
| legacy_led (`952d06bad77b4168`) | none | completed | legacy16 / 4x4 / legacy_led |
| direct_erm (`bcaedb2a3e94741a`) | none | completed | experimental24 / 6x4 / direct_erm |
| dual_pca9685 (`8e9dbe131172375a`) | none | completed | experimental24 / 6x4 / dual_pca9685, PCA settings recorded |
| legacy_led | `{"profile":"legacy16"}` (compatible) | completed | legacy16 / 4x4 / legacy_led |
| legacy_led | `{"profile":"experimental24"}` | failed: "run rejected by the simulator (HTTP 422): … contradicts the active hardware configuration" | nothing ran |
| dual_pca9685 | `{"output":"direct_erm"}` | failed: rejected (HTTP 422) | nothing ran |

The first run of the two incompatible cases, before the launcher change, reported `unexpected_exit`, without the
rejection reason. That is why the launcher change was made. No benchmark matrix was run.

## 6. Cleanup

- After the runs there were no containers, and no simulator, bridge or native host processes.
- No listener was left on the bench ports (8765, 18765, 9750, 9761).
- The only remaining listener (`::1:5173`) is an unrelated Vite dev server for another project, started before this
  work.
- The `before` worktree was removed after the evidence was taken (`git worktree list` shows only `main`). Its empty
  metadata folder `.git/worktrees/before` (only `logs/` and `ORIG_HEAD`) could not be deleted because of a Windows
  file lock. It is inert and was not force-deleted.

## 7. Limitations (see TD-38)

- **Non-physical endpoints.** TCP, files and test URLs are treated as carrying no actuator. A TCP peer is expected to
  be this project's bridge, which re-applies the policy; a foreign program behind a TCP target is not covered.
- **Inferred output class.** The output class comes from the configuration or the patch count; the software cannot
  see the wiring.
- **The acknowledgement** is the user's statement only.
- **PCA9685 controller status** reflects acknowledgements at write time, while chip state follows the event timeline.
- **The launcher's refusal path** is validated by the two real Docker runs above, not by a unit test.
- **The integration revision counter** increases on rollback (the content is identical).

## 8. Next review

Review these five corrected findings only. Physical bench steps are unchanged:
[physical-deployment.md](physical-deployment.md), with the arming rules of §8.

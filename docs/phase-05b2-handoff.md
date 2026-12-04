# Phase 5B.2 handoff: focused closure

**Status:** implemented and validated by the implementer, 2026-12-04, for targeted independent (Codex) verification.
**Phase 5B is not independently approved; Phase 5C was not started.** No figure here is physical Raspberry Pi CM4
performance.

Reviewed checkpoint `19843a9`. Scope: the two operational blockers found there. Nothing else was reopened. TD-13
stays closed. TD-25, TD-26 and TD-27 stay deferred. There are no algorithm, threading-policy, hardware or PCA9685
changes.

## 1. Root causes

| Blocker | Root cause |
|---|---|
| Duration cap not enforced at completion | `max_duration_s` was checked only at the top of each loop iteration. A frame in flight when the deadline passed (OpenCV is not interrupted) then left through the normal path. In throughput, the final frame ended the `for` loop and committed `completed`. In real time, a frame completing after the scheduled window end broke out as `window_end`, so a 0.5 s cap with zero frames inside it was `completed` |
| Limit changes during the run not verified | Final verification used only the kernel readings at start and end, plus Docker's configuration at start and end. The external monitor already sampled the stats memory ceiling (`mem_limit`) during the run, but nothing checked it, so a change that was restored before the end left no trace in the outcome |

## 2. Corrections

**Duration cap (`perf/embedded.py`).**
- There is one monotonic deadline (`perf_counter`), from the moment the input is open, covering warm-up plus
  measurement.
- Throughput checks the deadline between frames and after every frame. A frame completing after the deadline makes
  the run `incomplete`, even when it is the last one. The reason names the frame, says whether it was warm-up or
  measured, and gives how late it completed.
- Real time ends membership at min(scheduled window end, deadline). The outcome is decided once, after processing:
  - `completed` only if the scheduled window end is inside the budget and was reached;
  - otherwise `max_duration`, or `input_ended`;
  - cancellation and failures keep their own outcomes.
- Each result has a `duration` block:
  - `processing_elapsed_s`;
  - `deadline_exceeded`;
  - `deadline_overshoot_s`, processing past the deadline;
  - `frame_completed_after_deadline`;
  - `teardown_s`, closing the input and stopping the capture thread, which is not budgeted.

  Counts and the partial window are kept truthfully. Nothing interrupts OpenCV.

**Limits during the run (`perf/container.py`, `perf/constrained.py`).**
- The existing `Monitor` adds Docker's configured `NanoCpus`, `Memory` and `MemorySwap` (inspect) to each stats
  sample, next to the stats memory ceiling it already recorded.
- Each distinct combination is tallied (`record.limits_sampled`) with its first and last daemon time and sample count.
  The tally is independent of the bounded sample deque, so eviction cannot erase a mismatch. It keeps at most 32
  combinations, then one `overflow` entry, which is itself a mismatch.
- `verify_sampled` checks the tally with equivalent semantics only:
  - CPU = Docker's configured quota (the kernel CPU quota is not in the stats, so it is never shown as observed);
  - memory = Docker's limit and the stats ceiling (only when a memory limit was requested);
  - swap = Docker's `MemorySwap` against `Memory`;
  - memory usage is never compared.
- It joins the existing policy as the `sampled_during_run` observation. Any disagreement gives `mismatch`, so the run
  is `resource_limits_not_applied` and the workload outcome and measurements are kept for diagnosis. Sampled evidence
  never verifies a run on its own.
- In Laboratory rows, a sampled mismatch shows the deciding Docker values. `kernel_cpus_observed` (CSV) is false when
  the deciding evidence did not observe the kernel CPU quota, and the panel says "CPU not observed" rather than
  "no limit".
- **Limitation:** this is sampled verification, one sample per interval (1 s by default). A change that starts and
  ends entirely between two samples cannot be detected.

## 3. Before and after (real Docker, same scratch script and scenarios)

Script: a scratch `validate_5b2.py`, kept outside the repository.
- **Before:** the reviewed `19843a9` host code, with image `medt-sim:local` (built at `8e92f82`; no code differs
  from `19843a9`).
- **After:** this working tree, with image `medt-sim:5b2`.

Timing cases used the review's specifications (256×160 at 20 fps, or 1024×768 `medium` flow). The custom profile
used the CPU quota shown and 512 MiB.

| Case | Before (`19843a9`) | After |
|---|---|---|
| T1 real time, 0.5 s cap, 0.1 CPU, frame in flight (review reproduction) | **`completed`**, window 0.8 s, 0 frames, run 2.196 s | **`incomplete`** (`max_duration`), window 0.5 s, 0 frames; frame 0 completed 1.404 s after the deadline; teardown 0.091 s |
| T2 throughput, 2 frames, 1.6 s cap, 0.1 CPU (review spec) | `incomplete` this time (frame 0 alone took longer than the cap; the review's run was `completed` at 2.197 s) | `incomplete`, frame 0 crossed by 0.195 s |
| T2b same, 2.2 s cap: only the **final** frame crosses | **`completed`**, 2 frames, 2.697 s | **`incomplete`**: frame 1 completed 0.399 s after the deadline, 2 of 2 frames kept, target not met |
| T3 same 2 frames, 30 s cap (control) | `completed` | `completed`, no overshoot |
| T4 cap 0.25 s during warm-up | `incomplete` | `incomplete`, window 0, overshoot 0.0006 s, no frame in flight |
| T5 cap 0.3 s between frames (2 fps) | `incomplete` | `incomplete`, overshoot 0.0006 s, no frame in flight |
| T6 real time 1.8 s within a 10 s cap | `completed`, 36 frames | `completed`, 36 frames |
| T7 throughput 75 frames within a 30 s cap | `completed` | `completed` |
| T8 cancelled 0.8 s after measure start | `cancelled`, 1.208 s | `cancelled`, 1.208 s |
| T9 unreadable video | `failed` (`SourceError`) | `failed` (`SourceError`) |
| L1 severe (1 CPU / 256 MiB): raised to 2 / 512 during measurement, restored after 2.1 s (review reproduction) | **`completed` + `verified`** (512 MiB visible in the samples) | **`resource_limits_not_applied`** (`sampled_during_run`); workload `completed` kept; sampled 1/256 ×24 and 2/512 ×8 |
| L2 raised, not restored | `resource_limits_not_applied` (`workload_end`) | `resource_limits_not_applied` (`workload_end`; the sampled check also fails) |
| L3 CPU only raised to 2, restored | **`completed` + `verified`** | **`resource_limits_not_applied`** (`sampled_during_run`, CPU from Docker's configuration) |
| L6 memory only raised to 512, restored | **`completed` + `verified`** | **`resource_limits_not_applied`** (memory: Docker and stats ceiling 512 MiB) |
| L4 matching limits | `completed`, `verified` | `completed`, `verified` (31 matching samples) |
| L5 initial controller reading unavailable, later matching | `completed`, `verified` (`workload_start`) | `completed`, `verified` (`workload_start`) |
| Leftover experiment containers | 0 | 0 |

**Representative benchmark** (`scripts/medt_container.py embedded --profile cm4_budget --mode throughput --scene
global_translation`, 1,500 frames, image `medt-sim:5b2`):
- `completed` and `verified`; every reading matched, including 11 samples during the run (4 CPU / 768 MiB);
- 153.1 FPS; window 9.799 s (daemon markers 9.799 s); 1.72 CPU equivalents; 49.8 MiB peak;
- no overshoot.

## 4. Validation

| Suite | Result |
|---|---|
| `test_perf_phase5b1.py` with the 5B.2 regressions | 31 passed |
| `test_perf_phase5b1.py` + `test_perf_phase5b.py` | 48 passed |
| Phase 5A outcome classification (`test_perf_phase5a`, `5a_closure`, `5a1`, `5a2`) | 63 passed |
| Frontend | `tsc -b` clean; `constrained.test.tsx` 4/4; Chromium `constrained.spec.ts` 1/1 |
| Real Docker | §3 |
| Cleanup | 0 experiment containers; only the default Docker networks; no listeners on experiment or e2e ports; no `medt_sim`, native-host or QEMU processes |

The 5B.2 regressions cover:
- **Cap:** a frame crossing in real time; the final throughput frame crossing; completion before the deadline; a
  window ending inside the budget; the deadline during warm-up and between frames; cancellation and a failure after
  the deadline.
- **Limits:** the sampled-limits policy (temporary, CPU-only, swap, unobserved values, usage never compared, sampled
  evidence never verifying alone); survival of sample eviction; a fake-Docker launcher run with limits changed and
  restored (JSON, summary, comparison and CSV agree); matching sampled limits.

The existing real-time cancellation test now measures against the workload's own `measure_start` marker instead of
host wall time; it had failed once, intermittently. Not repeated, as directed: the full suites, the 34-run matrix,
TD-13 endurance, ARM64, the Mode A preservation audits and the named-pipe audits.

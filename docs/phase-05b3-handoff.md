# Phase 5B.3 handoff: terminal outcome closure

**Status:** implemented and validated by the implementer, 2026-12-04, for a targeted independent review of the
terminal outcome policy only. **Phase 5B is not independently approved; Phase 5C was not started.** No figure here is
physical Raspberry Pi CM4 performance.

Reviewed checkpoint `df674a0`. Scope: the two Mode B outcome defects found there. Nothing else was reopened:
- sampled resource verification (independently passed);
- Mode A result preservation, TD-13, Docker security and networking;
- ARM64, the named-pipe fix and simulator components.

## 1. Root cause

Each execution mode decided its outcome in code order: whichever `if` branch ran last after the loop won. Event
order was never consulted. Two things followed:

- **A. Real-time completion while a frame was still running.**
  - The rule was "the scheduled window end was reached and lies within the budget" → `completed`.
  - The scheduled end can pass while a frame is still in flight. That frame was required processing: the loop
    could not finish until it completed, at 1.8 s, after the 0.8 s deadline.
- **B. Cancellation lost during an in-flight frame.** Two compounding causes:
  - the "processing ended after the deadline" branch overwrote an earlier cancellation;
  - the cancellation had no receipt time at all. Python runs signal handlers only in the main thread between
    bytecodes, so a SIGTERM that arrives during a long OpenCV call is handled only after the call returns, which
    was already past the deadline. Even an order-based policy would have seen the cancel "after" the deadline.

## 2. Shared terminal outcome policy (`perf/embedded.py`)

- **`Events`**, one per run, shared by both modes, records monotonic `perf_counter` times:
  - workload start (input open) and measurement start;
  - the scheduled measurement end (real time) and the deadline;
  - cancellation, with its basis;
  - success, input end, processing end (any in-flight frame finished) and terminal commitment.
- The loops only record these times; they no longer decide outcomes. `Events.select` decides once, after
  processing stops:

| Rule | Detail |
|---|---|
| Failure | An operational failure is `failed` whatever else happened (existing accepted semantics) |
| Success | Only if at or before the deadline. Throughput: the last frame completed. Real time: the scheduled end if nothing was in flight then, else the completion time of the frame in flight at the scheduled end |
| Deadline | An event only if processing was still running after it |
| Cancellation | At its receipt time (`CancelSignal.received_ns`, first `set`). The container entry point adds a wakeup-fd watcher thread, so a SIGTERM is timestamped on arrival even during an OpenCV call (OpenCV releases the GIL; nothing is interrupted). If no receipt time exists, the processing end is used (`cancel_basis = observed_at_processing_end`); an earlier time is never invented |
| Input exhaustion | `incomplete` (`input_ended`), unchanged |
| Selection | The earliest event wins |
| Equal timestamps | Success, then deadline, then cancellation, then input end: success exactly at the deadline is in budget; a cancel exactly at the deadline does not precede it |
| After commitment | A cancel after success or after terminal commitment changes nothing |

Each result's `duration` block gains `decisive_event` and `events_s`, alongside the existing
`deadline_overshoot_s` and `teardown_s`, which stay separate. A single clock (`_now`) drives the events and the
windows; the CPU interval keeps its own paired readings. Window definitions, frame membership, the Laboratory and
the launcher are unchanged.

## 3. Deterministic decision matrix (`test_perf_phase5b3.py`, 35 tests)

- **Policy layer (pure):** event orderings, including late input end, cancel against input end, and four tie cases.
  Cancel basis: an unknown receipt time is never moved earlier. The first `CancelSignal` receipt is kept.
- **Both modes end to end:** a virtual clock (real time plus jumps applied inside a fake OpenCV operation) gives
  in-flight operations their deadline time without wall-clock sleeps. A cancellation is delivered at an exact moment
  inside an operation.

| Scenario | Throughput | Real time |
|---|---|---|
| Normal completion before cap | completed | completed (success = scheduled end) |
| Final frame crosses cap | incomplete (frame 2, 3 frames counted) | incomplete (2 in-window frames) |
| Scheduled window ends before cap, in-flight frame crosses cap | n/a | incomplete, 0 frames, window 0.4 s, overshoot 1.2 s |
| Same, in-flight frame finishes before cap | n/a | completed (success = frame completion, not a member) |
| Cap during warm-up | incomplete, no window | incomplete, measurement not started |
| Cap between frames | incomplete ("between frames") | incomplete |
| Cancel before cap, operation finishes before cap | cancelled | cancelled |
| Cancel before cap, operation finishes after cap | cancelled (overshoot kept) | cancelled (overshoot 0.675 s kept) |
| Cancel after cap, before the operation finishes | incomplete | incomplete |
| Cancel after success, before commitment; and after the run | completed | completed |
| Finite-input exhaustion | incomplete (`input_ended`) | incomplete (`input_ended`) |
| Operational failure after a cancel and past the cap | failed | failed |

Repeated 8 times: 35/35 each time.

## 4. Real Docker before and after

Script: a scratch `validate_5b3.py`, kept outside the repository. Cases follow the review's `run_review.py`
(`rt-window-first`) and `verify_cancel_crossing.py` (cancel 0.2 s after the host sees `measure_start`, 1.3 s cap,
0.1 CPU, 1024×768 `medium`).

- **Before:** the review's `df674a0` checkout, with image `medt-sim:5b2`. Its `embedded.py` SHA-256 is identical to
  `df674a0`'s.
- **After:** this tree, with image `medt-sim:5b3`.

| Case | Before (`df674a0`) | After |
|---|---|---|
| A: real time, window 0.4 s, cap 0.8 s, in-flight frame crosses | **`completed`**, 0 frames, overshoot 1.001 s | **`incomplete`** (`max_duration`); success 1.802 s > deadline 0.8 s; overshoot 1.002 s |
| B: real time, cancel before cap, in-flight overrun | **`incomplete`** (daemon SIGTERM 0.549 s after the marker) | **`cancelled`**: SIGTERM 0.546 s, workload receipt 0.595 s, frame finished 0.300 s past the cap |
| B: throughput, same | **`incomplete`** (SIGTERM 0.304 s) | **`cancelled`**: SIGTERM 0.466 s, receipt 0.497 s, overshoot 0.400 s, 1 frame counted |
| C: normal real time, 1.8 s window | `completed`, 36 frames | `completed`, 36 frames, success at the scheduled end |
| D: cancel after the cap, in-flight frame | `incomplete` | `incomplete`; cancel received 1.496 s, after the 0.5 s deadline |

The SIGTERM times are the daemon's `kill` events. The receipt times are the workload's own clock, both relative to
the measurement start.

**Ordinary constrained run** (`scripts/medt_container.py embedded --profile cm4_budget --mode realtime`, 10 s,
image `medt-sim:5b3`):
- `completed` and `verified`;
- 30.0 FPS (300 frames); window 10.0 s (daemon markers 10.0 s); 0.44 CPU equivalents;
- success at the scheduled end; the container was removed.

## 5. Validation

| Suite | Result |
|---|---|
| New `test_perf_phase5b3.py` | 35 passed (8 repeats) |
| `test_perf_phase5b3` + `5b1` + `5b` | 83 passed |
| Phase 5A outcome classification (`5a`, `5a_closure`, `5a1`, `5a2`) | 63 passed |
| Frontend | not run: no presentation change |
| Cleanup | 0 experiment containers, default networks only, no listeners on experiment or e2e ports, no `medt_sim` processes |

Two 5B.2 tests now assert the new throughput reason wording ("frame N (measured) was in flight"). Their outcomes
are unchanged.

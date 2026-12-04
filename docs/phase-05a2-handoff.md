# Phase 5A.2 Handoff: Experiment Finalization and Encode Population Integrity

**Status:** implemented and tested locally. **Not independently approved**; this is a focused checkpoint for
verification of the two Phase 5A.1 review blockers. Phase 5B not started.
**Baseline:** `da066cd` (Phase 5A.1). All other Phase 5A.1 components (membership, trajectory, restore, provenance,
ordering, exports, ownership) are unchanged; the eleven 5A.1 reproductions still pass.

## 1. Root causes

| Finding | Root cause |
|---|---|
| Acknowledged cancellation reported as completed | `cancel()` set the per-run event and acknowledged under the runner lock, but nothing tied that to the terminal outcome. After the measurement loop exited, the run's status was already decided (`completed`), and the event was never consulted again. A cancel acknowledged just before or after mark B, during teardown, during restoration or before the save was therefore lost. |
| Encode `offered` inconsistent with samples | Samples were selected by producer timestamp in [A, B], but `offered` was the comms `encode_count` delta between the marks. Each mark reads its clock first and the comms counters a moment later. An encode in that gap was counted on the wrong side: just after A it was a sample but not offered (offered < retained); just after B it was offered but not a sample, and the shortfall was blamed on history eviction while `history_missed` was 0. |

## 2. Cancellation and terminal-result commitment policy

- **One synchronization boundary.** After `_run` returns, the worker commits the terminal outcome in `_commit_locked`
  under the runner lock. `cancel()` takes the same lock.
- **Acknowledged before commitment.** `cancelled_active` = the run. The stored status is `cancelled` whatever the
  measurement outcome would have been (`completed` or `incomplete`); the measurement and cleanup records are kept.
  `cancellation {acknowledged: true, phase, status_without_cancellation}` records when and what it replaced. A
  `failed` run stays `failed` with the same record.
- **After commitment.** No acknowledgement: `cancelled_active: null` and `not_cancelled {id, reason: "its terminal
  outcome was already committed (…)"}`. The stored outcome is unchanged.
- **Queue.** Cancel always clears queued successors (`removed_from_queue`), distinct from the active-run decision. A
  Run during an acknowledged cancellation is still refused (`409 experiment_busy`).
- **Unchanged.** Per-run cancel events, cleanup, restoration, ownership release. The status is stored once, so API,
  history, JSON, CSV and comparison warnings agree. The active phase reads `committed` between commitment and the
  end of the run (frontend type updated).

## 3. Encode population

- The runner reads the bounded encode history with sequence numbers (`EncodeDrain` → `(seq, t_ns, ms)` plus unread
  sequence ranges). The collector keeps them (bounded by the same 250 000 limit; overflow makes the population
  inexact).
- `encode_population` applies the frame membership rule (producer timestamp in [A, B]). Encodes are recorded under
  the comms session lock in sequence order, so timestamps are non-decreasing in sequence and an unread range lies
  between its neighbours' timestamps:
  - wholly inside → `history_missed_in_window` (counted in `offered`);
  - wholly outside → `history_missed_outside_window` (not part of the population);
  - straddling A or B → `history_missed_unattributable`: `offered_exact = false`, `offered` is a lower bound,
    `offered_upper_bound` the upper bound.
- `offered = observed + history_missed_in_window`; `boundary_excluded` counts encodes read but outside the window.
  Retained `count` ≤ `observed` ≤ `offered`. `approximate` is true when the reservoir sampled, an in-window encode was
  unread or the population is not exact. JSON and the stages CSV carry the same `offered`/`approximate`/`population`.
- The history capacity (4096), V1 encoding, UART arithmetic and receiver timing are unchanged. The counter
  `counters.comms.encode_count` remains an ordinary mark-to-mark counter delta.

## 4. Before and after (`scripts/repro_phase5a2.py`)

Barriers: the runner's marks (wrapping `_counters`), `IntegrationCoordinator.stop`, and the commit hooks
(`before_commit`/`after_commit`; at `da066cd` the save is the commit point). Encodes are injected through the
production `record_encode` at a mark's own clock read; the oracle records every encode of the run's comms session.

| Case | `da066cd` | 5A.2 |
|---|---|---|
| Cancel immediately before mark B | FAIL: acknowledged, successor cleared, competing Run 409, stored `completed`, `complete=true` | PASS: stored `cancelled` |
| Cancel immediately after mark B | FAIL: same | PASS |
| Cancel during teardown | FAIL: same | PASS |
| Cancel immediately before commitment | FAIL: same | PASS |
| Cancel after commitment | n/a (no boundary) | PASS: not acknowledged (`not_cancelled`), stored `completed`, queue cleared |
| 0.5 Hz, encode right after A | FAIL: oracle 1, offered 0, retained 1 | PASS: 1 / 1 / 1 |
| 0.5 Hz, encode right after B | FAIL: oracle 0, offered 1, "1 left the bounded producer history unread", history_missed 0 | PASS: 0 / 0, exact |
| 20 Hz, right after A | FAIL: oracle 21, offered 20, retained 21 | PASS: 21 / 21 |
| 20 Hz, right after B | FAIL: oracle 19, offered 20 | PASS: 20 / 20 |
| 20 Hz, before and after both marks | PASS by offset cancellation (21/21) | PASS (20/20) |

## 5. Tests

| Suite | Result |
|---|---|
| `test_perf_phase5a2.py` (new, 15) | 15 passed, three further consecutive runs 15/15. Covers: cancel at the 5 barriers (acknowledgement ⇔ stored outcome, queue cleared, competing Run refused, measurement kept, cleanup/restore, next run completes); status consistency across the API, history, JSON export, CSV and comparison warnings (cancel through the HTTP endpoint); population unit cases (boundaries, zero eligible, unread range inside/outside/straddling, merged gaps); oracle comparison at 0.5 Hz (after A, after B, before both) and 20 Hz (after A, after B, all four, none); more encodes than the history capacity. |
| `test_perf_phase5a1.py` | 24 passed. Two encode tests adapted: drain returns unread ranges; `offered` asserted by population, no longer by the counter. |
| `test_perf_phase5a.py`, integration 4B/4B.1, API | 125 passed, 1 skipped (all perf, integration and API suites together). |
| 5A.1 reproductions | 11 of 11 PASS. |
| Full backend on the committed implementation (`f5f586d`) | **1504 passed, 12 skipped** (1489 + 15). |
| Frontend | `tsc` clean; Vitest 76 passed. Chromium not re-run: only a type union and a progress branch changed. |
| Cleanup | 0 `medt_fw_host` processes after every suite and the representative run; fixtures assert sessions retired and ownership released. |

**Representative experiment** (`run_baselines.py --only A --measure 10`, desktop, not CM4): `completed`, collection
complete, configuration restored; vision mean 2.80 ms, 30.1 fps; packet encode `offered 195 = observed 195 =
retained 195`, exact, 38 boundary-excluded encodes outside the window.

## 6. Documentation

- `performance-lab.md` §3: encode population.
- `performance-lab.md` §5.5: cancellation policy, plus resource boundaries. CPU and resource readings are separate
  clock reads and can differ slightly from the frame marks; the actual sampling window is retained.
- `technical-debt.md`: TD-23 and TD-24.
- AGENTS/CLAUDE pointers.

## 7. Deferred debt

- **TD-23** (new, from the review): a live sample spanning a restart can misattribute one timing point.
- **TD-24** (new, from the review): experiment status can briefly wait behind the operation gate during admission.
- TD-21 (restore not retried) and TD-22 (video hash cache) are unchanged.
- **TD-13** remains a prerequisite for unrestricted endurance and resource-constrained fault testing in Phase 5B.

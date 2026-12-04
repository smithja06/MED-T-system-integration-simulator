# Phase 5A.1 Handoff: Performance Laboratory Measurement Integrity

**Status:** implemented and tested locally. **Not independently approved**; this is a checkpoint for operational
verification. Phase 5B not started; no Docker resource constraints.
**Baselines:** accepted integrated baseline `714fe2b`; reviewed Phase 5A checkpoint `0d574cb`; hardware documentation
`3163ada` (preserved unchanged).
**Scope:** corrections to the Performance Laboratory only. Vision algorithms, native firmware, V1/CRC/COBS, UART
timing, ERM mathematics, the standalone tactile contracts and the accepted integrated ownership were not reopened. The
only ownership change is the experiment-lifecycle extension (ADR-0014 amendment 5A.1).

Main document: `docs/performance-lab.md` (§5.1, §5.5, §3, §6, §9).

## 1. Root causes of the findings at `0d574cb`

| Finding | Root cause |
|---|---|
| 2A window | `Collector` admitted an event if `measuring` was true **when the callback ran**: delivery time, not production time, decided membership. A late warm-up frame got in, and an eligible late frame was dropped. |
| 2B warm-up loss | `trajectory.lost_events` was the window **delta** of `rx_events_lost`, so a loss in warm-up gave `complete: true` and status `completed`. |
| 2C live isolation | `LiveMetrics._on_event` added every `classified`/`applied`/`motor_advance` event to one rolling set regardless of session. Idle points reused the last mean. |
| 2D JPEG | `Engine.publish_once` timed `_encode_preview` whenever there was output, even with `send_images` off, so no-op calls became `jpeg_encode` samples. |
| 2E packets | The window filter read the 4096-entry encode deque and reported `offered = len(retained)`, `approximate = false`. |
| 3A restore | Only vision and integration config were captured; `start()` rewrites the **standalone comms** config (`profile`, `send_hz`, `uart`, `pattern`); `_restore` returned `True` without verifying. |
| 3B ownership | `stop(owner)` cleared the experiment owner **before** the restore, so a manual edit could be accepted in between and then overwritten. |
| 3C cancel | One shared `threading.Event`: `enqueue` cleared it, so a Run right after Cancel un-cancelled the active run. |
| 4A provenance | The record stored `spec.resolve` (recursive merge), while the runtime used a one-level merge for integrated config, so the saved normalization differed from what ran. |
| 4B ordering | Store, pruning and frontend sorted by file name or id. Same-second runs were therefore ordered by their random suffix. |
| 4C exports | Exports carried `video_file`/inactive source sub-configs, and the stages CSV had no `offered` column. |

## 2. What was changed

| Area | Change |
|---|---|
| Window (2A) | Membership by producer timestamp and session id (`MEMBERSHIP_RULE`, `EVENT_TIME`): frame `end_ns`, event `t_ns`, encode completion. Observations are buffered (bounded at 250 000, overflow makes collection incomplete) and assigned **after Stop** has joined every producer. Marks are taken under the vision session lock. `measurement.window_ns`, `measurement.collection`, `frames_in_window_by_membership` and `resources.sampling_window` are recorded. |
| Trajectory (2B) | `lost_warmup`, `lost_measurement`, `lost_teardown`, `lost_session_total`; `complete` = no loss in the session (the integrated contract). Any loss makes the run `incomplete` with a reason; statistics are kept; `lost_events` is kept as the session total. |
| Live (2C) | Rolling coordinator stats are scoped to one integrated session (reset on change; others ignored and counted). Idle points carry no classification or virtual timing. `rolling_session {integrated_session, current, note}`; the workspace labels them **historical (previous session)**. |
| JPEG (2D) | Timed only if `send_images`. Stage `status`: `measured` / `disabled` / `not_applicable` / `not_observed`. |
| Packets (2E) | `CommsSession.record_encode` numbers every encode (`encode_count`, `(t, ms, seq)` entries). The runner drains the history every ~50 ms (`EncodeDrain`) and detects missed entries. `offered` = encode-count delta in the window; `approximate` if the reservoir sampled or `observed < offered`; `population` text; CSV columns `status`, `offered`, `approximate`, `population`. The 4096 history was not enlarged. |
| Ownership (3B) | `IntegrationCoordinator.acquire_experiment(owner, precheck)` / `release_experiment(owner)`. Owner checks in `standalone`, `route_vision_config`, `update_config` (always), `start`, `stop`, `restart`, `pause`, `resume`, `update_vision`. `stop` no longer releases. The runner acquires at queue admission and releases (atomically with becoming idle) after the last run's restore; the gate is never held for a run. |
| Restore (3A) | Captures vision, standalone comms and integrated config before the first mutation; restores through the gated routes with the owner id; verifies equality. `cleanup.config_restore {restored, errors, mismatched}`. A retained `start_failed` session is stopped. |
| Cancel (3C) | Per-run event in `_active`; Cancel sets it and clears the queue; Run while an acknowledged cancellation is in progress → `409 experiment_busy`. |
| Provenance (4A) | One integrated merge `merge_integration_config` (used by `PATCH /api/integrated/config` and pre-validation). The record stores `requested` patches and **`applied`** config read back from the runtime after start (vision with active source only, integrated + session normalization, comms). Identities come from the session. |
| Ordering (4B) | `order {started_ns, seq}`; `order_key` used by history, pruning and `compare` (baseline = oldest). Legacy records: `started_utc` + file mtime (`order_effective.basis`). The frontend orders the selection by backend history position. Caps unchanged (100 results, 10 queued). |
| Exports (4C) | `spec.export_dump()` omits other source kinds' fields; `applied.vision.source` has only the active kind. |

## 3. Reproductions (`scripts/repro_phase5a1.py`)

Run against `0d574cb` (temporary worktree, removed afterwards) and against the new code. The script builds the real
engine, comms, coordinator, bus and runner in process and changes no product code. 2E injects 5 300 genuine V1+COBS
encodes through the production record, because the accepted send rate (≤ 60 Hz) cannot overflow 4096 within 120 s.

| Case | `0d574cb` | 5A.1 |
|---|---|---|
| 2A window vs independent oracle (120 ms delayed callbacks) | FAIL: oracle 16 / mean 4.0670, saved 16 / 4.0339 | PASS: 16 / 3.8003 both |
| 2B warm-up loss | FAIL: `completed`, `lost_events 0`, session lost 7 | PASS: `incomplete`, `lost_warmup 6` |
| 2C restart 0 → 10 000 µs | FAIL: live mean 3649 µs (old session), idle 3649 | PASS: live 11 649 = new session, idle `null` |
| 2D `send_images=false` | FAIL: 21 jpeg samples | PASS: 0 |
| 2E 5 339 encodes in window | FAIL: offered 4096, approximate false | PASS: offered 5334, retained 4128, approximate true |
| 3A standalone comms restore | FAIL: `config_restored true`, pattern/profile/send_hz changed | PASS |
| 3B edit during teardown | FAIL: accepted, then overwritten (288) | PASS: refused (`ExperimentActive`) |
| 3C Cancel then Run | FAIL: victim `completed` | PASS: Run refused, victim `cancelled` |
| 4A partial normalization edit | FAIL: saved id `f7289eb0…` ≠ used `473ddd83…` | PASS: equal |
| 4B same-second retention, cap 2 | FAIL: kept the two **oldest**, baseline n/a | PASS: kept the latest two, baseline = older |
| 4C synthetic export | FAIL: `source.video` present, no `offered` | PASS |

(The run-to-run numbers differ between runs; 2A's counts matched by coincidence at `0d574cb` but the means did not.)

## 4. Tests

| Suite | Result |
|---|---|
| `backend/tests/test_perf_phase5a1.py` (new, 24) | **24 passed**. Covers window oracle + unit membership; warm-up and measurement loss; live restart 0→10 000 µs and late old-session event; JPEG disabled/enabled; encode drain exact and overflow; packet offered/approximate + CSV; restore after completion, cancel in warm-up, cancel in measurement, preparation failure and start failure; verification failure reported false; ownership through cleanup, restore and a 2-run sweep (observation < 1 s); manual start refused before last restore; Cancel/Run overlap (hook) and threaded barrier race ×3; executed normalization; sweep provenance; same-second ordering, retention, comparison signs; legacy records; exports. |
| `test_perf_phase5a.py` | 18 passed (adapted: timestamp membership, `applied`, runner owner token, trajectory fields). |
| Perf suites repeated | 3 consecutive runs: 42/42 each. |
| Integrated/API ownership regressions | `test_integration_phase4b.py`, `test_integration_phase4b1.py`, `test_api.py`: 68 passed, 1 skipped. |
| Full backend `pytest backend/tests` | **1489 passed, 12 skipped** (1465 + 24; the skips are unchanged). This run started before the final change to ownership release; the perf, integration and API suites above were re-run on the final code. |
| Frontend `tsc --noEmit`, `npm run build` | Clean. |
| Vitest | **76 passed** (74 + 2: chronological comparison order with reversed id suffixes; historical label). |
| Playwright Chromium | First full run: 30 passed, 1 failed, `live.spec.ts` grid-switching click landing on patch 5 instead of 9 (canvas layout timing, TD-06 class, not Performance Laboratory code). `live.spec.ts` ×3 then passed 46/46, and a second full run passed **31/31**. |
| Cleanup | 0 `medt_fw_host` processes after every suite and the baselines. Every 5A.1 fixture asserts that the vision, comms and integrated sessions are retired, the owner is released and `CommsEngine.shutdown()` released and retired. |

## 5. Implementation notes

- **Counter / membership alignment.** Mark A/B are taken under the vision session lock. A frame whose `end_ns`
  precedes the mark but whose `completed` count is incremented just after it is the only possible disagreement. In
  the corrected runs, counters and membership agreed exactly (302/302, 302/302, 303/303, 301/301).
- **One-level integrated merge.** Kept (it is the accepted runtime behaviour). An experiment patch
  `normalization: {"edge": {...}}` replaces the whole `edge` range. The `applied` record shows that faithfully;
  pre-validation now predicts it exactly.
- **Ownership token.** Owned by the queue (`lab-<hex>`), not by an experiment id, so a sweep is one ownership span.
  `GET /api/experiments` reports `owner`.
- **Prepare-failure restore.** If the integration step itself refuses, restore uses the same step; the record
  reports `config_restored` truthfully (equal or not), and vision/comms are restored.

## 6. Corrected desktop comparison

`scripts/run_baselines.py --only A,C --warmup 2 --measure 10 --repeats 0 --out results/baselines-5a1`
(gitignored). Same host as Phase 5A: AMD Ryzen AI 9 HX 370 · 24 logical CPUs · Windows 11 · Python 3.14.2 ·
OpenCV 5.1.0. **Desktop measurements, not CM4.**

| run | status | measured s | processing fps | vision mean ms | vision p95 ms | classify mean ms | apply Hz | CPU % (1 CPU) | peak RSS MiB |
|---|---|---|---|---|---|---|---|---|---|
| A synthetic 6x4 combined 20Hz comp-off | completed | 10.03 | 30.1 | 3.09 | 3.63 | 3.49 | 18.8 | 114 | 82 |
| C width 160 | completed | 10.03 | 30.1 | 2.30 | 3.04 | 3.30 | 18.8 | 118 | 95 |
| C width 320 | completed | 10.07 | 30.1 | 2.89 | 4.03 | 3.40 | 18.6 | 132 | 100 |
| C width 640 | completed | 10.02 | 30.1 | 5.88 | 7.95 | 3.51 | 18.8 | 123 | 108 |

Every run: collection complete; 270–277 warm-up and 3–5 teardown observations excluded by producer time; trajectory
complete; configuration restored and verified; `jpeg_encode` measured; packet statistics exact.

The Phase 5A preliminary figures (A 2.96 ms; C 2.44 / 2.95 / 5.78 ms, 15 s windows) are within run-to-run variation
of these. On this host and in the default configuration, the delivery-time window did not materially distort the
baselines; this is one small comparison, and no general contamination percentage is claimed. The earlier tables are
labelled **preliminary, before 5A.1 corrections** in `performance-lab.md` §9.

## 7. Technical debt

- **TD-21** (restore not retried): now truthful and verified; stays deferred.
- **TD-22** (new): the video identity hash cache is keyed by size + mtime; deferred.
- TD-13 still open (truncation ≤ 0.2). TD-19 and TD-20 unchanged and accepted. TD-06 (timing-sensitive UI tests)
  observed once in `live.spec.ts` during this phase.

## 8. Open questions for review

1. Should a failed restore be retried automatically (TD-21), or is the truthful record enough?
2. Should the integrated `normalization` merge become deep for experiments only? Today it is one level everywhere,
   and the record shows what ran.
3. Should the collector buffer bound (250 000 observations, about 30 min at the ~140 observations/s seen in the corrected runs) be lowered
   now that runs are capped at 120 s?

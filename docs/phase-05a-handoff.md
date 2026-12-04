# Phase 5A Handoff: Performance and Experimentation Laboratory

**Status:** implemented and tested locally. **Not independently approved.** Phase 5B not started.
**Baseline:** `714fe2b` (Phase 4B accepted; Phase 4B.1 ownership closure).
**Scope:** performance only. No change to vision, classification, mapping or ERM mathematics, V1/CRC/COBS, UART timing, the pinned sketch or the accepted ownership mechanisms. All figures are desktop measurements of the development PC and never CM4 performance.

Main document: `docs/performance-lab.md`.

## 1. What was built

| Area | Files |
|---|---|
| Stage instrumentation | `vision/preprocessing.py` (resize, grayscale), `vision/edge_density.py` (canny, edge_aggregation), `vision/pipeline.py`, `engine.py` (acquire, jpeg_encode, publish_serialize), `comms/runtime.py` (packet encode, vt fields), `integration.py` (classified/applied/application_skipped/motor_advance events) |
| Statistics and definitions | `perf/stats.py` |
| Resource sampling | `perf/resources.py` |
| Live metrics, event bus | `perf/live.py` |
| Experiments, store, comparison, CSV | `perf/experiments.py` |
| Experiment ownership | `IntegrationCoordinator.configure_and_start(owner)`, `ExperimentActive`, owner checks (ADR-0014 amendment) |
| API | `/api/perf/live`, `/api/experiments` (run, cancel, status, result, export.json, export.csv, compare, delete) |
| Workspace | `frontend/src/workspaces/PerformanceWorkspace.tsx`, `contracts/perf.ts` |
| Baselines | `scripts/run_baselines.py` |

## 2. Commits

See `git log 714fe2b..HEAD`. All are local, with no AI attribution trailers, and nothing was pushed.

## 3. Tests

| Suite | Result |
|---|---|
| `backend/tests/test_perf_phase5a.py` (new, 18) | **18 passed**; 3 of 3 consecutive runs green for the first 16 before the native and restore tests were added |
| Full backend `pytest backend/tests` | **1465 passed, 12 skipped** (1447 + 18; the skips are unchanged: 10 reference-compat without local `MEDT_REFERENCE_*` checkouts, symlink permission, webcam opt-in) |
| Frontend `tsc --noEmit`, `npm run build` | Clean |
| Vitest | **74 passed** (68 + 6 new in `performance.test.tsx`; fixtures are real backend responses with the host identity scrubbed) |
| Playwright Chromium | **31 passed** (29 + 2 new in `e2e/performance.spec.ts`) |
| Resource cleanup | 0 `medt_fw_host` processes after every run. Every Phase 5A fixture asserts the vision, comms and integrated sessions are retired, the experiment owner is cleared and `CommsEngine.shutdown()` released and retired. |

**Coverage of the brief's test list:**

| Brief | Tests |
|---|---|
| A metric correctness | `test_a_statistics_independent_deterministic_example` (1..10 computed by hand: p95 = 9.55, p99 = 9.91, std = 3.0277; empty → unavailable), `test_a_reservoir_*` |
| B warm-up exclusion | `test_b_collector_records_only_inside_the_window_and_only_its_sessions`, `test_b_real_run_excludes_warmup_from_counters` |
| C real experiment | `test_c_real_integrated_experiment`, `test_c_reduced_instrumentation_*`, `test_c_native_legacy_experiment_*` |
| D comparison | `test_d_comparison_of_two_real_configurations` (widths 160/320), `test_d_comparison_omits_percentages_*` |
| E cancellation and cleanup | `test_e_cancel_during_measurement_*` (deterministic hook), `test_e_cancel_during_warmup_*`, `test_e_experiment_settings_do_not_persist_*` |
| F ownership | `test_f_experiment_owns_the_integrated_session`, `test_f_experiments_refused_while_a_manual_session_runs_and_need_the_token`, `test_f_invalid_specs_are_rejected_before_queueing` |
| G export | `test_g_json_and_csv_exports` (no token, no image data, path traversal refused) |
| H bounds | `test_h_result_store_and_queue_are_bounded`, `test_h_live_series_and_event_bus_are_bounded` |
| I Chromium | `performance.spec.ts`: live view, configure, start, progress, ownership refusal, completion, comparison, CSV/JSON export, configuration restored; cancel |
| J regressions | full backend, Vitest and Chromium suites above |

Screenshots (generated, not committed): `frontend/test-results/performance-lab-live.png`, `frontend/test-results/performance-lab-compare.png`.

## 4. Desktop baselines and overhead

**Host: AMD Ryzen AI 9 HX 370 w/ Radeon 890M · 24 logical CPUs · Windows 11 · Python 3.14.2 · OpenCV 5.1.0 (24 threads).** Warm-up 2 s, measurement 15 s, realtime synthetic input at 30 fps. **Desktop measurements, not CM4.** The full tables and per-stage breakdown are in `performance-lab.md` §9.

| run | status | measured s | processing fps | vision mean ms | vision p95 ms | classify mean ms | apply Hz | CPU % (1 CPU) | native CPU % | peak RSS MiB | superseded |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A synthetic 6x4 combined 20Hz comp-off | completed | 15.03 | 30.1 | 2.96 | 3.68 | 3.44 | 19.1 | 118 | n/a | 82 | 0.000 |
| B native legacy 4x4 | completed | 15.04 | 30.0 | 2.89 | 3.63 | 1.05 | 19.5 | 88 | 0 | 100 | 0.000 |
| C width 160 | completed | 15.02 | 30.1 | 2.44 | 3.23 | 3.47 | 18.9 | 120 | n/a | 101 | 0.000 |
| C width 320 | completed | 15.02 | 30.1 | 2.95 | 3.51 | 3.45 | 19.0 | 133 | n/a | 104 | 0.000 |
| C width 640 | completed | 15.04 | 30.1 | 5.78 | 8.02 | 3.34 | 18.6 | 137 | n/a | 113 | 0.000 |
| D edge_only | completed | 15.06 | 30.0 | 3.13 | 3.92 | 2.87 | 19.0 | 114 | n/a | 115 | 0.000 |
| D motion_only | completed | 15.07 | 30.1 | 3.08 | 3.93 | 2.77 | 19.4 | 119 | n/a | 112 | 0.000 |
| D combined_table | completed | 15.02 | 30.1 | 2.91 | 3.49 | 3.44 | 19.2 | 97 | n/a | 114 | 0.000 |
| E compensation none | completed | 15.04 | 30.0 | 2.86 | 3.64 | 3.41 | 19.6 | 88 | n/a | 117 | 0.000 |
| E compensation homography_orb | completed | 15.06 | 30.1 | 13.37 | 17.52 | 3.42 | 18.8 | 217 | n/a | 243 | 0.000 |
| O full #1 | completed | 15.05 | 30.0 | 2.92 | 3.75 | 3.46 | 19.0 | 122 | n/a | 243 | 0.000 |
| O reduced #1 | completed | 15.07 | 30.1 | n/a | n/a | n/a | 19.6 | 116 | n/a | n/a | 0.000 |
| O full #2 | completed | 15.02 | 30.0 | 2.85 | 3.44 | 3.46 | 19.8 | 113 | n/a | 246 | 0.000 |
| O reduced #2 | completed | 15.04 | 30.1 | n/a | n/a | n/a | 19.7 | 122 | n/a | n/a | 0.000 |
| O full #3 | completed | 15.05 | 30.0 | 2.85 | 3.43 | 3.42 | 19.3 | 98 | n/a | 250 | 0.000 |
| O reduced #3 | completed | 15.02 | 30.1 | n/a | n/a | n/a | 19.7 | 111 | n/a | n/a | 0.000 |

**Overhead (full vs reduced, 3 interleaved repeats):**

- full    processing fps: 30.03 ± 0.01 (n=3, values [30.04, 30.02, 30.03])
- full    CPU % (1 CPU): 110.87 ± 12.18 (n=3, values [121.53, 113.48, 97.6])
- reduced processing fps: 30.07 ± 0.02 (n=3, values [30.06, 30.06, 30.09])
- reduced CPU % (1 CPU): 116.30 ± 5.48 (n=3, values [115.81, 122.01, 111.08])

No overhead is distinguishable; CPU run-to-run variation (88–133 % for equivalent configurations) is larger than any mode difference. No significance is claimed.

## 5. Deviations and decisions

- **Normalization is not timed separately** (TD-19): `classify` includes it.
- **`virtual_receiver` is only reported for the native legacy profile.** For the experimental receiver, delivery and application coincide; the computed difference was -0.69 µs, an artifact of rounding `vt_delivered_us` up. Reporting it would be fabricated latency.
- **CPU primary figure.** The experiment CPU figure comes from `cpu_times` deltas over the exact measurement window, so it is available in reduced mode too. The periodic samples provide the series, peaks and native RSS.
- **Configuration restore.** An experiment applies its settings through the real configuration paths. They are restored afterwards so that they do not persist as the workstation configuration (found while checking the Chromium screenshot).
- **Experiments use the latest-frame realtime policy by default.** Processing fps saturates at the 30 fps synthetic source, so stage times show the cost differences. `every_frame` playback is available per experiment.
- **No new WebSocket.** The workspace polls at 1 Hz.
- **The roadmap's Phase 5 compensation-method tasks** (median, affine) were not part of the 5A brief and were not started.

## 6. Open questions for review

1. Should experiments default to `every_frame` playback for capacity measurements? Today the default is realtime, which is representative of live operation.
2. Should the result store bound (100) and queue bound (10) be configurable?
3. Phase 5B: run baselines in `reduced` mode inside the constrained container, so the sampler is not part of the measured load?

## 7. Technical debt

- TD-19, TD-20 and TD-21 are new.
- TD-07 and TD-08 are updated (now measurable / not needed).
- TD-13 is still open: experiments cap truncation probability at 0.2.
- TD-06 (timing-sensitive vision tests) is unchanged.

## 8. Post-report note: hardware architecture update (2026-12-04)

The hardware team's proposed ESP32-S3 + 2× PCA9685 + 24 MOSFET ERM output architecture is recorded in:
- `hardware-profiles.md` §4.3;
- the roadmap (Phase 5B stays next; hardware-aware simulation is a future candidate);
- the risk register (R-16 to R-19);
- `simulation-limitations.md` §3.

This is documentation only: no code, contracts or accepted behaviour changed, and PCA9685 simulation is not implemented. The Phase 5A acceptance process continues unchanged.

# Performance and Experimentation Laboratory (Phase 5A)

**Status:** implemented and tested locally. Not independently approved.
**Scope:** performance only. Nothing here measures perceptual or tactile effectiveness, and a faster configuration is
not a better tactile mapping. All measurements are **desktop measurements of the host that ran them**. They are never
Raspberry Pi CM4 performance; Phase 5B adds container resource limits.

Code:
- `backend/medt_sim/perf/`: `stats.py`, `resources.py`, `live.py` and `experiments.py`;
- instrumentation in `vision/`, `engine.py`, `comms/runtime.py` and `integration.py`;
- the Performance lab workspace in `frontend/src/workspaces/PerformanceWorkspace.tsx`;
- the baselines in `scripts/run_baselines.py`.

## 1. Instrumentation inventory

| Layer | Already present before 5A | Added in 5A |
|---|---|---|
| Vision | `stage_ms`: preprocess, edge_density, dis_flow, flow_aggregation, motion_compensation, combined_strategy, total. Frame age at processing/publish. Accounting (captured/completed/superseded/discarded/failed). Throughput window. | Sub-stages: `resize`, `grayscale` (within preprocess) and `canny`, `edge_aggregation` (within edge_density). `acquire` (source read: decode, synthesis or grab). `jpeg_encode` and `publish_serialize` per publication. All are carried on the engine events and kept in the session's 10 s rolling stats. |
| Classification | Counters: frames classified, actionable/non-actionable, failed, superseded, transmitted. | Per-frame `classify` (normalization + classification; normalization is **not separable** without changing the tactile component), `export` (actionability check + wire states) and `classification_total`. Category and wire-state distributions per experiment. |
| Communications | Full packet accounting (generated, enqueued, delivered, accepted, rejected, dropped, incomplete, unresolved, applied, bytes, FIFO). | `packet_encode` (V1 raw frame + COBS) per generated packet, in a bounded 4096-entry deque. `vt_enqueue_us`/`vt_delivered_us` on receiver-applied entries. |
| Virtual time | `vt_applied_us`. | Derived virtual components: transport (enqueue → delivered), receiver window (delivered → applied, **native legacy only**) and enqueue → applied. |
| ERM | Applications, skipped, expiry, segments. | `motor_apply` (apply_wire_states) and `motor_advance` (advance_to) wall time. Committed segments, max expired channels and explicit-off applications per experiment. |
| Resources | psutil process CPU/RSS (1 Hz). | Backend and native children measured separately, thread count, `cpu_times` window averages and the experiment environment record. |

Events flow through one `EventBus` (installed as `Engine.event_sink` and `IntegrationCoordinator.event_sink`). Live metrics and a running experiment subscribe to it. With no subscriber, an event costs one function call. A failing subscriber is logged and never affects the producer.

## 2. Metric definitions

Every metric in an experiment record has a definition in `definitions.metrics` covering what it measures, its clock, start, end, unit and what one sample is. Two clocks are kept strictly apart:

- **Wall clock:** `time.perf_counter_ns` (monotonic, host). Used for vision stages, classification, packet encoding and motor computation.
- **Comms virtual time:** integer µs from 0 per comms session. Used for transport and receiver timing.

No end-to-end camera-to-motor latency is computed: the two clocks are not related.

**`virtual_receiver`** is reported only for the native legacy profile. There it is the host observation window (`firmware_consumed_by_window_end`), **not** physical firmware latency. The experimental receiver applies at the exact delimiter arrival, so delivery and application coincide. The only difference is that `vt_delivered_us` is rounded up to the next integer µs, which is quantization, not latency. It is therefore reported as unavailable for that profile.

Rates are counts divided by the **actual** measured elapsed time, never the configured duration (`definitions.rates`).

## 3. Statistics

- **Statistics reported:** count, min, max, mean, p50, p95, p99 and std.
- **Percentiles:** linear interpolation between closest ranks (numpy `method="linear"`, Hyndman–Fan type 7).
  - Example: for 1..10, p95 = 1 + 0.95·9 = 9.55.
- **Standard deviation:** sample standard deviation (ddof = 1). It is unavailable below 2 samples.
- **Unavailable is never zero.** An empty metric has `count` 0 and every statistic `null`. `None` and NaN inputs are dropped, not zeroed.
  - Example: motion compensation off → `motion_compensation` is unavailable.
- **Bounded memory.** Each experiment metric is a seeded reservoir (Vitter's algorithm R) of 5000 values.
  - Up to 5000 values the summary is exact.
  - Beyond that it comes from a uniform sample and is labelled `approximate: true`; `offered` keeps the true count.
  - At 30 fps a 120 s run produces 3600 frames, so the default limits stay exact.
- **Live views** use the existing 10 s rolling windows (`RollingStat`). These are rolling, not cumulative, and are labelled as such.

## 4. Resource measurement and CPU conventions

**Boundary.** Measured:
- the backend Python process (all threads: vision, coordinator, comms, publisher, HTTP server);
- separately, native firmware host children (`medt_fw_host`, legacy profile only).

The browser is **not** measured, and whole-host utilization is never labelled as pipeline utilization.

**CPU conventions:**

| Field | Meaning |
|---|---|
| `cpu_pct_one_cpu` | Percent of **one** logical CPU (psutil convention). It can exceed 100 when several cores are busy. |
| `cpu_equivalents` | `cpu_pct_one_cpu / 100`, i.e. the number of fully busy logical CPUs. |
| `cpu_pct_host` | `cpu_pct_one_cpu / logical CPUs`, the share of total host capacity. |

**Two sources:**

- `cpu_from_cpu_times` is the primary experiment figure. It is the window average from cumulative user + system CPU seconds between mark A and mark B. It is available in **reduced** mode too.
  - Native CPU is computed only for children alive for the whole window.
- The **sampled** values are periodic psutil samples (default every 0.5 s, full mode only). They provide the time series, peak RSS, thread count, native RSS and FIFO.
  - A native child's first sample has no interval, so it is not a measurement (it is reported as `null`).

**Environment record (`environment`):**
- measurement class `desktop_measured`;
- CPU model, logical and physical CPUs, memory and OS/arch;
- Python, OpenCV (and its thread count), numpy, pydantic, fastapi and psutil versions.

No user names, paths, network identity or tokens are recorded.

## 5. Experiments

### 5.1 Lifecycle and windows

```text
preparing -> warmup -> measuring -> stopping -> completed | incomplete | cancelled | failed
```

1. **Prepare.**
   - The spec is validated against the real contracts (`SimulatorConfig`, `IntegrationConfig`) when it is queued, not mid-run.
   - A video input is resolved and hashed (SHA-256 of the content).
2. **Start.**
   - `IntegrationCoordinator.configure_and_start(vision_patch, integration_patch, owner=experiment_id)` configures the vision engine and the integrated session and starts it. All of this is one operation-gate section.
   - The experiment then **owns** the integrated session: integrated and standalone controls are refused (`409 experiment_active`, or `integrated_session_active` for standalone routes) until it stops.
3. **Warm-up.** Nothing is recorded; warm-up frames are excluded from all statistics.
4. **Measure.**
   - The collector records only events of **this run's sessions** between mark A and mark B.
   - Counters are deltas of the sessions' cumulative counters between the marks. The cumulative session totals are reported separately (`cumulative_at_end`).
5. **Stop.** `stop(owner)` stops through the accepted integrated lifecycle. Cleanup is recorded in `cleanup`.
6. **Restore.** The user's previous vision and integration configuration is restored through the gated routes (`cleanup.config_restored`). An experiment's settings never persist as the workstation configuration.

**Statuses:**

| Status | Meaning |
|---|---|
| `completed` | The full window was measured and the trajectory authority is complete. |
| `incomplete` | A window was measured, but one of the following happened: receiver-event history was lost (TD-15); the source ended or the vision session left `running`; or the integrated session errored. An incomplete trajectory is never reported as completed. |
| `cancelled` | User cancel. Partial data is kept and flagged; the remaining queue is cleared. |
| `failed` | Could not start or could not clean up. |

One experiment runs at a time. Experiments are refused (`409 experiment_busy`) while a manual integrated, vision or comms session runs.

### 5.2 Inputs and settings

| Input | Identity | Reproducible |
|---|---|---|
| Synthetic | Generator parameters + seed (hash) | Yes. With realtime playback, *which* frames are processed depends on host timing (latest-frame policy). |
| Recorded video | SHA-256 of the file content (the name is informational). The video content is never exported. | Yes |
| Webcam | Device index | **No.** Labelled non-reproducible and observational. |

**Settings:**
- profile (6×4 experimental / 4×4 native legacy);
- process width, Canny thresholds, DIS preset, compensation, playback;
- strategy and normalization (classification);
- send rate, UART delay/drop/corrupt/truncate and seed (communications);
- motor command timeout;
- warm-up, measurement duration, optional frame limit;
- instrumentation `full` | `reduced`.

**Fault limits.** Truncation probability is capped at 0.2: no unrestricted sustained-truncation runs before TD-13 is fixed.

**Instrumentation modes:**

| Mode | Behaviour |
|---|---|
| `full` | Per-event statistics, distributions, timeline and 0.5 s resource samples. |
| `reduced` | Counters and `cpu_times` only. The live 1 Hz sampler is paused for the run. |

### 5.3 Sequential sweeps

The workspace's sweep varies **one** field over a list of values and queues one run per value. There is no Cartesian product.

Each run is an independent experiment with its own id, sessions, warm-up and result. The queue holds at most 10 runs. Cancel stops the active run and clears the queue.

### 5.4 Comparison

Select two or more stored experiments.

**Differences:**
- They are computed against the first (oldest, baseline) experiment: absolute difference and percentage.
- Percentages are omitted when the baseline is zero or unavailable.
- An unavailable value gives no difference.

**Warnings are raised when any of these hold:**
- the input, warm-up, duration, instrumentation, host, playback or faults differ;
- a run is not `completed`;
- the measured time deviates by more than 25 % from the configured time;
- an input is non-reproducible.

The comparison never declares a winner.

## 6. Results: storage, export, deletion

- **Location.** Results are JSON files `exp-<UTC time>-<id>.json` in `results/experiments/` at the repository root.
  - Set `MEDT_SIM_RESULTS_DIR` to use another directory.
  - `results/` is **gitignored**: experiment outputs are never committed.
- **Bounds.** The store is bounded to 100 results, with the oldest pruned automatically.
- **Writes.** Each result is written atomically (temporary file + replace).
- **Contents of a record:**
  - spec and resolved vision and integration configuration;
  - input identity;
  - environment;
  - measurement policy;
  - metric definitions and units;
  - statistics, counters (window deltas and cumulative totals) and distributions;
  - resource summary and samples (≤ 600);
  - a 1 s timeline (≤ 180 bins);
  - trajectory completeness, status and reason, cleanup;
  - limitations;
  - identities: integrated, vision and comms session ids; classifier, normalization, mapping, motor and vision config ids.
- **Never stored:** camera frames, images, video content, tokens or user paths.

**Export:**
- `GET /api/experiments/{id}/export.json` returns the full record.
- `GET /api/experiments/export.csv?ids=a,b&table=summary|stages|samples|timeline` returns a CSV:
  - `summary`: one row per experiment;
  - `stages`: one row per metric with unit, clock and all statistics;
  - `samples`: resource samples;
  - `timeline`: per-second frame counts and mean processing time.

**Deletion:**
- delete a result from the history table (`DELETE /api/experiments/{id}`); the running experiment cannot be deleted;
- or delete files from `results/experiments/`;
- or remove the whole directory.

## 7. API

Mutations require the control token (ADR-0012). Observation routes never take the operation gate and never block on an experiment.

| Route | Purpose |
|---|---|
| `GET /api/perf/live` | Live snapshot: current session/experiment ids, live flag, vision performance, rolling classification/virtual/motor stats, comms counters and FIFO, last resource sample, bounded 1 Hz series (300 points) and definitions |
| `GET /api/experiments` | Active experiment (phase, progress), queue, defaults, options, history |
| `POST /api/experiments/run` | `{"runs": [spec, ...]}`. Validates everything, then queues. `409 experiment_busy` if a manual session runs or the queue is full; `422` for an invalid spec |
| `POST /api/experiments/cancel` | Cancels the active run and clears the queue |
| `GET /api/experiments/{id}` / `DELETE` | Result / delete (`409 experiment_active` for the running one) |
| `GET /api/experiments/{id}/export.json` | JSON export |
| `GET /api/experiments/export.csv` | CSV export |
| `GET /api/experiments/compare?ids=a,b,...` | Comparison |

No new WebSocket was added: the workspace polls at 1 Hz.

**Ownership errors** while an experiment runs:
- `/api/integrated/*` mutations return `409 experiment_active`;
- standalone routes return `409 integrated_session_active` (unchanged Phase 4B.1 gate).

## 8. Workspace (Performance lab)

| Section | Content |
|---|---|
| A Live cards | Capture/processing fps, vision mean, classification/send/application Hz, backend CPU (% of one CPU), backend and native RSS, superseded, packet outcomes, FIFO, virtual enqueue→applied. Each card says **rolling**, **cumulative (session)** or **latest sample**; missing values say **unavailable**. Header: live or "nothing running", experiment id, integrated session id, "desktop measured · not CM4". |
| B Stage timing | n, mean, p50, p95, p99 and max per stage, sub-stages indented, a relative bar of the mean, and unavailable stages dimmed. Virtual components are on a separate line labelled comms clock. |
| C Time series | Small multiples, one metric and one axis each (no dual axes). Bounded 300-point 1 Hz series. Gaps for unavailable values; hover crosshair with value and time. Labelled historical when nothing runs. |
| D Configuration | All experiment settings and a one-field sequential sweep. |
| E Controls and progress | Phase (warm-up marked as excluded), measured time and frames, progress bar, queue, cancel. |
| F History | Stored results with status, conditions, key metrics, JSON export and delete. |
| G Comparison | Values per experiment, differences against the baseline, differing conditions and warnings. |
| H Export | CSV export for the selected experiments (summary, stages, samples, timeline). |

## 9. Desktop baselines (measured 2026-12-04)

**Host: AMD Ryzen AI 9 HX 370 w/ Radeon 890M · 24 logical CPUs · Windows 11 · Python 3.14.2 · OpenCV 5.1.0 (24 threads).**
- Run with `scripts/run_baselines.py --warmup 2 --measure 15 --repeats 3`, in-process, sequentially in one backend process.
- Input: synthetic `global_translation`, 640×480, 30 fps, realtime playback.
- Unless stated: 6×4 experimental profile, width 320, `combined_table`, 20 Hz, compensation off, full instrumentation, clean UART.
- These are **desktop measurements, not CM4.**
- CPU is the `cpu_times` window average for the whole backend process, in % of one logical CPU.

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

**Per-stage means (ms, wall clock) from the same runs:**

| run | Canny | DIS | motion aggregation | compensation | acquire | motor advance (mean / max) |
|---|---|---|---|---|---|---|
| width 160 | 0.72 | 0.19 | 0.56 | unavailable (off) | 2.51 | 0.08 / 0.32 |
| width 320 (A) | 1.21 | 0.43 | 0.69 | unavailable (off) | 2.27 | 0.08 / 1.03 |
| width 640 | 1.37 | 1.55 | 2.11 | unavailable (off) | 2.40 | 0.08 / 0.20 |
| compensation ORB homography | 1.07 | 0.42 | 0.68 | **10.53** | 3.19 | 0.08 / 0.27 |
| native legacy 4×4 (B) | 1.05 | 0.48 | 0.69 | unavailable (off) | 1.58 | n/a (no modeled motors; LEDs observed) |

**Observations (descriptive only):**

- **Throughput saturates at the source.** Every configuration processed about 30 fps and applied 19–20 commands/s (20 Hz send, latest-valid). Superseded fraction was 0 everywhere: at this source rate the host never fell behind.
- **Width.**
  - Vision mean was 2.44 ms at width 160, 2.95 ms at 320 and 5.78 ms at 640; p95 was 3.23, 3.51 and 8.02 ms.
  - From 320 to 640, DIS and motion aggregation grow about 3×.
- **Strategy.**
  - Edge-only, motion-only and combined differ in classification cost (about 2.8–3.4 ms mean).
  - Vision cost does not depend on strategy, because both extractors always run. That is the Phase 1 architecture, unchanged.
- **Compensation.** ORB homography adds about 10.5 ms per frame (vision mean 13.4 ms, p95 17.5 ms) and raised backend CPU from about 88 % to 217 % of one CPU.
- **Native legacy.**
  - Classification is cheaper (1.05 ms; 16 patches, legacy mapping).
  - The native child used 5.3 MiB RSS and less than 1 % of one CPU.
  - Receiver window (host observation window): mean 49.7 ms, about one send period. It is **not** firmware latency.
- **Virtual time.** For the experimental receiver, enqueue → applied was 1649 µs, the UART serialization time of the frame at the configured baud. It is constant because the UART is clean.
- **Memory.**
  - Peak RSS rose from 82 to about 250 MiB over the sequence. The jump came with the compensation run and RSS then stayed there; this is the same process across runs.
  - This is not evidence of a leak, and it is not investigated further here. Process RSS does not return memory eagerly.
- **TD-07.** Motor advance averaged about 0.08 ms per poll (max about 1 ms) at 20 Hz. No measurement here justifies the closed-form step.
- **CPU run-to-run variation is large.** The same configuration (A, C 320, D combined, E none and the O runs are equivalent) ranged from 88 % to 133 % of one CPU. Treat CPU differences below about ±25 % as noise on this host.

**Instrumentation overhead** (full vs reduced, 3 interleaved repeats each):

- full    processing fps: 30.03 ± 0.01 (n=3, values [30.04, 30.02, 30.03])
- full    CPU % (1 CPU): 110.87 ± 12.18 (n=3, values [121.53, 113.48, 97.6])
- reduced processing fps: 30.07 ± 0.02 (n=3, values [30.06, 30.06, 30.09])
- reduced CPU % (1 CPU): 116.30 ± 5.48 (n=3, values [115.81, 122.01, 111.08])

- No overhead is distinguishable at this repeat count: the difference is smaller than the run-to-run spread.
- Processing fps is source-bound in both modes. No statistical significance is claimed.
- `reduced` also pauses the 1 Hz live sampler, which does not run in the in-process baseline script at all.

Raw results: `results/baselines/` (16 JSON files, gitignored, not committed).

## 10. Limitations

- Desktop host measurements only, with no CM4 model. Absolute numbers depend on the host, its power plan and background load.
- Realtime synthetic playback is paced at 30 fps, so processing fps saturates at the source rate. Stage times, not fps, show the cost differences.
- Normalization is not separable from classification.
- Wall and virtual clocks are separate; there is no end-to-end latency.
- The backend measurement includes the HTTP server and publisher threads. The browser is not measured.
- Short runs (15 s) and few repeats: differences of a few percent are within run-to-run variation. No significance is claimed.

# Performance and Experimentation Laboratory (Phase 5A, corrected in 5A.1)

**Status:** implemented and tested locally. Not independently approved. Phase 5A.1 corrected the measurement window,
trajectory reporting, live-metric session scoping, JPEG timing, bounded packet statistics, configuration restore,
experiment ownership, cancellation, result provenance and ordering (§5.5, `phase-05a1-handoff.md`).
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
| Communications | Full packet accounting (generated, enqueued, delivered, accepted, rejected, dropped, incomplete, unresolved, applied, bytes, FIFO). | `packet_encode` (V1 raw frame + COBS) per generated packet, in a bounded 4096-entry history. 5A.1: each entry carries a sequence number and the session counts every encode (`encode_count`), so a reader detects entries that left the history unread. `vt_enqueue_us`/`vt_delivered_us` on receiver-applied entries. |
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

**`jpeg_encode`** (5A.1) is a sample only when JPEG preview encoding was actually performed. With
`visualization.send_images` off nothing is encoded, so nothing is timed. Experiment stage statistics carry a
`status`: `measured`, `disabled` (switched off by the applied configuration: JPEG previews, motion compensation, combined
strategy), `not_applicable` (for example `virtual_receiver` on the experimental profile) or `not_observed` (enabled but no
sample in the window).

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
- **Live session scope (5A.1).** The coordinator-side rolling statistics (classification, virtual time, motors) belong
  to ONE integrated session. They reset when a new session's first event arrives; late events of any other session are
  ignored (`ignored_events`). When that session is no longer current, `/api/perf/live` reports
  `rolling_session.current = false` with a note, and the workspace labels them **historical (previous session)**.
  Idle series points carry no classification or virtual timing.
- **Packet encode population (5A.1, corrected in 5A.2).** The population uses the SAME membership rule as every other
  observation: an encode is in the window iff its producer timestamp (encode completion) lies in [A, B]. The runner
  reads the bounded history (every ~50 ms) with sequence numbers. Encodes are recorded in sequence order with
  non-decreasing timestamps, so an unread sequence range lies between the timestamps of its neighbours:
  - `offered` = in-window encodes read (`observed`) + unread ranges bracketed inside the window
    (`history_missed_in_window`). It is never a counter delta (a counter read just after a mark's clock read is not
    the same interval);
  - `boundary_excluded` = encodes read but outside [A, B] (not history loss); `history_missed_outside_window` = unread
    ranges wholly outside;
  - an unread range straddling a boundary is `history_missed_unattributable`: then `offered_exact` is false, `offered`
    is a lower bound and `offered_upper_bound` the upper bound; no exact count is invented;
  - `count` (retained) ≤ `observed` ≤ `offered`. `approximate` is true when the reservoir sampled, an in-window encode
    was unread, or the population is not exact. `population` says what the statistics describe; JSON and the stages
    CSV carry the same `offered`/`approximate`/`population`.
  At accepted send rates (≤ 60 Hz) nothing is unread; the comms counter `encode_count` remains in
  `counters.comms` as an ordinary mark-to-mark counter delta.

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
2. **Admission and ownership (5A.1).** When a queue is admitted the runner acquires **experiment ownership** from
   the coordinator (`acquire_experiment`, decided under the operation gate together with the idle precheck). It holds
   it through preparation, every run, every Stop and every configuration restore, and releases it only when the
   queue's last run has restored the workstation. While held, every standalone and integrated state change is
   refused with `409 experiment_active` (vision, comms and integrated config; vision/comms/integrated start, stop,
   pause, resume, restart). Observation is never blocked. The gate itself is not held for the run.
3. **Start.** The workstation configuration (vision, standalone comms, integrated) is captured. Then
   `configure_and_start(vision_patch, integration_patch, owner)` configures and starts the session in one
   operation-gate section. The **applied** configuration is read back from the runtime immediately afterwards.
4. **Warm-up.** Excluded from all statistics.
5. **Measure.** Mark A and mark B are taken (each while the vision session's accounting lock is held, so counters
   and the membership boundary agree to within one in-flight frame). Counters are deltas between the marks; the
   cumulative session totals are reported separately (`cumulative_at_end`).
6. **Stop.** `stop(owner)` stops through the accepted integrated lifecycle and joins every producer. A start
   failure that left a retained session is stopped too. Cleanup is recorded in `cleanup`.
7. **Finalize.** Buffered observations are assigned to the window by producer timestamp (§5.5).
8. **Restore and verify.** The captured configuration is put back through the gated routes (still under ownership)
   and compared with what was captured. `cleanup.config_restored` is `true` only if all three parts match;
   otherwise `config_restore.mismatched` and `errors` say what did not.

**Statuses:**

| Status | Meaning |
|---|---|
| `completed` | The full window was measured and the trajectory authority is complete. |
| `incomplete` | A window was measured, but one of the following happened: receiver-event history was lost anywhere in the session, including warm-up (TD-15, §5.5); the source ended or the vision session left `running`; the integrated session errored; or collection could not be confirmed complete. An incomplete trajectory is never reported as completed; valid performance statistics are kept. |
| `cancelled` | User cancel. Partial data is kept and flagged; the remaining queue is cleared. A new Run is refused (`409 experiment_busy`) until the cancelled run has stopped and restored. |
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

Each run is an independent experiment with its own id, sessions, warm-up and result. The queue holds at most 10 runs. Cancel stops the active run and clears the queue. Ownership is held across the whole sweep: no manual operation can slip in between two runs.

### 5.4 Comparison

Select two or more stored experiments.

**Differences:**
- They are computed against the chronologically oldest selected experiment (the baseline), whatever order the ids were given in: absolute difference and percentage. Chronology is `order.started_ns` (run start, `time.time_ns`) plus a process sequence; the random id suffix never decides it.
- Percentages are omitted when the baseline is zero or unavailable.
- An unavailable value gives no difference.

**Warnings are raised when any of these hold:**
- the input, warm-up, duration, instrumentation, host, playback or faults differ;
- a run is not `completed`;
- the measured time deviates by more than 25 % from the configured time;
- an input is non-reproducible.

The comparison never declares a winner.

### 5.5 Measurement integrity (Phase 5A.1)

**Window membership.** An observation is in the measurement window iff it belongs to this run's sessions and its
PRODUCER timestamp lies in [mark A, mark B] (wall clock, `time.perf_counter_ns`, both ends inclusive):

| Observation | Timestamp used |
|---|---|
| vision frame stages, frame age | frame completion (`end_ns`) |
| acquisition | read completion (`t_ns`) |
| JPEG / publish serialization | publication commit (`t_ns`) |
| classification, motor application, motor advance | coordinator completion (`t_ns`) |
| packet encode | encode completion |

Callback delivery time never decides membership. The collector buffers this run's observations (bounded at 250 000;
overflow makes collection incomplete) and assigns them to the window only after Stop has joined every producer.
Event sinks are synchronous, so everything produced before Stop has been delivered by then. A late-delivered eligible
sample is included; a late warm-up or teardown sample is excluded. `measurement.window_ns` records A and B, and
`measurement.collection` records the rule, buffered / in-window / excluded counts and `complete`. Counters (rates) are
deltas between the marks; `frames_in_window_by_membership` is the membership count, and the two agree to within one
in-flight frame per boundary.

**Resource boundaries.** CPU and resource readings are separate clock reads, not the frame marks themselves:
`cpu_from_cpu_times` uses `cpu_times` read at the end of each mark (after the vision, integrated and comms counter
reads, typically well under a millisecond after the mark's timestamp), and the periodic samples run on their own
schedule. Their effective boundaries can therefore differ slightly from [A, B]. `resources.sampling_window` records
the actual sample count and first/last sample offsets; resource monitoring was not redesigned.

**Trajectory.** `measurement.trajectory` keeps the integrated `complete` contract (whole-session authority: no lost
receiver-applied history) and splits losses by the phase in which the coordinator detected them: `lost_warmup`,
`lost_measurement`, `lost_teardown`, `lost_session_total` (`lost_events` is the Phase 5A name for the session
total). Any loss makes the run `incomplete`; lost applications are never fabricated; the valid performance
statistics are kept.

**Cancellation (5A.2: synchronized with terminal-result commitment).** Each run has its own cancellation event.
Cancel always clears the queued successors (`removed_from_queue`). For the ACTIVE run, Cancel and the worker's
terminal-result commitment (`_commit_locked`) are decided under the same runner lock:
- if the run's terminal outcome is not yet committed, the cancellation is acknowledged (`cancelled_active`) and the
  stored outcome is `cancelled` — even if mark B, teardown or restoration had already happened. A run that would
  otherwise be `completed` or `incomplete` keeps its measurement; `cancellation {acknowledged, phase,
  status_without_cancellation}` records it. A run that `failed` stays `failed` with the same record;
- if the outcome is already committed, Cancel does not acknowledge it: `cancelled_active` is `null` and
  `not_cancelled {id, reason}` says the outcome was already committed (the queue is still cleared).
The stored status is the one the API, history, JSON, CSV and comparison warnings all show. A Run submitted while an
acknowledged cancellation is still being carried out is refused (`409 experiment_busy`). The active phase reads
`committed` between commitment and the end of the run.

**Failure precedence (Phase 5A closure).** An operational failure of the integrated session (native host EOF, comms,
vision or coordinator error) observed before the run honours a Cancel is never erased by it. The run keeps the
status it would have without the Cancel: `failed` in warm-up, `incomplete` in measurement. The diagnostic is kept in
`reason` and `operational_failure`, and `cancellation.failure_preserved` records the acknowledged Cancel.

**Provenance.** The configuration validation before queueing uses the runtime's own merges (`Engine` deep merge,
`merge_integration_config`, which is also what `PATCH /api/integrated/config` uses). The record stores what the
runtime actually applied. Note: the integrated merge is one level deep, so an experiment's
`normalization: {"edge": {...}}` replaces the whole `edge` range, and fields it omits take their defaults. The
`applied` record shows exactly that.

## 6. Results: storage, export, deletion

- **Location.** Results are JSON files `exp-<UTC time>-<id>.json` in `results/experiments/` at the repository root.
  - Set `MEDT_SIM_RESULTS_DIR` to use another directory.
  - `results/` is **gitignored**: experiment outputs are never committed.
- **Bounds.** The store is bounded to 100 results; the chronologically oldest are pruned automatically.
- **Ordering (5A.1).** History, pruning and comparison all use the same key: `order.started_ns` + sequence.
  Results written before 5A.1 have no `order`; they stay readable and are ordered by `started_utc` (second
  resolution) with the result file's modification time as tie-breaker (`order_effective.basis` says which).
- **Writes.** Each result is written atomically (temporary file + replace).
- **Contents of a record:**
  - spec (fields of other source kinds omitted), the `requested` patches and the **`applied`** configuration read
    back from the runtime after start: vision (active source only), integrated (with the session's normalization)
    and comms. Identities (classifier, normalization, mapping, motor, vision config ids) come from the session and
    agree with `applied`;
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
  - `stages`: one row per metric with unit, clock, `status`, `offered`, all statistics, `approximate` and `population`;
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
| A Live cards | Capture/processing fps, vision mean, classification/send/application Hz, backend CPU (% of one CPU), backend and native RSS, superseded, packet outcomes, FIFO, virtual enqueue→applied. Each card says **rolling**, **cumulative (session)**, **latest sample** or (5A.1) **historical (previous session)** for rolling statistics of a session that is no longer current; missing values say **unavailable**. Header: live or "nothing running", experiment id, integrated session id, "desktop measured · not CM4". |
| B Stage timing | n, mean, p50, p95, p99 and max per stage, sub-stages indented, a relative bar of the mean, and unavailable stages dimmed. Virtual components are on a separate line labelled comms clock. |
| C Time series | Small multiples, one metric and one axis each (no dual axes). Bounded 300-point 1 Hz series. Gaps for unavailable values; hover crosshair with value and time. Labelled historical when nothing runs. |
| D Configuration | All experiment settings and a one-field sequential sweep. |
| E Controls and progress | Phase (warm-up marked as excluded), measured time and frames, progress bar, queue, cancel. |
| F History | Stored results with status, conditions, key metrics, JSON export and delete. |
| G Comparison | Values per experiment, differences against the baseline (the chronologically oldest selected run, in the backend's history order), differing conditions and warnings. |
| H Export | CSV export for the selected experiments (summary, stages, samples, timeline). |

## 9. Desktop baselines (measured 2026-12-04, PRELIMINARY: before the 5A.1 corrections)

> **Preliminary, before 5A.1 corrections.** These figures were produced with the Phase 5A window, which admitted
> observations by callback delivery time. On this host the effect on the vision statistics was small (in the
> delayed-callback reproduction the mean moved by about 0.03 ms), but no general contamination percentage is
> claimed. The corrected comparison is in `phase-05a1-handoff.md` §6.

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

## 11. Constrained runs (Phase 5B)

Containers and constrained experiments are run by the host launcher `scripts/medt_container.py` (see `docker.md`,
`container-profiles.md`, ADR-0015). The Laboratory reads the records it writes (`results/constrained/<id>/record.json`,
`MEDT_SIM_CONSTRAINED_DIR`) and imports records from other machines. Since ADR-0017 it can also start the launcher for
the embedded workload ("Start a run", below).

- **API.** `GET /api/constrained` (summaries), `GET /api/constrained/{id}` (full record),
  `GET /api/constrained/compare?ids=`, `GET /api/constrained/export.csv?ids=`, and `POST /api/constrained/import`.
  Import is token-protected like every POST; it alone accepts up to 16 MiB, every other POST keeps 64 KiB.
- **Start a run (ADR-0017).** Only when the server was started with `--allow-container-launch`
  (`MEDT_SIM_ALLOW_CONTAINER_LAUNCH=1`, `run_windows.ps1 -AllowContainerLaunch`); never inside a container.
  - Routes: `GET /api/constrained/launch` (state, live usage, options), `GET /api/constrained/launch/preflight`
    (Docker reachable, image present and recent enough), `POST /api/constrained/launch` (202, a `LaunchSpec`),
    `POST /api/constrained/launch/cancel`. POSTs need the token; one run at a time (409 `launch_busy`).
  - Targets: a resource profile (`cm4_budget`, ..., or custom CPUs/memory), a hardware configuration (saved or a
    shipped `examples/hardware` Docker example; the launcher derives the limits and receiver), or a local process (no
    container, no limits; for machines without Docker). Input: a synthetic scene or a video from the media folder.
  - While it runs, the run holds experiment ownership: standalone and integrated sessions, Laboratory experiments and
    hardware activation are refused (409), and a launch is refused while any of them runs. The panel shows the phase,
    frame counts, limit verification and the container's CPU and memory (external monitor, 0.25 s).
  - Cancel sends `cancel` to the launcher, which stops and removes the container; the record says `cancelled`.
- **Previous runs: compare, export, delete.** Tick runs in the list, then use the toolbar above it: Compare (two or
  more), Export CSV, record JSON (one), **Delete** and Import record. When the toolbar scrolls off the screen while the
  list is still showing, the same actions (with the number selected and "clear") appear in a footer pinned to the
  bottom of the screen. Delete asks for confirmation in place (no pop-up) and removes each selected run's whole folder
  (`record.json`, results, logs and `frames.jsonl.gz`) from this computer; it cannot be undone. The run being launched
  cannot be deleted (`409 run_active`). `DELETE /api/constrained/{id}` needs the control token like every DELETE.
- **Frames (ADR-0017).** Runs started from the dashboard keep a per-frame record (`frames.jsonl.gz`, about 0.35 KiB
  per frame; every frame for the first 600 s, the rest counted). The record is saved in the run's own folder,
  `results/constrained/<run id>/`, next to `record.json`, so it stays available after the server restarts and in any
  later session; a run is offered as "view frames" only while that file exists. "view frames" in the list of previous
  runs, or after a run, opens the viewer directly under *Start a run*, above the list:
  - timelines of processing time, CPU and memory (per frame from the workload's own readings: the container's cgroup
    inside a container, the process otherwise), with the external samples as dots; click to go to a frame;
  - step, play at the recorded pace, jump to the slowest frame or the next superseded one;
  - the input frame rebuilt on the host with the 24 (or 16) patches, their category and motor state; **verified** only
    when its fingerprint matches the one recorded during the run;
  - stage timings, CPU over the 250 ms ending at the frame and since the previous frame, memory, the nearest external
    sample with its time offset (never interpolated), the patch table and the V1 packet bytes.
  - Routes: `GET /api/constrained/{id}/frames`, `.../frames/{i}`, `.../frames/{i}/image` (JPEG; `X-Frame-Verified`
    is `verified` or `mismatch`; 409 when the input cannot be rebuilt, for example a changed video).
- **Limits shown (Phase 5B.1).** Each run shows the requested limits, Docker's configured limits and the
  kernel-observed limits separately, with the verification state (`verified`, `MISMATCH`, `NOT verified`). Kernel
  values are labelled "effective" only when verified. Runs that are not valid constrained trials (not completed,
  mismatched or unverified limits) are marked "diagnostic only" in the table and in comparisons.
- **Workspace ("Constrained runs" panel).**
  - Each row shows: workload boundary (embedded workload, complete simulator, limit check, truncation endurance),
    execution (container or local desktop), benchmark mode, profile, verification status, architecture (and
    emulation), FPS, total latency, CPU equivalents and share of quota, throttling, memory and resource events.
  - Selecting a run shows its hardware execution context and resource utilization.
  - Comparing runs lists every difference (boundary, execution, mode, profile, architecture, input,
    instrumentation, receiver profile, width, compensation, OpenCV threads, verification) and warnings. Examples:
    different workload boundaries; real-time results are source-limited; unverified limits; incomplete runs;
    emulation; never CM4.
- **Rates.**
  - Embedded `throughput`: `fps` = completed / elapsed (acquisition included); `processing_only_fps` = completed /
    sum of per-frame processing times.
  - Embedded `realtime`: `fps` = frames completed in the window / the ACTUAL window. The window starts at
    start + `warmup_s` and ends at the earlier of start + `warmup_s` + `measure_s` and the actual (monotonic) end
    of the run: cancellation, input exhaustion and the cap shorten it (Phase 5B.1). `requested_measure_s` and
    `elapsed_s` are both recorded, plus `end` (`window_end`, `cancelled`, `input_ended`, `max_duration`, `error`).
    Process CPU uses the interval between its own two CPU readings. It is source-limited.
  - `max_duration_s` (both modes) bounds warm-up + measurement from the moment the input is open; start-up and
    result writing are outside it. Reaching it before the target is `incomplete` with the partial window kept.
    Real-time membership ends at the deadline. `duration` records `processing_elapsed_s`, `deadline_exceeded`,
    `deadline_overshoot_s` (processing past the deadline, e.g. an in-flight frame), `frame_completed_after_deadline`
    and `teardown_s` (closing the input, not budgeted) separately.
  - **Terminal outcome (Phase 5B.3, `embedded.Events`, shared by both modes).** The loops only record monotonic
    event times (`duration.events_s`: measurement start, scheduled measurement end, deadline, cancellation and its
    basis, success, input end, processing end, terminal commitment). The outcome is selected once, after processing
    has stopped, from their order:
    - an operational failure is `failed` whatever else happened (existing semantics);
    - success counts only if at or before the deadline. Throughput success = the last frame completed. Real-time
      success = the scheduled measurement end if no frame was in flight then, otherwise the completion of the frame
      that was in flight. A scheduled end alone is not success while required processing is outstanding;
    - the deadline is an event only if processing was still running after it;
    - cancellation counts at its RECEIPT time. The container entry point timestamps SIGTERM/SIGINT through a
      wakeup-fd watcher thread, because Python's own handler would only run after an in-flight OpenCV call. When the
      receipt time is unknown, only the time processing stopped is used (`cancel_basis`), never an invented earlier
      time;
    - finite input exhaustion is `incomplete` (`input_ended`). In real time, the capture thread timestamps the read
      that returned no frame, even while a frame is in flight. That earliest observed time is collected after the
      capture thread stops and before selection, so a window end cannot hide an earlier exhaustion. A read ending
      after shutdown began (cleanup) is not exhaustion;
    - the earliest event wins. Equal timestamps resolve as success, then deadline, then cancellation, then input
      end: success exactly at the deadline is within budget, and a cancel received exactly at the deadline does not
      precede it. A cancel received after the deadline, after success, or after terminal commitment changes nothing.
  - Complete simulator: the Laboratory's own `processing_fps`.
  - Latency: embedded = per-frame total (pipeline + classify + export + V1 encode); simulator = the vision pipeline
    total only. They are not the same work: compare stage rows (Canny, DIS) instead.
- **TD-20.** The external container monitor measures the whole cgroup from outside and adds no instrumentation to
  the measured workload process (the embedded workload has no HTTP server, publisher or live sampler). It still
  costs the host and Docker VM something: daemon stats requests, `docker exec` cgroup probes (inside the
  container's cgroup), log reads and, in Mode A, HTTP polling of the lab.

## 11a. Hardware provenance (Phase 6A)

Every experiment record carries a `hardware` block with:

- the configuration and its `config_id`;
- the nominal module and the requested budget (`describe`);
- the execution class, with a note on what is enforced;
- the output profile, and `output_evidence: modeled`;
- `cv_threads` {requested, applied, auto_default};
- the transport status, when one is connected.

Experiment specifications accept `output` (`direct_erm` | `dual_pca9685`). legacy16 always uses no motor stage.

Comparisons list `hardware`, `execution`, `cv_threads_applied` and `output` as conditions. They warn that a
virtual-desktop configuration does not enforce its budget. The CSV export adds the hardware columns.

The labels are:

- *virtual desktop* (nothing enforced);
- *constrained container* (verified limits, launcher records);
- *ARM64 emulated*;
- *physical device* (deployment runner output on the Pi);
- *modeled output*;
- *confirmed output* (only what was observed on hardware).

## 12. Phase 5C: optimization and evaluation (`phase-05c-handoff.md`)

- **Optimization.** Configuration identities and wire-state commands are memoised per frozen instance
  (`tactile/contracts.py`). `experimental24` classification + export: 3.0 + 1.4 → 1.1 + 0.5 ms per frame in
  `cm4_budget`; total throughput 151.5 → 269.8 FPS (3 matched repeats each). Output is identical (feature replay,
  96 configurations). Vision stages are unchanged.
- **Equivalence check.** `scripts/classification_equivalence.py` replays captured features, because DIS is not
  bit-reproducible between runs (TD-30). Use it for any future classification-path optimization.
- **OpenCV threads.** Keep the default (it follows the CPU quota). Never set more threads than the quota: at 1 CPU,
  4 threads cost 47 % throughput. `--cv-threads 1` is the CPU-efficient choice. The setting is process-global and
  applied once at Mode B workload start.
- **Parameters and compensation.** Width and DIS preset dominate vision cost; Canny thresholds barely affect it.
  Width also rescales motion units (TD-28). `homography_orb` costs 4–9 ms per frame and changes nothing under the
  example normalization (TD-29). Defaults are unchanged.

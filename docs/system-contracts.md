# System Contracts

Status:
- **Phase 2:** the configuration, feature, telemetry and status contracts are implemented in `backend/medt_sim/contracts.py` (authoritative).
- **Original proposals:** §4 entries marked *(Phase 3+)*, and §5-6, §9. Communications, classification and tactile output have since been implemented; where this text differs, the code and the runtime documents (`integrated-runtime.md`, `tactile-components.md`) are authoritative.

## 0g. Phase 3.4 changes

- **Session states.** `starting` (provisional; resources may be acquired), `running`, `start_failed` (startup failed and its rollback left resources unreleased; the session still owns them), `stopping`, `retiring`, `stopped`, `error`.
- **New snapshot fields.** `startup_error` (the original cause), `outstanding` (unreleased resources: native process, open IPC streams, live workers) and `start_permitted`.
- **API.**
  - `POST /api/comms/start` returns **500 `start_rollback_incomplete`** when the rollback is incomplete. It returns the original error code (for example 502 `native_host_failed`) when the rollback released everything.
  - Start returns `stop_timeout` while a previous session still owns resources, and launches nothing.
- **Shutdown.** `CommsEngine.shutdown()` returns `{released, error, outstanding}`.

## 0f. Phase 3.3 changes

- **Native host status.** `native_host` gains `released` (process exited and stdin/stdout/stderr all closed) and `pipes_closed` (`{stdin, stdout, stderr}`, the real stream state).
- **Stop.** Stop succeeds only when the host is released. Otherwise it returns `stop_timeout`, names the open streams, and keeps the session (`retiring`) so it can be retried.
- **Off.** Off reports only on the workers it cancelled (`Off #n: …`). A worker started by a later On is never cancelled or reported by an earlier Off.

## 0e. Phase 3.2 changes

- **Worker entries.** `session.workers[]` entries carry `id`, `state` (`starting` | `running` | `retiring` | `exited` | `start_failed`), `alive` (thread-level truth), `started`, `body_done` and `error`.
  - A worker stays listed until a lifecycle operation confirms that its thread has terminated.
- **New session fields.** `session.worker_log` holds reaped and failed workers. `session.cleanup_errors` holds join and close failures recorded by Stop.
- **Start failure.** A failed `Thread.start()` returns **503 `worker_start_failed`**, and no worker is left registered.
- **Stop.** Stop succeeds only when no owned worker is alive, no tick is in progress and the native child has exited. Otherwise it returns `stop_timeout` (500), the session stays `retiring` and Stop can be retried.

## 0d. Phase 3.1 changes

- **Packet records.** Records are updated as events happen. New fields:
  - `stage`, `applied`, `delivery_delay_us`;
  - `vt_delivered_us` (last byte handed to the receiver, integer µs);
  - `vt_receiver_us` and `receiver_time_basis`;
  - `vt_applied_us`.

  `output_vt_us` was removed. `result` is `null` until the receiver decides. `vt_tx_start_us` and `vt_rx_complete_us` are the *scheduled* exact wire times.
- **Snapshot.**
  - New top-level fields: `in_flight`, `awaiting_receiver`, `last_applied_seq`.
  - Session: `workers: [{id, state, alive}]`, `ticks`.
  - Output: `vt_us` and `last_applied_seq` replace `packet_seq`.
  - `counts` keys: `generated`, `enqueued`, `dropped`, `overflow`, `bytes_enqueued`, `delivered`, `bytes_delivered`, `accepted`, `rejected`, `incomplete`, `applied`, `not_observed`, `failed`, `abandoned`.
- **Endpoints.**
  - `POST /api/comms/advance` (token required) lets one send period pass without generating a packet.
  - 409 `comms_busy` while a continuous worker is retiring, or for a send or advance during continuous mode.
  - `stop_timeout` (500) names a worker that did not retire.

## 0c. Phase 3 changes

- **Comms config contract.** `CommsConfig` (with its nested `UartConfig`) is a Pydantic model exported to `generated.ts`.
  - It holds the profile, `send_hz` (0.5 to 60), pattern, state, patch, seed, `manual_states` and the UART settings.
  - Validation: state values must be one of the nine legacy states; `manual_states` length must equal the profile's patch count.
- **Comms session identity.** Each comms session has a uuid4 `session_id`, separate from vision sessions. Every packet record and snapshot carries it.
- **Packet identity.** A packet is identified by `(session_id, packet_seq)`.
  - `packet_seq` is the host sequence and never wraps.
  - `wire_frame_id` (u16, wraps) is a transport detail only.
  - `command_id` identifies the state-source command.
  - `source_frame` is null until Phase 4 connects classification.
- **Time domains.**
  - Virtual: `vt_enqueue_us`, `vt_tx_start_us`, `vt_rx_complete_us`, `output_vt_us`.
  - Host: `host_enqueue_ns`, `ipc_ms`, `tx_rate_hz_host`.
  - The two are never subtracted from each other.
- **Result vocabulary:** `accepted`, `rejected`, `incomplete`, `dropped`, `overflow`, `accepted_not_observed`, `native_host_failed`.
- **`reason_basis`:** `firmware_observed`, `host_inferred` or `receiver`.
- **Totals vs rates.** Snapshot `counts` are cumulative session totals. `tx_rate_hz_host` uses a 2 s rolling window (`rate_window_s`).
- **Publication.** `/ws/comms` carries a snapshot with `seq` and `generation`. Commits are guarded by generation and session, and lifecycle transitions invalidate them. `output` is null unless the session is current and running.
- **Snapshot types.** The snapshot and packet shapes are hand-written TS (`frontend/src/contracts/comms.ts`). They are guarded by a key-set test against fixtures captured from the real backend.
- **Endpoints.**
  - `GET /api/comms/status` and `/api/comms/config`.
  - `PATCH /api/comms/config` (token required).
  - `POST /api/comms/{start,stop,send}` and `/api/comms/continuous?on=` (token required).
  - `GET /api/comms/packets/{session_id}/{seq}` (bounded history; validated id).

## 0b. Phase 2.2 changes

- `EngineState` adds `stopping` and `retiring`. `retiring` means Stop timed out; the session is still current, its workers are alive and its source is held.
- `LiveMessage.publication_generation` added. `seq` is the cache-commit sequence and `published_ns` the commit time.
- `SessionAccounting` adds `publication_failures` and `publications_discarded`.
- New flow reset reason: `time_basis_changed`.

## 0a. Phase 2.1 changes (summary)

- **Identity:** every frame and publication is identified by `(session_id, frame_id, config_revision)`. `session_id` is a fresh `uuid4().hex` per Start, Restart or source switch, and `frame_id` restarts at 0 per session.
- **FeatureFrame** gains:
  - `continuity_generation`;
  - `time_basis` (`video_pts`, `video_nominal_index`, `synthetic_nominal_index`, `host_monotonic_capture`);
  - `combined_error`.
- **FlowInterval** has `capture_frame_gap`, `source_frame_gap` (nullable), `dt_s` (source basis) and `host_dt_s`.
- **EngineStatus** has `requested_config_revision`, `applied_config_revision` and `workers_alive`. Its `config_revision` field and the capture/processed counters were removed (see accounting).
- **PerformanceSnapshot** has `throughput: ThroughputWindow` (one common window), `accounting: SessionAccounting` (disjoint invariant), `latency_window_s`, `latency_note` and `session_id`. The independent `capture_fps` / `processing_fps` / `dropped_*` fields were removed.
- **LiveMessage** gains `seq`, `published_ns` and `freshness`. New `PublisherError` envelope.
- **CompensationInfo** gains `valid_fraction` and status `invalid_transform`.
- **Config:** `preprocessing.mirror_horizontal` was removed (422 if sent); `visualization.mirror_display` added (presentation only).
- **Errors:** new 422 `invalid_geometry`, 409 `engine_busy`, 500 `stop_timeout`, 403 `forbidden_origin` / `missing_or_invalid_token`, 413 `request_too_large`.

## 0. Phase 2 implementation (authoritative summary)

| Model | Purpose |
|---|---|
| `SimulatorConfig` | Everything the engine uses. `extra="forbid"`; validated on every PATCH; `revision` is server-assigned and increments per accepted change. Sections: `source` (`synthetic` / `video` / `webcam`, `playback`), `preprocessing`, `grid.mode` (`6x4` default, `4x4` legacy), `edge` (Canny), `flow` (DIS preset, `max_frame_gap_s`), `compensation` (`none` / `homography_orb`), `processing.max_fps`, `visualization`, `hardware_profile`, `combined_strategy`. |
| `FeatureFrame` | One per processed frame. It holds: `frame_id`, `session_id`, `config_revision`; source kind, index and time; `capture_ns`, `processing_start_ns`, `processing_end_ns`; `source_size`, `processed_size`, `valid_region`; grid mode, rows and cols; `flow_interval` (`prev_frame_id`, `frame_gap`, `dt_s`) or `flow_reset_reason`; `compensation` (mode, status, matches, inliers, ratio, max shift); `normalization` (units and display scale); `stage_ms`; `patches[]`; optional `combined`. |
| `PatchFeature` | `patch_id`, `row`, `col`, `bounds` (half-open px), `valid_pixels`, `edge_density`, `motion_raw_px`, `motion_raw_px_per_s`, `mean_dx_px`, `mean_dy_px`, `motion_comp_px`, `edge_valid`, `motion_valid`, `motion_comp_valid`. **`null` means not computed; it is never used for zero.** |
| `PerformanceSnapshot` | Measured FPS, stage stats (last, mean, p50, p95, p99, max), frame ages, counts, drops by reason, queue occupancy and capacity, CPU and RSS, `MeasurementProvenance`, hardware profile and note. |
| `EngineStatus`, `SourceInfo` | Engine state machine (`idle`, `running`, `paused`, `ended`, `error`) and source description. |
| `LiveMessage` | WebSocket payload: status, features, performance, base64 JPEG previews (`original`, `gray`, `edges`), subsampled flow vectors (`flow_raw`, `flow_comp`). |
| `CombinedOutput` | Extension-point output (ADR-0010). |

**Frontend validation:**
- `scripts/export_schemas.py` writes `frontend/src/contracts/schema.json` (serialisation mode; defaulted fields are required).
- `npm run gen:types` writes `generated.ts`.
- `backend/tests/test_contracts.py` fails on drift.
- The Vitest fixture `src/test/fixtures/live-message.json` is real engine output.

**Differences from the Phase 1 proposal below:**
- A single `contracts.py` replaces the proposed `simulator/contracts/` package.
- `CapturedFrame`, `PreprocessedFrame`, `RawFlow` and `CompensatedFlow` are internal dataclasses (`SourceFrame`, `Preprocessed`, `FlowResult`, `CompensationResult`), not Pydantic models, because they hold large arrays and never cross the API.
- `PatchFeatures` (6×4 arrays) became per-patch `PatchFeature` records with explicit validity.
- `LogicalState` and later entries are Phase 4.

## 1. Authority rules

| Layer | Authoritative representation | Other representations |
|---|---|---|
| In-process data (frames, features, states, telemetry, config) | **Python Pydantic v2 models** in `backend/medt_sim/contracts.py` (numpy arrays carried as typed fields with validated shape and dtype) | JSON Schema exported from Pydantic (`scripts/export_schemas.py`). The browser uses the exported schema, with a CI check that it is current. No hand-written TS duplicates. |
| Bytes on the wire | **The production encoder and decoder** (`binary-protocol.md`) plus golden fixtures | The simulator's Python codec must reproduce the fixtures byte for byte. C++ sees only bytes. |
| Firmware internal state | The firmware's own globals, read through the native bridge's trace | No re-declared C++ structs on the Python side beyond the trace record. |
| Configuration on disk | JSON files validated by the Pydantic `ExperimentConfig` / `HardwareProfile` | none |

**Rule:** a new field goes into the Pydantic model first. Anything else is derived from it.

## 2. Identity and time

- `frame_id`: uint64 assigned at capture, monotonically increasing per session, never reused. The wire `frame_id` is `frame_id & 0xFFFF` (V1 is 16-bit). The mapping is kept in telemetry.
- `session_id`: UUID per run.
- All timestamps are `time.perf_counter_ns()` (monotonic) relative to the session start, in an `int` nanosecond field with suffix `_ns`. Wall-clock time (`time.time_ns()`) is recorded once per session for correlation only.
- Each stage appends a `StageTiming(stage: str, start_ns, end_ns)` to the frame's trace.

## 3. Canonical patch grid

> Phase 1.1 (ADR-0008): two processing grids, `6x4` (default) and `4x4` (legacy validation), both computed directly. The "reduction" idea in §9 is replaced: the 4×4 mode computes features over 16 patches of the full image. Rotation (`rotation_deg`) is applied before gridding.

- **Grid:** `GRID_ROWS = 6`, `GRID_COLS = 4`, `N = 24`. Index `p = r * 4 + c`, where `r = 0` is the top image row and `c = 0` is the **left of the unmirrored camera image**. This is row-major.
- **Compatibility:**
  - Matches `DIS.py:20-21, 89-107` and `main:…pipeline.py:38-39, 116-119` (C-order flatten).
  - **Does not** match `brightnessThreshold.py` (4×6). That script is legacy for grid purposes, and any reuse goes through a declared translation.
- **Cell bounds:** `np.linspace(0, dim, n+1, dtype=int)`, as in `main:…pipeline.py:111-112`, which covers the full frame. `DIS.py` floor-divides and drops remainder pixels. The DIS adapter offers a `bounds="dis_floor"` compatibility mode for golden comparison and uses `linspace` by default. This is documented as a deviation.
- **Mirroring:** the `main` edge pipeline flips the frame horizontally (`:368`). The simulator never mirrors inside processing. A `display_mirror` flag affects the UI only. The edge-density compatibility test feeds an explicitly flipped frame where needed.
- **Physical mapping is separate:** `PatchToChannelMap` (§9) maps `p` to motor or LED channels. The V1 LED firmware's transpose (`ledIndex = row + 4*col`) lives in that map's LED profile, never in the CV code.

## 4. Contracts

The type notation below is Python. `ndarray[...]` means a validated numpy array.

```text
CapturedFrame
  frame_id: int; session_id: UUID; capture_ns: int
  source: Literal["webcam","video","synthetic","hil_camera"]; source_ref: str
  source_frame_index: int | None          # index within a video file
  image_bgr: ndarray[H,W,3,uint8]
  source_fps: float | None

PreprocessedFrame
  frame_id; capture_ns
  gray: ndarray[h,w,uint8]; bgr_small: ndarray[h,w,3,uint8] | None
  resize: {from_wh, to_wh, mode: "stretch"|"letterbox"|"crop"}   # DIS.py uses "stretch"
  timings: list[StageTiming]

RawFlow
  frame_id; prev_frame_id; dt_ns: int
  flow: ndarray[h,w,2,float32]            # px per frame, OpenCV DIS convention (dx, dy)
  method: "dis"; preset: str; params: dict

CompensatedFlow
  frame_id; method: "none"|"median"|"affine_ransac"|"homography_orb"
  residual: ndarray[h,w,2,float32]
  global_model: list[list[float]] | None  # 2x3 or 3x3
  inliers: int | None; matches: int | None
  status: "ok"|"fallback_raw"|"insufficient_features"
  # fallback_raw MUST be propagated (DIS_SubtractRotation.py:524-527 hides it)

PatchFeatures
  frame_id; grid: "6x4"
  edge_density: ndarray[6,4,float32]      # fraction of Canny pixels, 0..1
  motion_mag: ndarray[6,4,float32]        # mean |flow| (raw or residual), px/frame
  motion_source: "raw"|"residual"
  extra: dict[str, ndarray[6,4,float32]]  # e.g. brightness, sobel
  timings

LogicalState
  frame_id
  levels: dict[str, ndarray[6,4,uint8]]   # e.g. {"edge": 0..2, "motion": 0..2}
  intensity: ndarray[6,4,uint8]           # 0..K-1 (K = 3 for V1, 5 for 5-level preset)
  pattern: ndarray[6,4,uint8]             # pattern id (V1: blink-rate index)
  classifier: str; classifier_version: str
  thresholds_used: dict

TactileCommand
  frame_id; created_ns; valid_until_ns   # staleness deadline
  patch_states: list[int]                 # length N in canonical order, codec-specific values
  codec: "v1_bd_nibble"|"sk17_dense"|...  # explicit, never inferred
  patch_count: int

EncodedPacket
  frame_id; wire_frame_id: int; codec; protocol: "V1"|"SK17"
  raw: bytes; wire: bytes; encoded_ns

DecodedPacket   (from firmware trace, not from a Python decoder)
  wire_frame_id: int | None; accepted: bool
  reject_reason: str | None   # only derivable where the bridge adds a probe (see firmware notes)
  applied_ns: int             # virtual firmware time

FirmwareOutputCommand   (per firmware tick, from mock HAL trace)
  t_us: int; kind: "gpio"|"pca_pin"|"pca_pwm"
  pin_or_channel: int; value: int

ChannelDrive   (derived: duty per physical channel over a window)
  t_us; channel: int; duty: float 0..1; on: bool

VirtualMotorState
  t_us; channel; commanded_duty: float; estimated_speed_frac: float 0..1
  estimated_accel_g: float | None; model: str; model_calibrated: bool

PerformanceSample
  t_ns; fps_in; fps_proc; fps_out
  stage_ms: dict[str, float]; e2e_ms: float; frame_age_ms: float
  queue_depth: dict[str,int]; dropped_frames: int; dropped_packets: int
  cpu_pct: float | None; rss_mb: float | None
  measurement_class: "desktop"|"desktop_constrained"|"estimate_uncalibrated"|"model_calibrated"|"cm4_measured"

HardwareProfile        -> hardware-profiles.md
ExperimentConfig
  name; source; preprocess; flow (DIS preset/params); compensation; features
  normalization: {method: "fixed"|"percentile_frame"|"minmax_frame"|"running", params}
  smoothing: {ema_alpha | None}; hysteresis: {enter, exit} per level
  classifier: {preset: "v1_9state"|"intensity5"|..., params}
  codec; uart: {baud, drop_p, corrupt_p, delay_ms, buffer_bytes}; firmware: {variant}
  motor_model; seed: int
```

## 5. Normalisation and classification presets

| Preset | Source | Behaviour |
|---|---|---|
| `percentile_frame` | `main:…pipeline.py:141-167` | 33rd/67th per-frame percentiles. Production-derived. |
| `minmax_frame` | `brightnessThreshold.py:177-221` | min + {0.35, 0.70}·range, with a low-contrast floor. Production-derived. |
| `fixed` | simulator-specific | Absolute thresholds, so a uniform scene stays LOW. |
| `running` | simulator-specific | EMA of percentiles. |

The `v1_9state` classifier maps two 3-level features into `(b, d)` for the V1 codec. **Which feature plays "brightness" and which plays "depth" in the edge + DIS pipeline is undefined in source** (Q-02). The default mapping is edge → high bits (pattern) and motion → low bits (intensity), and it is configurable.

## 6. State codecs

A codec translates `LogicalState` into a list of `patch_states`. It is an explicit, named, versioned object.

- `v1_bd_nibble`: `(pattern_level << 2) | intensity_level`, levels 0..2. **Production-derived.**
- `sk17_dense`: `a*3 + b`. **Production-derived, but placeholder upstream.**
- `intensity5_experimental`: **simulator-only**. It is not decodable by current firmware, and the UI labels it "no firmware".

## 7. Validation strategy across languages

1. Pydantic is the single source of truth for in-process data, exported as JSON Schema for the browser.
2. Wire bytes are checked by golden fixtures produced by the real encoder and accepted or rejected by the real decoder (`spikes/phase1-protocol-verification/`, promoted in Phase 3).
3. The firmware bridge outputs a line-delimited JSON trace whose record shape is defined once in Pydantic and validated on ingest.

## 8. Ordering of evidence for each frame

`CapturedFrame → PreprocessedFrame → RawFlow → CompensatedFlow → PatchFeatures → LogicalState → TactileCommand → EncodedPacket → (virtual UART) → DecodedPacket → FirmwareOutputCommand* → ChannelDrive → VirtualMotorState`

All records share `frame_id`, or `wire_frame_id` after the UART. The UART adapter records `(wire_frame_id → frame_id)` so latency can be traced end to end.

## 9. Patch-to-channel mapping

```text
PatchToChannelMap
  profile: str                      # e.g. "led_4x4_v1", "erm_6x4_provisional"
  entries: list[{patch: int, channel: int, kind: "led"|"erm", row: int, col: int}]
  unmapped_patches: list[int]       # e.g. 8 of 24 when using the 16-LED board
```

For `led_4x4_v1`, firmware only accepts 16 patches. Feeding the canonical 6×4 grid needs a declared **reduction** (e.g. rows 1-4 only, or 2×1 pooling) that is visible in the UI. This is simulator-specific, and Q-03 asks the team to decide it.

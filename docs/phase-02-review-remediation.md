# Phase 2 Review Remediation (Phase 2.1)

This document maps every finding in the Codex Phase 2 independent review (reviewed commit `282b133`, verdict **BLOCKED PENDING REMEDIATION**) to its remediation. All results were obtained on 2026-11-29 on the Windows 11 desktop host:

- AMD Ryzen AI 9 HX 370
- Python 3.14.2, OpenCV 5.1.0
- Node 24.13, Chromium (Playwright 1.65)

Status values:

- **Resolved:** fixed and covered by passing tests.
- **Partially resolved:** fixed with stated remaining gaps.
- **Deferred:** planned for a named later phase.
- **Blocked:** cannot proceed without an external input.

## Summary

| ID | Severity | Status |
|---|---|---|
| RT-01 | P1 | Resolved |
| PERF-01 | P1 | Resolved (reporting); original 34-drop cause **unexplained** |
| API-01 | P1 | Resolved (Chromium-verified) |
| RT-02 | P2 | Resolved |
| RT-03 | P2 | Resolved (stalled source simulated; physical camera hang not induced) |
| CV-01 | P2 | Resolved |
| CV-02 | P2 | Resolved |
| CV-03 | P2 | Resolved |
| UI-01 | P2 | Resolved |
| API-02 | P2 | Partially resolved (symlink test skipped on this account) |
| SETUP-01 | P2 | Resolved for the validated toolchain; second machine deferred to Phase 7 |
| PROV-01 | P2 | Resolved (records corrected); publication authorisation **open** |
| EXT-01 | P2 | Resolved (essential); output rendering deferred until the team's schema exists |
| COMP-01 | P2 | Partially resolved (validity fixes); spatial support and alternatives deferred to Phase 5 |
| FW-01 | P2 | Deferred to Phase 3 (requirements recorded) |

---

## RT-01: Non-atomic engine lifecycle (P1)

- **Verification:** reproduced by design analysis and by a deterministic regression test. It uses a hook that pauses Stop between its join and its cleanup, then issues Start.
- **Root cause:**
  - Lifecycle methods split work across several lock scopes.
  - Workers read engine-level `source`, `slot` and `state`, so an old Stop could clean up after a new Start.
  - `update_config` stopped the running session before validating the new source.
  - The requested config was exposed as active.
- **Remediation (ADR-0011):**
  - A per-session `Session` object owns source, threads, slot, pipeline, accounting and results.
  - A single lifecycle lock that workers never take serialises every transition.
  - Session ids are fresh `uuid4().hex`.
  - Source switches are transactional (pre-open and validate, then swap).
  - Paused state is preserved.
  - Requested and applied revisions are separate (`EngineStatus.requested_config_revision`, `applied_config_revision`), and every frame carries the revision actually applied.
- **Files:** `backend/medt_sim/engine.py`, `contracts.py`.
- **Tests (`test_lifecycle.py`, 14; all pass):**
  - `test_concurrent_start_and_stop_reproducing_original_race`: Start blocks until Stop completes; the final state is coherent.
  - `test_concurrent_start_requests`: 6 concurrent requests give exactly 1 success.
  - `test_repeated_mixed_transitions_stay_coherent`.
  - `test_stop_during_source_initialisation`.
  - `test_failed_source_switch_preserves_running_session`.
  - `test_failed_open_during_switch_preserves_session`.
  - `test_successful_source_switch_while_paused_stays_paused`.
  - `test_restart_while_running_creates_new_session`.
  - `test_shutdown_while_processing`.
  - `test_old_session_cleanup_cannot_overwrite_new_session`.
  - `test_session_identity_consistent_in_published_messages`.
  - Also `test_engine.py::test_start_stop_repeatedly_without_leaks`: 20 cycles, 20 distinct ids, no leaked threads.
- **Remaining:**
  - Stop waits behind a slow source open: it is serialised, and bounded by `lifecycle_timeout_s`, after which it returns `409 engine_busy`.
  - An in-progress open can't be cancelled.

## RT-02: Reset markers can be overwritten (P2)

- **Verification:** reproduced. A webcam-like source at 60 FPS with processing capped at 5 FPS: the first frame after resume is superseded.
- **Root cause:** the reset was attached to one captured frame object and lost when that frame was overwritten.
- **Remediation:**
  - `Session.generation` is incremented on webcam resume and on video loop, and stamped on every captured frame.
  - `DisFlowExtractor` never pairs frames of different generations, and reports the generation's reason.
  - Restart and source switch create new sessions, so they have fresh history.
  - Preprocessing and flow config changes reset history inside the processing worker.
  - Gap and resolution checks remain.
- **Files:** `engine.py`, `vision/optical_flow.py`, `vision/pipeline.py`.
- **Tests (`test_continuity_accounting.py`, all pass):**
  - `test_resume_discontinuity_survives_dropped_first_frame` (asserts superseded > 0 and no cross-generation pair);
  - `test_video_loop_discontinuity_survives_dropped_first_frame`;
  - `test_lower_processing_fps_than_capture_keeps_valid_intervals`;
  - `test_restart_with_pending_frame_never_pairs_sessions`;
  - `test_switch_source_while_flow_history_exists`;
  - `test_preprocessing_change_resets_history`.
- **Remaining:** none known.

## RT-03: Source ownership and cleanup (P2)

- **Verification:** reproduced:
  - EOF left `VideoCapture` open.
  - A join timeout raised before `close` or publisher stop.
- **Root cause:** no single owner for the source. Cleanup ran in the caller after a join that could raise.
- **Remediation:**
  - The capture worker owns `read()` and closes the source in `finally` (stop, EOF, error). `close()` is idempotent and locked.
  - `_end` uses one bounded deadline for all joins. On timeout:
    - the session state is `error` with a precise message;
    - `workers_alive` counts the live thread;
    - the source is not released while possibly in use;
    - new sessions are refused (`StopTimeout`) until the worker exits;
    - a later Stop completes cleanup.
  - Processing exceptions mark the frame `failed`, set `error` and stop capture, which releases the source.
  - `shutdown()` always stops the publisher, with a bounded join.
  - A controllable `ControlledSource` test utility (`conftest.py`) stalls `open`/`read` on demand.
- **Tests:**
  - `test_stalled_source_stop_timeout_reports_error_and_recovers`
  - `test_processing_failure_is_accounted_and_releases_source`
  - `test_lifecycle_busy_is_bounded`
  - `test_end_of_stream_without_loop_releases_source`
  - `test_shutdown_while_processing`
  - `test_webcam.py` (physical camera: `is_open` false after stop; passed)
- **Remaining:**
  - A physical camera hang was not induced.
  - Python cannot kill a thread stuck in a driver call. Recovery requires the call to return.
- **Phase 3:** the firmware subprocess will be a session-owned resource with the same bounded shutdown, plus process termination (which, unlike threads, is safe).

## CV-01: Mirroring changes logical patch identity (P2)

- **Verification:** reproduced. The asymmetric scene put its edges in patch 0 unmirrored and patch 3 mirrored.
- **Root cause:** `preprocessing.mirror_horizontal` flipped the image before extraction and gridding.
- **Remediation:**
  - The processing option is removed (`extra="forbid"` now rejects it with 422).
  - New `visualization.mirror_display` is presentation-only. The browser mirrors images, rectangles, labels and vectors (`dx -> -dx`) and maps clicks back to canonical coordinates. The UI labels the view "mirrored view (presentation only)".
  - Compatibility with the `main` pipeline's mirrored output is documented as approximate: Canny is not mirror-symmetric, max |Δ| = 0.0057 in density (`test_reference_compat.py`).
- **Files:** `contracts.py`, `vision/preprocessing.py`, `frontend/src/visualization/draw.ts`, `components/ViewCanvas.tsx`.
- **Tests:**
  - `test_patch_identity_independent_of_display_mirror` (4×4 and 6×4, mirror on and off)
  - `test_flow_vectors_are_canonical`
  - Vitest `canonical vs display coordinates`
  - Playwright `grid switching and synchronised patch selection, with mirrored display`: the same screen point selects 9 unmirrored and 10 mirrored; the mirrored top-right selects canonical patch 0 with bounds `x [0, …)`
- **Future implication:** physical motor and firmware channel maps must map from canonical patch ids (ADR-0008 amendment).

## CV-02: Unsupported processed geometry (P2)

- **Verification:** reproduced. 1920×64 → 320×11 → OpenCV assertion, and an unaccounted frame.
- **Root cause:** only source dimensions were validated, and processing exceptions were not counted.
- **Remediation (`vision/geometry.py`):**
  - Derived size ≥ 32 px per side and ≤ 1920 px.
  - Every patch ≥ 8 px on the selected grid.
  - Then a cached DIS probe on the exact size and preset.
  - Validation runs:
    - at Start, after opening the source and before any worker starts;
    - on source switch, before the old session stops;
    - on preprocessing, grid or preset changes against the running session's source size;
    - defensively, in the pipeline.
  - Errors are `GeometryError`, returned as 422 `invalid_geometry`.
  - Processing failures are a separate `failed` counter.
- **New finding:** OpenCV 5.1 DIS on 320×20 raised a Windows **access violation**, reported by faulthandler, before surfacing `cv2.error`. Sub-floor sizes are therefore never passed to DIS, not even by the probe. A scan of 16 widths × heights 32–129 found no DIS failure above the floors.
- **Tests:**
  - `test_thin_image_from_extreme_aspect_ratio_rejected`
  - `test_minimum_dimension`
  - `test_patch_minimum_on_6x4`
  - `test_dis_probe_detects_real_dis_failures`
  - `test_non_divisible_valid_geometry_accepted`
  - `test_engine_rejects_invalid_geometry_at_start`
  - `test_source_switch_to_invalid_geometry_preserves_session`
  - `test_grid_change_to_invalid_geometry_rejected_on_running_session`
  - `test_api.py::test_geometry_error_is_422`
  - `test_processing_failure_is_accounted_and_releases_source`
- **Remaining:** the probe is a safety net for other OpenCV builds. Its sizes were only scanned on this build.

## CV-03: Timing contract overstated precision (P2)

- **Verification:** confirmed by inspection, and by an experiment:
  - On IMG_4228, `CAP_PROP_POS_MSEC` after `read()` returns the frame's own timestamp: 0, 33.333, 66.667 ms.
  - The nominal timestamps were 0, 33.326, 66.653 ms.
- **Remediation:**
  - `FeatureFrame.time_basis` is one of:
    - `video_pts`: used while finite and strictly increasing; otherwise the source falls back permanently and labels it;
    - `video_nominal_index`;
    - `synthetic_nominal_index`;
    - `host_monotonic_capture` (webcam).
  - `FlowInterval` now has:
    - `capture_frame_gap` (engine capture ids);
    - `source_frame_gap` (None for webcam);
    - `dt_s` (source basis);
    - `host_dt_s` (monotonic capture interval).
  - `motion_raw_px_per_s` divides by `dt_s` on the stated basis.
  - Processing start and end are host monotonic; `LiveMessage.published_ns` records publication time.
- **Tests:**
  - `test_webcam_timing_fields`
  - `test_video_uses_presentation_timestamps`
  - `test_lower_processing_fps_than_capture_keeps_valid_intervals`
  - `test_webcam.py`

## PERF-01: Telemetry windows not comparable (P1)

- **Verification:** confirmed. Codex's reconstruction holds: independent first-to-last spans make 180 captures and 146 completions both read about 30 FPS.
- **Root cause:**
  - Each `RateMeter` divided by its own event span.
  - Drop counts were session-cumulative and read without a common snapshot.
  - Publications were keyed by bare `frame_id`.
- **Remediation (ADR-0013):**
  - **Common-window throughput:** `ThroughputWindow` gives one `(start, end]`, counts and rates for capture, completion and unique publication, with `partial` and `frozen` flags.
  - **Disjoint `SessionAccounting`:** `captured = completed + superseded + discarded + failed + queued + in_flight`, asserted on every snapshot under the session lock.
  - **Latency:** has its own labelled window and note ("not end-to-end").
  - **Publications:** unique per `(session, frame)`; repeats counted separately.
  - **Stop:** clears previews (freshness `none`). Webcam frames are never shown as historical.
  - **Panel:** the performance panel shows three labelled groups.
  - **Benchmark:** `scripts/benchmark.py` measures from the engine event stream with warm-up exclusion and a single window.
- **Tests:**
  - `test_accounting_invariant_holds_under_concurrent_snapshots` (3 snapshot threads, 120 FPS source)
  - `test_common_window_reconciles_with_drops` (60 FPS capture, 20 FPS processing, both visible in one window)
  - `test_partial_window_and_frozen_after_stop`
  - `test_unique_publications_by_session_and_frame`
  - `test_publisher_error_envelope`
  - `test_processing_rate_limit`
  - `test_benchmark_runner_report_is_consistent`
- **Original incident:** **not explained.** The Phase 2.1 benchmark recorded 3 of 240 superseded with homography at 24 threads and 28 of 240 at 1 thread, where p95 total is 45 ms, above the 33 ms budget. That shows drops occur when processing exceeds the frame budget. It does not establish the cause of the original 34 of 180. See `phase-02.1-handoff.md` §6.

## UI-01: Frame mixing in asynchronous JPEG decode (P2)

- **Verification:** confirmed by code inspection. The Playwright regression reproduces the conditions with random 0–350 ms decode delays.
- **Root cause:** decoded images were stored separately from the features they belonged to, and drawn whenever either changed.
- **Remediation:** the `usePresentation` hook.
  - A presentation is `{key=(session, frame, revision), message, images}`.
  - It is committed only when all images have decoded and no newer presentation was committed (arrival sequence).
  - Every canvas, the toolbar and the inspector render from the same presentation and expose `data-frame-key`.
  - A "decoding newer frame…" indicator is shown while pending.
  - The presentation is cleared on a message without features.
  - The `PublisherError` envelope is shown in a banner, separate from connection health.
  - A freshness pill shows `live`, `paused`, `historical` or `none`.
- **Tests:**
  - **Vitest (18 total):**
    - delayed decode keeps the previous coherent frame;
    - out-of-order completion is ignored;
    - reused frame id in a new session;
    - clear on stop, and a late decode cannot resurrect it;
    - publisher error banner;
    - hook error handling.
  - **Playwright:**
    - `delayed and out-of-order JPEG decoding never mixes frame identities`: 40 samples of all `data-frame-key`s, one distinct key each time, a grid switch mid-run, `pending` observed;
    - `session replacement with reused frame ids…`;
    - `stop clears previews…`.
- **Additional defect found and fixed:**
  - A stale WebSocket revision triggered a config-reload loop that reset unsaved configuration edits. It caused a Playwright failure during this phase.
  - Regression test: Vitest `a stale live revision does not reload config or wipe unsaved edits`.

## API-01: Browser-origin and local request protection (P1)

- **Verification:** confirmed. The WebSocket accepted any Origin, and control POSTs had no origin or token check.
- **Remediation (ADR-0012):**
  - loopback-only launch;
  - exact origin allow-list (dev origins explicit);
  - per-process token on all state-changing routes;
  - token endpoint restricted to the app's own pages;
  - WebSocket origin check before accept (token for non-browser clients);
  - no CORS.
- **Tests (`test_api.py`):**
  - `test_invalid_host_denied`
  - `test_foreign_http_origin_denied`
  - `test_missing_or_invalid_token_denied`: 4 routes × 4 header variants
  - `test_config_change_requires_token`
  - `test_token_issued_only_to_own_pages`
  - `test_dev_origin_only_when_enabled`
  - `test_websocket_foreign_origin_denied_and_own_origin_allowed`
  - `test_stopped_previews_not_distributed`
  - `test_non_loopback_bind_refused`
  - **Playwright:** a real cross-origin page (`http://foreign.test`) could not read the token; its WebSocket closed with 0 messages; its no-cors POST did not start the engine.
- **Remaining:**
  - Only Chromium was exercised.
  - Policy relies on standard Origin and `Sec-Fetch-Site` behaviour (documented in ADR-0012).

## API-02: Resource hardening (P2)

- **Remediation:**
  - One `_valid_media` rule for both listing and opening: a bare name, `resolve(strict=True)`, the parent must equal the media directory, and the extension is allow-listed.
  - Decoded frames are capped at 4096 px per side (video properties, first webcam frame); webcam resolution changes mid-stream are rejected.
  - Request bodies are capped at 64 KiB, checked on the header and on the actual body.
  - One camera probe at a time (409 otherwise).
  - At most 4 live subscribers (close 1013).
  - Unexpected exceptions return `500 internal_error` with details only in the server log.
  - The publisher error envelope contains only the exception type.
- **Tests:**
  - `test_request_body_limit`
  - `test_internal_errors_not_exposed`
  - `test_concurrent_probe_rejected`
  - `test_subscriber_limit`
  - `test_media_listing_matches_opening`
  - `test_symlink_outside_media_rejected`: **skipped**, because Windows did not permit symlink creation for this account.
  - `test_publisher_error_envelope`
- **Deferred to Phase 7:**
  - symlink and junction tests on an account with the privilege, and on Linux;
  - per-client rate limiting;
  - TLS (not applicable to loopback).

## SETUP-01: Prerequisites inconsistent with dependencies (P2)

- **Verification:** confirmed from package metadata:
  - NumPy 2.5.5 requires Python ≥3.12.
  - Vite 8.4 requires Node `^20.19 || >=22.12`.
  - Vitest 5.1 requires Node `^22.12 || ^24 || >=26`.
  - jsdom 29.1 requires Node `^20.19 || ^22.13 || >=24`.
- **Remediation:**
  - `pyproject.toml` declares `requires-python >=3.12` (a hard floor), with a comment that only 3.14.2 is validated.
  - `package.json` declares `engines.node "^22.13.0 || ^24.0.0 || >=26.0.0"`.
  - `setup_windows.ps1` no longer uses `Invoke-Expression`. It uses argument arrays (`-Python <path with spaces>`, `-PythonArgs`), checks Python and Node versions, and warns on unvalidated versions.
  - `frontend/tsconfig.tsbuildinfo` is untracked and ignored.
  - g++ is documented as a Phase 3 prerequisite.
  - `docs/setup.md` states the validated toolchain and the limits of Python reproducibility: direct pins only, no lock file.
- **Verification run:** a fresh clone, set up with the interpreter path containing spaces (§7 of the handoff).
- **Deferred:** second-machine and older-toolchain validation, and a hash-locked Python environment (Phase 7).

## PROV-01: Repository publication records (P2)

- **Verification:** confirmed independently. The unauthenticated GitHub API (2026-11-29) reports `smithja06/MED-T-system-integration-simulator` as `"private": false, "visibility": "public"`.
- **Remediation:**
  - `PROVENANCE.md`, `NOTICE`, README and the Phase 2 handoff now record verified public visibility.
  - They distinguish the project lead's statement (private, authorised) from the observed state.
  - They record that commits through `282b133` were pushed (2026-11-29, by explicit request) after the Phase 2 handoff described them as local-only.
  - Visibility was **not** changed.
  - Apache-2.0 notices and attribution are preserved.
- **Reference tests hardened:**
  - The clip is pinned by SHA-256 (`10a3b44b…`; upstream blob `4a8d368b…`).
  - Decoding must succeed with ≥6 frames and ≥3 pairs.
  - A mismatched clip fails instead of skipping (`test_corrupt_or_mismatched_clip_fails_instead_of_skipping`).
- **Open:** whether this public repository is authorised to publish the derived MED-T code and documentation. No further MED-T material is added until that is confirmed.

## EXT-01: CombinedStrategy boundaries (P2)

- **Remediation:**
  - Inputs are a deep-copied `FeatureFrame` plus read-only array views.
  - `validate_output` enforces per-patch cardinality equal to the active grid and finite-or-None values.
  - Failures go to `FeatureFrame.combined_error`, with the features intact.
  - The strategy instance persists across unrelated config changes and receives an optional `reset(reason)` on continuity breaks.
  - Its time is included in `total`.
  - The docs no longer claim the UI renders combined output.
- **Tests:**
  - `test_strategy_inputs_protected_and_output_validated`
  - `test_strategy_state_survives_unrelated_config_changes`
  - `test_invalid_strategy_output_reported_not_raised` (3 cases)
  - `test_none_values_allowed_in_strategy_output`
  - `test_realtime_latest_frame_drops_are_counted_when_processing_is_slow` (total ≥ strategy time)
- **Deferred:** a UI renderer and config schema for the team's output, pending receipt of the implementation (Q-11).

## COMP-01: Experimental compensation validity (P2)

- **Remediation:**
  - A transform with any non-finite predicted displacement is rejected (`invalid_transform`), where previously `nanmax` hid NaNs.
  - `valid_fraction` is reported.
  - Raw flow remains independent.
  - The experimental label is kept.
- **Tests:**
  - `test_compensation_rejects_non_finite_transform`
  - `test_compensation_follows_dominant_foreground_documented_limitation`: reproduces Codex's scenario. Status `ok` with a high inlier ratio; foreground residual ≈0; static background residual < −4 px.
- **Cost:** about 1.4 ms more than Phase 2 in an interleaved A/B (15.3–15.7 → 16.7–16.9 ms p50, isolated pipeline).
- **Deferred (Phase 5):** spatial-support metrics, median and affine alternatives, foreground/background separation, calibration.

## FW-01: Native spike assertions and timing mocks (P2)

**Deferred to Phase 3.** Required before native integration is accepted (recorded in `development-roadmap.md` Phase 3):

- assert both decoded arrays completely;
- assert the last valid state is preserved after rejects;
- timestamped GPIO and PWM traces;
- `delayMicroseconds` advancing the virtual µs clock;
- split arrivals;
- corruption;
- truncation with and without a delimiter;
- overflow and recovery;
- duplicate ids;
- id wraparound at 0xFFFF;
- legacy arrival-order behaviour preserved;
- channel transpose preserved.

The host session identity stays separate from the 16-bit V1 frame id.

---

## Phase 2.2 closure of the Codex Phase 2.1 re-review (reviewed `7e5325f`)

Details and results: `phase-02.2-handoff.md`. Gates: `phase-02.2-acceptance-criteria.md`.

| ID | Original reproduction (Codex) | Root cause | Correction (files) | Regression test | Result | Remaining | Status |
|---|---|---|---|---|---|---|---|
| RT-01A (P1) | Stalled `read()`; first Stop timed out; second Stop returned success with 1 live worker and the source open; queue never finalised | The timed-out session moved to `_orphans`; a retry only filtered that list and returned | Session stays current in `retiring`; Stop raises until the workers exit; the last worker finalises the queue; Stop completes cleanup (`engine.py`; `contracts.py` `EngineState`) | `test_phase22.py`: stop retry, API 500, queued finalisation, shutdown | pass; on `7e5325f` the probe gives `[timeout, ok]`, now `[timeout, timeout]` | A permanently blocked driver call keeps the device held (no thread kill) | Closed |
| PUB-01 (P1) | Encoder held during Stop; old live preview cached after Stop; released encoder committed old frame; with Restart, new status alongside old frame | Frame captured early, status read later; commit had no ownership check | Snapshot, encode, then atomic validate+commit under `_pub_lock` with a publication generation; lifecycle invalidates before returning; frontend drops obsolete `seq` and cross-session messages (`engine.py`, `contracts.py`, `useLiveStream.ts`) | stop and replacement with blocked encoder; config change; publisher error; multiple subscribers; Vitest obsolete and cross-session; Playwright delayed decode after Stop | pass; on `7e5325f` the cache after Stop had features, now none | Bytes already sent cannot be recalled; the client filters them | Closed |
| PERF-01A (P1) | Forced JPEG failure incremented `publications_unique` 0→1 | Counted before encode, serialise and commit | Counted only at the commit point; `publication_failures` and `publications_discarded` added (`engine.py`, `contracts.py`) | failed encode then retry; failed serialisation; obsolete; reused ids; concurrency | pass; persistent-failure probe +1 before, 0 after | none | Closed |
| RT-01B (P2) | Applied revision advanced before `apply_config` finished | Promotion at dequeue | Promote after successful apply (`engine.py`) | barrier test; failed-apply test | pass | none | Closed |
| CV-03 rem. (P2) | PTS→nominal fallback produced a 0.017333 s interval across bases | History ignored the basis | Reset on basis change (`optical_flow.py`, `pipeline.py`) | `test_pts_to_nominal_transition_never_mixes_time_bases` | pass | none | Closed |
| UI-01 rem. (P2) | Engine `ended` while preview said `live frame` (same frame key) | Same-key messages were ignored entirely | Status-only freshness update without re-decode (`usePresentation.ts`) | Vitest; Playwright EOF and stop/delayed-decode | pass | none | Closed |
| PERF-01B (P2) | Window 1.7701 s vs 1.7710 s from logged boundaries; no publication events | Warm-up anchored to the post-launch clock | Anchor to the `session_start` event; `published` events and throughput (`benchmark.py`, `engine.py`) | `test_benchmark_runner_report_is_consistent` | pass | none | Closed |
| API-02 rem. (P2) | Undeclared-length body fully buffered before the size check | `request.body()` | `read_body_bounded` streams with a limit (`api.py`) | `test_request_body_bounded_while_streaming` (17 chunks pulled, not 1000) | pass | Symlink and junction tests deferred to Phase 7 | Closed (buffering) |
| RT-03 | Partial in the re-review (timeout-retry accounting) | as RT-01A | as RT-01A | as RT-01A | pass | as RT-01A | Closed |
| FW-01 | Deferred | n/a | n/a | n/a | n/a | Phase 3 mandatory | Deferred |

---

## Phase 2.3 closure of the Codex Phase 2.2 gate review (reviewed `964e2e1`)

| ID | Original reproduction | Root cause | Correction (files) | Regression | Result | Status |
|---|---|---|---|---|---|---|
| PUB-01 error path (P1) | Encode blocked across Stop, then raised: error replaced the cleared idle message. Serialise blocked across Stop+Start, then raised: error replaced the new session's message. Chromium kept the old preview as live. | `_publish_loop` error handler wrote the cache through the raw commit, without the attempt's identity | `PublicationFailed` carries `(gen, session)`; one `_commit_guarded` for success and error under `_pub_lock`; `PublisherError` gains identity; client drops obsolete errors and labels a frozen preview stale (`engine.py`, `contracts.py`, `useLiveStream.ts`, `LiveWorkspace.tsx`) | `test_phase23.py` A-E; Playwright Test F | A and B fail on `964e2e1`, pass now; E 5/5 | Closed |
| UI-01 same-frame freshness (P2) | EOF during the first JPEG decode briefly shown as live | Decode completion used the message it started with | Commit with the newest same-key status (`usePresentation.ts`) | Vitest (fails on old hook) + Playwright | pass | Closed |
| PERF-01B events (P2) | 12 "unique" publications for 4 frames | Every commit emitted `published` | `published` only on the first commit; `republished` for repeats (`engine.py`, `benchmark.py`) | slow-source benchmark test | pass | Closed |

---

## Phase 2.4 closure: PUB-01 reconnect (reviewed `c6fc9be`)

| Item | Detail |
|---|---|
| Reproduction (Codex) | A live → WebSocket drops → session B starts with a persistently failing publisher → reconnect → first messages are B error envelopes → rejected against A's identity → A's preview stays "live frame" indefinitely. |
| Root cause | `useLiveStream` kept its identity authority (`seq` / session / epoch) across connections and had no notion of "synchronised", so a new connection judged the new server state by the old connection's session. Superseded sockets were not fenced. |
| Correction (frontend only; contract unchanged) | `useLiveStream.ts`: per-connection authority (reset on every connect); connection id fences superseded socket callbacks; `synced` flag (false on close and on connect, true on the first accepted live message); first error envelope of a connection establishes the authoritative session and drops a preview from another session; a server restart (new epoch) resets the authority. `App.tsx` / `LiveWorkspace.tsx`: an unsynchronised preview is labelled "stale (awaiting live link)", never live. Seq ordering and session filtering are unchanged once synchronised. |
| Test support (backend, test-only) | `api.py`: `/api/test/publisher-fault` registered only when `MEDT_SIM_ENABLE_TEST_HOOKS=1` (set only by the Playwright webServer; token required). `test_test_fault_hook_absent_unless_explicitly_enabled`. |
| Regressions | Vitest "Phase 2.4" (7): B-error-first reconnect with repeated errors and recovery; same-session reconnect + status-only; reconnect with no messages; superseded-socket callbacks; server restart; shell stale/clear; delayed pre-disconnect decode. Chromium: `reconnect: session B's first messages are real backend error envelopes`, driving the real backend fault. |
| Before / after | `c6fc9be` hook: 6 of 7 Vitest reconnect tests fail; Chromium test fails ("live frame" still shown after the drop). Fix: all pass. |
| Remaining | Bytes already delivered cannot be recalled; Chromium only. |
| Status | Closed |

---

## Phase 2.5 closure: PUB-01 presentation identity (reviewed `cd3e79d`)

| Item | Detail |
|---|---|
| Reproduction (Codex) | A rendered live, then disconnect, then session B starts, then reconnect, then a successful B frame whose first JPEG decode is delayed. The UI accepts B as authoritative and relabels the still-rendered A preview as "live". |
| Root cause | The label came from the rendered message's own stored freshness, gated only by `synced` and the publisher-error flag. Once B's first message synced the connection, A's frame (stored as "live") became eligible. |
| Invariant | `presentationEligibility.ts::displayFreshness(rendered, latestAccepted, link)` is the only source of the label. A rendered frame shows the server's LATEST freshness only if the connection is synced, a latest accepted message exists, the rendered frame belongs to the authoritative session, and no current-session publisher error is outstanding. Otherwise it shows "stale", or "none" when nothing is rendered. `usePresentation` clears the rendered frame and invalidates every pending decode when an authoritative message for a different session arrives. A same-session older frame may remain while a newer one decodes, labelled with the latest authoritative freshness. |
| Files | `frontend/src/hooks/presentationEligibility.ts` (new), `usePresentation.ts`, `workspaces/LiveWorkspace.tsx`, `App.tsx` |
| Regressions | `src/presentation.test.tsx` A–H (9 tests; real `useLiveStream`, then `Shell`, then `LiveWorkspace`; asserts the rendered frame key and label). Chromium: `reconnect: successful session B frame with delayed JPEG decode never relabels session A live (Phase 2.5)`, against the real backend, with canvas pixel and freshness assertions. |
| Before / after | `cd3e79d` frontend: Vitest A, D and F2 fail; the Chromium test fails (A's key labelled live while B is pending). Fix: Vitest 39/39, Playwright 16/16, typecheck and build pass. |
| Status | Closed, pending Codex verification |

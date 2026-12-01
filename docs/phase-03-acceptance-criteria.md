# Phase 3 Acceptance Criteria: Results

**Date:** 2026-11-30.
**Environment:** Windows 11 Pro; Python 3.14.2; Node 24.13; MinGW g++ 6.3.0; Chromium (Playwright).
**Commits:** `d3ec912`, `c4051cd`, `823f44d`, `bbe44a8` plus the docs commit.

All results come from runs in this environment. Nothing has been validated on physical hardware.

| # | Criterion | Result | Evidence |
|---|---|---|---|
| 1 | Production-derived V1 codec produces exact golden bytes | **Pass** | `test_encoder_reproduces_reference_golden_bytes` passes on all 12 valid cases. `generate_v1_fixtures.py --check` against the reference checkout at `27a34f6` also passes. |
| 2 | 16- and 24-patch encoding functional | **Pass** | Golden `h16_*` cases (15 B) and `h24_*`/`b24_*` cases (19 B); `test_lengths_and_serialization_time` |
| 3 | Virtual UART models byte-level transmission and bounded buffering | **Pass** | `test_uart_*` (7 tests); per-byte arrival times delivered to the firmware; FIFO drop-newest policy |
| 4 | Native 16-patch firmware executes the actual unchanged sketch | **Pass** | Sketch blob `dcaea93`, sha256 pinned; `test_vendored_sketch_is_unmodified`. Compiled with g++ 6.3 and executed by 32 FW-01 tests, the runtime tests and Playwright. |
| 5 | FW-01 harness assertions implemented and pass | **Pass** | `test_native_firmware.py`: 32 passed |
| 6 | Native output traces observable | **Pass** | Timestamped GPIO/PCA tail and `led_on` from firmware writes; shown in the UI (`led-grid` and the event table) |
| 7 | Legacy channel transposition preserved | **Pass** | `test_led_output_derived_from_firmware_writes_preserves_transpose`; runtime trace test (p=1 → LED index 4); Playwright LED test |
| 8 | Experimental 24-patch receiver functions independently | **Pass** | `test_experimental_receiver_*`; the runtime test runs with no native host; Playwright experimental test |
| 9 | Receiver modes cannot be confused | **Pass** | Distinct labels on the session, the profile selector and the output panel. The profile is fixed per session (changing it while running returns 409). The experimental receiver has no LED view. Patch-count mismatch is rejected (`test_experimental_receiver_rejects_wrong_profile`). |
| 10 | Manual and deterministic state generation | **Pass** | `test_patterns_*`, `test_state_source_ids_and_no_camera_origin`; Playwright manual-edit test |
| 11 | Communications testing needs no camera | **Pass** | `test_manual_comms_without_camera`: the vision engine stays idle |
| 12 | Packet inspector shows actual encoded bytes and receiver results | **Pass** | Playwright checks the wire-byte format, the result and the received-grid diff; Vitest uses real backend fixtures |
| 13 | Packet history bounded and correctly identified | **Pass** | `HISTORY=200` deque; `test_bounded_history_and_counters`; records keyed by `(session_id, packet_seq)` |
| 14 | Fault injection produces testable outcomes | **Pass** | `test_faults_produce_testable_outcomes_and_preserve_state`; seeded UART tests; Playwright corruption test |
| 15 | Communication and firmware resources are session-owned | **Pass** | `CommsSession` owns the source, UART, receiver and subprocess; `test_native_session_owns_and_retires_its_subprocess` |
| 16 | Stop and replacement leave no unnoticed subprocesses | **Pass** | Stop escalates QUIT → terminate → kill. A blocked worker is reported as `retiring` (`test_stop_while_worker_blocked_before_ipc_retires_truthfully`). Start is refused while a session is retiring. Partial start-up failure closes the child. |
| 17 | Obsolete packet/firmware telemetry cannot become current | **Pass** | Generation- and session-guarded commit (`test_obsolete_publication_rejected_and_stop_clears_output`). UI output only for a running, synchronised session. Playwright session-replacement test. |
| 18 | Localhost security protects new endpoints | **Pass** | `test_comms_routes_require_token` (4 routes × missing token / foreign origin); `test_comms_websocket_origin_policy`; bounded bodies; validated config |
| 19 | Existing CV functionality intact | **Pass** | Full backend suite: 261 passed, 2 skipped (symlink permission; webcam opt-in), with both reference roots. Live-workspace Playwright tests pass. |
| 20 | Automated and browser validation pass | **Pass** | Backend 261 passed / 2 skipped; Vitest 46/46; Playwright 22/22 (two consecutive runs); typecheck and build clean |
| 21 | Setup and native-build instructions documented | **Pass** | `docs/setup.md`, `docs/native-firmware-host.md`; `setup_windows.ps1` builds the native host when g++ is present |
| 22 | No finalised classification or unsupported hardware claims | **Pass** | States come only from manual or test patterns (`source_frame` is always null). No ERM model. Labels say "native build, mock HAL". |
| 23 | Official MED-T repository unchanged | **Pass** | Only read-only scratch clones were used. Nothing was pushed, forked or branched upstream. |
| 24 | Ready for Phase 4 classification and ERM simulation | **Pass, conditional** | The comms path accepts any validated state array. Phase 4 needs a classifier → `StateSource` adapter. The integrated demonstration still depends on independent verification of the Phase 2.5 presentation correction (`304b83c`). |

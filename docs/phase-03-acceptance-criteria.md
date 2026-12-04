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

## Phase 3.1 update (2026-11-30)

The Codex review failed Gate B on B-01 to B-04. After remediation (see `phase-03.1-handoff.md`):

| # | Criterion | Phase 3.1 result |
|---|---|---|
| 3 | Virtual UART: byte-level transmission, bounded buffering | **Pass**: exact integer arithmetic (B-01 tests, 10 baud rates) |
| 12 | Packet inspector shows actual bytes and receiver results | **Pass**: packet-derived dimensions; pending stages shown |
| 13 | Packet history bounded and correctly identified | **Pass**: selection and rendering keyed by `(session_id, packet_seq)` |
| 15 | Resources session-owned | **Pass**: continuous workers are per-session, with their own token and id (B-03) |
| 16 | No unnoticed subprocesses/workers | **Pass**: a retiring worker is reported and On is refused until it exits |
| 17 | Obsolete telemetry cannot become current | **Pass**: Chromium MutationObserver test; held obsolete fetch test |
| 19 | CV functionality intact | **Pass**: full backend 306 passed / 2 skipped; Live Playwright tests pass |
| 20 | Automated and browser validation | **Pass**: Vitest 56/56; Playwright 24/24 on two runs |

The Phase 3.1 acceptance criteria:

| # | Criterion | Result |
|---|---|---|
| 1 | Exact UART byte boundaries give correct FIFO occupancy | Pass |
| 2 | No packet reaches a receiver before complete scheduled delivery | Pass |
| 3 | Queued, delivered, accepted, rejected and applied are distinct | Pass |
| 4 | Both profiles obey identical virtual delivery rules | Pass |
| 5 | Continuous Off/On cannot create overlapping workers | Pass |
| 6 | Worker retirement explicit and tracked | Pass |
| 7 | No obsolete worker continues generating | Pass |
| 8 | Packet inspection bound to the correct session | Pass |
| 9 | Grid dimensions derive from the selected packet | Pass |
| 10 | Historical data never shown as current output | Pass |
| 11 | All four Codex reproductions pass | Pass |
| 12 | Frontend presentation integrity intact | Pass (`304b83c` untouched; Phase 2.x/2.5 Playwright tests pass) |
| 13 | Backend lifecycle and publication guarantees intact | Pass |
| 14 | V1 golden fixtures byte-identical | Pass |
| 15 | Unchanged 16-patch firmware compiles and executes | Pass (blob `dcaea93`; g++ 6.3.0) |
| 16 | Security protections intact | Pass (token and origin tests include `/api/comms/advance`) |

## Phase 3.2 update (2026-12-01)

The Codex review of `89f9d8d` passed B-01, B-02, B-04 and Gate A, and left two B-03 blockers: premature ownership release and failed-startup cleanup. Both are resolved (`phase-03.2-handoff.md`).

| # | Criterion | Phase 3.2 result |
|---|---|---|
| 15 | Communication and firmware resources are session-owned | **Pass**: worker ownership stays authoritative until thread termination is confirmed; start is transactional |
| 16 | Stop and replacement leave no unnoticed native subprocesses | **Pass**: staged Stop; the child is never closed under live IPC and is always closed once safe; 0 leftover `medt_fw_host` processes after 5 repeated runs |
| 20 | Automated validation passes | **Pass for comms**: concurrency suites 5/5. Full backend: 5 of 9 runs fully green (315 passed / 2 skipped); the other 4 runs each had one failure in a pre-existing timing-sensitive vision test that also fails at `89f9d8d` (TD-06) |

**Phase 3.1 criteria 5 to 7, re-evaluated:**
- **5:** Off/On cannot overlap. **Pass** (tests A, D).
- **6:** retirement is explicit and tracked. **Pass** (worker states, `worker_log`, `cleanup_errors`).
- **7:** no obsolete worker generates packets. **Pass** (the token is checked under the tick lock; tests A, D, E).

## Phase 3.3 update (2026-12-01)

Codex's review of `0ea49ab` left two findings: Stop lost ownership of open IPC pipes after a `Popen.wait()` exception, and Off reported a replacement worker as retiring. Both are resolved (`phase-03.3-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.3 result |
|---|---|---|
| 15 | Resources are session-owned | **Pass**: the session is held until the process has exited **and** stdin/stdout/stderr are verifiably closed; Off's outcome is bound to the workers it cancelled |
| 16 | Stop and replacement leave no unnoticed native subprocesses | **Pass**: real-child tests A–G; 0 leftover `medt_fw_host` processes after 5 repeated runs; pipe state asserted from the real streams |
| 20 | Automated validation passes | **Pass for comms**: 163 tests, 5/5 runs. Full backend: 2 of 3 runs fully green (325 passed / 2 skipped); 1 run had the known TD-06 vision flake |

## Phase 3.4 update (2026-12-01)

Codex's review of `0ae401e` closed every other Phase 3 finding and left native startup rollback ownership as the integration blocker. It is resolved by transactional startup plus provisional session ownership (`phase-03.4-handoff.md`, which includes the lifecycle ownership matrix). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.4 result |
|---|---|---|
| 15 | Resources are session-owned | **Pass**: every resource is reachable from `_session` from before acquisition until confirmed release, on every path (14-path matrix) |
| 16 | No unnoticed native subprocesses | **Pass**: a failed start never leaves an unowned child; replacement Start is refused without launching; 0 leftover `medt_fw_host` processes after 5 runs |
| 18 | Security controls protect new endpoints | **Pass**: start still requires the token (403); rollback diagnostics are returned only through the existing protected/origin-checked API |
| 20 | Automated validation | **Pass**: ownership suites 5/5 (215 passed, 2 skipped); full backend 341 passed / 2 skipped, 2/2 runs |

## Phase 3.5 update (2026-12-01)

Codex's review of `de8818a` left native IPC reader-thread ownership as the blocker. It is resolved (see `phase-03.4-handoff.md`, Phase 3.5 closure, and the updated matrix). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.5 result |
|---|---|---|
| 15 | Resources are session-owned | **Pass**: both IPC reader threads are owned from registration until `is_alive()` is False; `released` includes them on every path |
| 16 | No unnoticed native subprocesses or threads | **Pass**: held-reader rollback, Stop and shutdown all keep ownership and refuse a replacement; 0 `medt_fw_host` processes and 0 `fw-*` threads after 5 runs |
| 20 | Automated validation | **Pass for comms**: 228 passed / 2 skipped, 5/5 runs. Full backend: 392 passed / 2 skipped, plus 1 known TD-06 vision flake |

## Phase 3.6 update (2026-12-03)

Codex's review of `1aac2ca` left native IPC reply validation and request correlation as the blocker. It is resolved (`native-firmware-host.md` §8; Phase 3.6 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.6 result |
|---|---|---|
| 6 | Native output traces observable | **Pass**: replies are validated before use, so traces come only from correlated, well-formed firmware replies |
| 17 | Obsolete telemetry cannot become current | **Pass**: a stale, duplicate, foreign or delayed reply can never satisfy a later request (the host fails closed) |
| 20 | Automated validation | **Pass**: IPC/ownership suites 260 passed / 2 skipped, 5/5 runs; full backend 471 passed / 2 skipped |

## Phase 3.7 update (2026-12-03)

Codex's review of `399a457` raised B-03G.1 (an impossible correlated RUN reply produced an application) and B-03G.2 (a numeric validation exception escaped). Both are resolved (`native-firmware-host.md` §9; Phase 3.7 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.7 result |
|---|---|---|
| 2 | A packet cannot reach a receiver (or be applied) before complete scheduled delivery | **Pass**: RUN replies must consume exactly the bytes that have arrived by `now_us`; an earlier "application" is rejected |
| 6 | Native output traces observable | **Pass**: traces must be time-ordered inside the reported window, with exact per-loop event counts |
| 14 | Fault injection produces testable outcomes | **Pass**: structural, numeric and semantic violations all fail closed with diagnostics; transport history is kept |
| 20 | Automated validation | **Pass**: IPC/ownership suites 408 passed / 2 skipped, 5/5 runs; full backend 655 passed / 2 skipped |

## Phase 3.8 update (2026-12-03)

Codex's review of `dd4e90d` raised three blockers: an inexact RUN clock and missing delimiter causality, duplicate UART accounting after a late failure, and decoder exceptions bypassing fail-closed handling. All three are resolved (`native-firmware-host.md` §10; Phase 3.8 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.8 result |
|---|---|---|
| 2 | No application before complete scheduled delivery | **Pass**: exact consumption prefix and delimiter causality via the sketch's parser bookkeeping |
| 6 | Native output traces observable and truthful | **Pass**: exact clock, loop and event counts (including the setup baseline); telemetry returned to callers never aliases confirmed state |
| 13 | Packet history and counters accurate | **Pass**: exactly-once transport accounting; conservation identities hold under late and early failures |
| 14 | Fault injection produces testable outcomes | **Pass**: every decoding/validation failure fails closed with a bounded reader |
| 20 | Automated validation | **Pass**: IPC/ownership suites 466 passed / 2 skipped, 5/5 runs; full backend 761 passed / 2 skipped |

## Phase 3.9 update (2026-12-03)

Codex's review of `715f58d` raised three blockers: B-03G.7 (unterminated IPC frames), B-03G.8 (a delivery lost at the accounting handoff) and B-03G.9 (duplicate packet rejections). These, and the related legacy-profile, snapshot-mutation and Snapshot/Advance findings, are resolved (`native-firmware-host.md` §11; Phase 3.9 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.9 result |
|---|---|---|
| 2 | No application before complete scheduled delivery | **Pass**: no unterminated reply can commit firmware state or an application |
| 6 | Native output traces observable and truthful | **Pass**: an exited host is never advertised as healthy; completed operations are kept |
| 13 | Packet history and counters accurate | **Pass**: delivery events are owned until acknowledged and accounted exactly once; one terminal outcome per packet, with decoder events retained; history is immutable to callers |
| 14 | Fault injection produces testable outcomes | **Pass**: accounting failures are explicit (`CommsAccountingError`, error state, `receiver_unresolved`) |
| 20 | Automated validation | **Pass**: IPC/accounting suites 510 passed / 2 skipped, 5/5 runs; full backend 1066 passed / 2 skipped |

## Phase 3.10 update (2026-12-04)

Codex's review of `19924cf` raised five P1 blockers: (A) a partial CRLF, (B) startup promotion, (C) a replayed delivery event, (D) lost accounting obligations and (E) partial enqueue publication. It also raised two P2 findings: stage regression and mixed-frame attribution. All are resolved (`native-firmware-host.md` §12; Phase 3.10 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared approved until Codex verifies this.**

| # | Criterion | Phase 3.10 result |
|---|---|---|
| 2 | No application before complete scheduled delivery | **Pass**: only LF or a complete CRLF completes a native reply |
| 6 | Native output traces observable and truthful | **Pass**: a session with a failed or exited host is never promoted or published as running |
| 13 | Packet history and counters accurate | **Pass**: one ledger commit per accounting batch (exactly once); the stage only moves forward; mixed-frame provenance is recorded; obligations stay owned until reconciled |
| 14 | Fault injection produces testable outcomes | **Pass**: a 13-point accounting matrix and 6-point enqueue matrix, both against untouched controls |
| 18 | Clean lifecycle | **Pass**: physical release, reconciliation and retirement are distinct; Start is refused while unreconciled |
| 20 | Automated validation | **Pass**: targeted suite 609 passed / 2 skipped on 5/5 runs; full backend 1252 passed / 2 skipped; Chromium comms 8 passed |

## Phase 3.11 update (2026-12-04)

Codex's review of `7a8a710` raised two operational P1 blockers: ledger-confirmed deliveries classified `not_delivered` at Stop, and a startup promotion racing the native failure record. Both are fixed (`native-firmware-host.md` §13; Phase 3.11 closure in `phase-03.4-handoff.md`). **Phase 3 is not declared accepted until Codex verifies this.**

| # | Criterion | Phase 3.11 result |
|---|---|---|
| 6 | Native output traces observable and truthful | **Pass**: a failure recorded before the promotion decision prevents promotion (shared `health_lock`); a later one moves the session to `error` |
| 13 | Packet history and counters accurate | **Pass**: a ledger-confirmed delivery is never `not_delivered`; a retried Stop reconciles timestamps, stages, outcomes and counters |
| 20 | Automated validation | **Pass**: comms suites 631 passed / 2 skipped on 5/5 runs; full backend 1425 passed / 2 skipped; Chromium comms 8 passed |

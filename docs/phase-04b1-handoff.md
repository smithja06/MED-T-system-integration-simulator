# Phase 4B.1 Handoff: Integration Ownership Closure

**Status:** implemented and tested locally; stopped at a focused checkpoint for Codex operational verification. **Not independently approved.** Phase 5 not started.
**Baseline:** `2aacb0f` (Phase 4B, independently reviewed: two operational P1 blockers).

## 1. Root causes

**Blocker 1: overlapping API requests bypassed ownership.** Standalone state-changing routes called `_integrated_owner()` on the event loop and then `await`ed the mutation on a worker thread (`asyncio.to_thread`). Integrated Start ran in another worker thread under the coordinator's lifecycle lock only. Nothing related the two: a standalone request could pass its check while no integrated session existed, be delayed, and execute after Start had acquired the engines.
- `PATCH /api/config` (grid 4×4) then changed the running experimental session's vision grid; 16-patch packets were rejected by the 24-patch receiver.
- `PATCH /api/comms/config` (`pattern: fill, state: 8`) replaced the running comms session's state source. The final admission check only compared `mapping_id` **when present**, so packets with no `source_frame` passed and wire state 8 reached all 24 motors.

**Blocker 2: failed Start lost the provisional comms session.** `CommsEngine.start` publishes its provisional session before acquiring anything and, if rollback cannot release the native host (stdout reader still alive), keeps it current in `start_failed` and raises. The coordinator assigned `s.comms` only from Start's return value, so after the exception the integrated session did not know the comms session. `_release` skipped comms, stopped vision, reported no errors, and the integrated session was cleared: Stop returned 200 while the native reader, pipes and session remained, and only a standalone comms Stop could clean up.

## 2. Corrections

| Area | Change (`backend/medt_sim/integration.py`, `backend/medt_sim/api.py`) |
|---|---|
| Operation gate | `IntegrationCoordinator._gate` (re-entrant lock). `standalone(fn, *args)` checks ownership **and** runs the mutation under it; `route_vision_config(patch)` decides between the integrated session (grid pinned) and the standalone engine under it. Start, Stop, Restart (Stop+Start as one gated operation), Pause, Resume, `update_config` and `update_vision` hold it. Lock order: gate → coordinator lifecycle → engine/comms locks. Observers (status, snapshots, publisher, WebSockets, coordinator thread) never take it. 30 s acquisition bound → `409 integration_busy`. |
| API routes | `/api/control/{start,stop,pause,resume,restart}`, `/api/comms/{config,start,stop,continuous,send,advance}` run through `integration.standalone`; `/api/config` through `route_vision_config`. `IntegratedSessionActive` → `409 integrated_session_active`. The webcam probe is unchanged (refused during webcam sessions; changes no engine state). |
| Motor admission | `_admission_refusal`: receiver basis (`receiver` / `firmware_observed` for legacy), single-packet provenance, `source_frame.integrated_session_id == session`, an integer `result_seq` from one of the session's vision sessions, matching classifier id and pinned (legacy) mapping id. Applied states are still the receiver-decoded ones. |
| Failed Start | `_adopt_provisional_comms`: after `CommsEngine.start` raises, the current comms session is adopted only if it is new (not the session current before the call) and its state source is this integrated session's `ClassifierStateSource`. The integrated session stays current in `start_failed`. |
| Retryable release | `_release` calls `set_continuous(False)` only for a continuous session, retries the comms session through the accepted comms Stop (which retries a retained `start_failed` host), and reports incomplete cleanup while that comms session is still current. Stop then returns `500 stop_incomplete` and keeps ownership; replacement Start is refused. |
| TD-15 | Snapshot `trajectory: {complete, lost_events, note}`; the Integrated workspace shows an **Incomplete trajectory** banner when receiver-applied history was lost. |

Unchanged: vision, classification, mapping contracts, ERM mathematics, V1/CRC/COBS, UART timing, the pinned sketch, the standalone comms/vision ownership mechanisms and the four settled Phase 4B decisions.

## 3. Before/after reproductions (public API)

`scripts/repro_phase4b1.py` drives the FastAPI app with the real engines and the real native host. The standalone request is held **after** the route's ownership check by wrapping the engine method it will call, so the same script runs against both versions.

| Case | `2aacb0f` | Phase 4B.1 |
|---|---|---|
| `vision_grid` | FAIL: Start overtook the pending request; running grid **4x4**; receiver rejected 6; motor applications 0 | PASS: Start waited; grid 6x4; rejected 0; applications 5 |
| `comms_source` | FAIL: Start overtook; comms source `StateSource`; 6 unprovenanced packets; **6 of 6** motor applications without classification provenance | PASS: Start waited; `ClassifierStateSource`; 0 unprovenanced; 0 of 6 |
| `failed_start` | FAIL: Start 500 `start_rollback_incomplete`; integrated session did **not** own the retained comms session; Stop with reader held **200** (comms still `start_failed`) | PASS: owned; Stop with reader held 500; replacement Start 409; Stop after release 200; native host released; next Start/Stop 200/200 |

## 4. Tests

`backend/tests/test_integration_phase4b1.py` (13 tests). The overlap schedules use deterministic barriers: the coordinator hooks `standalone_after_check` (hold the standalone operation inside the gate) and `before_gate` (Start has reached the gate). Nothing waits on a sleep to decide an ordering.

| Requirement | Test |
|---|---|
| Standalone vision config cannot change the integrated grid | `test_overlapping_vision_config_cannot_change_the_integrated_grid` |
| Standalone comms config cannot replace the classifier source | `test_overlapping_comms_config_cannot_replace_the_classifier_source` |
| Overlapping standalone start/send complete first, then integrated Start refuses | `test_overlapping_standalone_control_completes_first_or_is_refused` (3 routes) |
| Refusal decided under the gate | `test_standalone_refusal_is_decided_under_the_gate` |
| Unprovenanced packets cannot drive motors | `test_unprovenanced_receiver_applied_packets_never_drive_motors` (real receiver-applied standalone packets through an in-process bypass), `test_admission_requires_session_mapping_and_classification_provenance` (7 refusal reasons) |
| Live normalization and supported vision changes still work; restart | `test_live_normalization_and_supported_vision_changes_still_work` |
| Standalone configuration without integrated ownership | `test_standalone_configuration_works_without_integrated_ownership` |
| Failed Start: owned, Stop incomplete while reader held, replacement Start refused, retry releases process, pipes and readers, next Start works | `test_failed_start_retains_and_retries_the_provisional_comms_session` (real native EOF) |
| Normal start/stop regression | `test_normal_startup_and_shutdown_regression` |
| TD-15 indicator, nothing fabricated | `test_receiver_event_loss_marks_the_trajectory_incomplete` (log capacity 2) |

Results: see §5.

## 5. Validation results

| Suite | Result |
|---|---|
| `test_integration_phase4b1.py` (new) | **13 passed**, 5 of 5 consecutive runs (3.5–4.0 s); the native failed-start case runs with the real host (about 1 s) |
| `scripts/repro_phase4b1.py` | 3 of 3 FAIL at `2aacb0f`, 3 of 3 PASS now |
| `test_integration_phase4b.py` (existing) | **19 passed** |
| Full backend `pytest backend/tests` | **1447 passed, 12 skipped** (skips: 10 reference-compat without local `MEDT_REFERENCE_*` checkouts, symlink permission, webcam opt-in; the review already ran the reference tests and a physical webcam smoke test, and this change does not touch them) |
| Frontend `tsc --noEmit`, `npm run build` | Clean |
| Vitest | **68 passed** (1 new: incomplete-trajectory banner; contract key-set test now includes `trajectory`, fixtures regenerated from real published messages) |
| Playwright Chromium | **29 passed** |
| Resource cleanup | 0 `medt_fw_host` processes after every run; the failed-start test asserts the native host is `released`, the child has exited, all three pipes are closed and no reader thread is alive; every fixture asserts vision, comms and integrated sessions retired and `CommsEngine.shutdown()` released and retired |

## 6. Remaining deferred technical debt

- **TD-13:** unbounded open-frame source provenance under sustained truncation. Must be addressed before unrestricted endurance or resource-constrained fault testing.
- **TD-15:** bounded receiver-applied log; loss is now visible (indicator), not prevented.
- **TD-16:** exclusion is enforced at the API through the operation gate; direct in-process engine calls are outside it (not a supported workflow).
- **TD-17:** Phase 3.11 delayed EOF status after a valid Start (accepted limitation).
- **TD-18:** Phase 4B stale `running` republication after Stop (accepted limitation).
- TD-09 to TD-14 unchanged (see `technical-debt.md`).

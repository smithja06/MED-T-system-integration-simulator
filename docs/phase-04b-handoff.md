# Phase 4B Handoff: Vision-to-Tactile Functional Integration

**Status:** implemented and tested locally. **Not independently reviewed.** Phase 5 not started.
**Baseline:** Phase 3 accepted at `0b1f65e`, Phase 4A at `176df39`.
**Commits:** `c17c43f` (backend coordinator, comms extensions, API, tests), `31917f0` (frontend workspace and tests), plus the documentation commit that adds this file.

## 1. What was built

An integrated session runs the full pipeline:

source (synthetic / recorded video / webcam) → vision (Canny edge density + DIS flow) → Phase 4A classification → canonical whole-batch export → V1 → virtual UART → receiver → receiver-authorized output → Integrated workspace.

- **Experimental 6×4:** `Experimental24Receiver` → modeled `ErmArray` (24 channels), driven only from receiver-applied commands at receiver virtual time.
- **Legacy 4×4:** the unchanged production sketch in the native host → firmware-observed LED output, shown in canonical patch layout.

Reference: `docs/integrated-runtime.md`; decision record: ADR-0014.

## 2. Code changes

| Area | Change |
|---|---|
| `backend/medt_sim/integration.py` (new) | `IntegrationConfig` (pinned vs live fields), example mappings, `ClassifierStateSource`, `IntegratedSession`, `IntegrationCoordinator` (start/stop/restart/pause/resume, vision updates, ownership, health, classification, latest-valid candidate, receiver-applied application, snapshot, publisher) |
| `backend/medt_sim/comms/runtime.py` | Opt-in only: pluggable state source factory; a source may return no command (`counts.no_command`, `no_command_reason`); per-session `valid_nibbles` for the experimental profile; bounded receiver-applied log (`rx_applied`, 4 096) and settled horizon; `receiver_applied_since()` |
| `backend/medt_sim/comms/receivers.py` | `Experimental24Receiver(valid_nibbles)`; diagnostic snapshot reports legacy LED semantics only for legacy nibbles |
| `backend/medt_sim/api.py` | `/api/integrated/*`, `/ws/integrated`; `409 integrated_session_active` on standalone vision/comms control while owned; `/api/config` routed through the integrated session (grid pinned); subscriber cap 4 → 6 |
| Frontend | `contracts/integrated.ts`, `hooks/useIntegratedStream.ts`, `workspaces/IntegratedWorkspace.tsx` (sections A–F plus metrics), API client methods, navigation entry, styles |

Unchanged: V1 frame format, CRC, COBS, golden fixtures, the pinned sketch, native semantics, UART timing, the vision engine and the Phase 4A components.

## 3. Requirements mapping

| Requirement | Where |
|---|---|
| Session lifecycle, ownership, blocking standalone controllers | `IntegrationCoordinator.start/stop/restart/pause/resume/update_vision`, `owns_resources`, API guard; tests I, API |
| Provenance links frame ↔ result ↔ packet ↔ wire id ↔ receiver event ↔ application | `source_frame` on every packet; application entries; test A |
| Mapping and profile pinned; live-editable settings documented | `IntegrationConfig`, `LIVE_FIELDS`; `integrated-runtime.md` §4; test H |
| Motors only from receiver-accepted states, receiver virtual time, in order | `_apply_receiver_events`, `_apply_one`; ADR-0014; tests A, C, E |
| Drop/reject = no new command | tests D, E; `integrated-runtime.md` §7 |
| Time model, latest-valid bounded policy | `integrated-runtime.md` §5–6 |
| UI sections A–F, patch inspector | `IntegratedWorkspace.tsx`; jsdom and Chromium tests |
| Metrics labelled virtual vs wall | Metrics panel, classification panel, `integrated-runtime.md` §5, §11 |
| Typed API/WS | `api.py`, `contracts/integrated.ts` (key-set test against real snapshots) |
| TD-11 | Partially addressed (see §7) |
| TD-13 | Documented limitation (`integrated-runtime.md` §12, TD register) |
| Phase 4A `model_validate_strings` overstatement | Corrected in `tactile-components.md` §10 and `phase-04a-handoff.md` |

## 4. Tests

| Suite | Result |
|---|---|
| `backend/tests/test_integration_phase4b.py` (new, 19 tests, real threads, real native host) | **19 passed**, three consecutive runs (14.6–15.9 s) |
| Comms, native, API, tactile regressions | **1299 passed, 2 skipped** |
| Existing API + comms + native suites before the API change | **631 passed, 2 skipped** (matches Phase 3.11) |
| Full backend `pytest backend/tests` | **1434 passed, 12 skipped** (see deviation 6) |
| Frontend `tsc --noEmit`, `npm run build` | Clean |
| Vitest (jsdom) | **67 passed** (11 new in `integrated.test.tsx`) |
| Playwright Chromium (real backend, production build) | **29 passed**, two consecutive runs (5 new in `e2e/integrated.spec.ts`, including the native legacy profile) |
| Leaked `medt_fw_host` processes after each run | 0 |

Brief test categories:

| | Test(s) |
|---|---|
| A synthetic pipeline | `test_a_synthetic_pipeline_is_receiver_authorized_with_linked_provenance`, `test_a_recorded_video_runs_end_to_end` (generated MJPG clip in a temporary media dir) |
| B both profiles | `test_b_native_legacy_profile_drives_the_actual_firmware`, `test_b_experimental_profile_uses_the_canonical_6x4_grid`; e2e native legacy |
| C delay | `test_c_delayed_packet_applies_only_at_receiver_time` (300 ms) |
| D drop / no command | `test_d_dropped_packets_apply_nothing_and_motors_keep_evolving`, `test_d_no_new_command_lets_the_configured_expiry_happen`; e2e drop |
| E corrupt / truncate | `test_e_corrupted_or_truncated_packets_never_drive_motors` (both) |
| F non-actionable | `test_f_non_actionable_classification_sends_nothing` |
| G explicit off | `test_g_explicit_off_is_a_received_command_not_a_missing_one`; e2e explicit off |
| H config change | `test_h_pinned_configuration_and_restart_with_a_new_mapping`, `test_h_vision_source_change_keeps_the_integrated_session`; e2e restart |
| I lifecycle | `test_i_start_stop_restart_and_standalone_exclusion`, `test_i_refuses_to_start_over_a_running_standalone_session`, `test_i_startup_failure_rolls_back_everything_it_acquired`, `test_i_native_failure_is_shown_and_never_authoritative`, `test_api_routes_guard_standalone_control_and_publish` |
| J Chromium | `frontend/e2e/integrated.spec.ts` (5 tests) |

Commands:

```
PYTHONPATH=backend .venv/Scripts/python -m pytest backend/tests/test_integration_phase4b.py
PYTHONPATH=backend .venv/Scripts/python -m pytest backend/tests
cd frontend && npx tsc --noEmit -p . && npx vitest run && npm run build && npx playwright test
```

## 5. Measurements

This machine, synthetic `global_translation`, 20 Hz send, 6 s per profile:

| | experimental24 | legacy16 |
|---|---|---|
| Classification rate (wall) | 30.3 Hz | 29.9 Hz |
| Classification time (wall, mean) | 5.39 ms | 1.33 ms |
| Classified / sent / superseded unsent | 180 / 117 / 62 | 180 / 118 / 62 |
| Receiver accepted / applied | 117 / 117 | 118 / 118 |
| Virtual enqueue → application | 1 649.3 µs (exact delimiter arrival, 19-byte frame) | 50 000–52 000 µs (`firmware_consumed_by_window_end`) |
| Capture → classified (wall, one sample) | 20.8 ms | 15.8 ms |

The vision rate (~30 Hz) is above the send rate (20 Hz), so about a third of actionable results are superseded before a tick. That is the intended latest-valid behaviour.

## 6. Deviations and decisions

1. **Experimental receiver nibble set.** The nine-state example mapping uses wire states that are not legacy nibbles, so for integrated experimental sessions the encoder and `Experimental24Receiver` validate against the mapping's wire states. The wire format is unchanged (ADR-0014 §4).
2. **Shared engines.** The coordinator uses the process-wide `Engine` and `CommsEngine` and enforces exclusion at the API (TD-16).
3. **Pause** pauses the vision source only. Comms keeps ticking (without commands), so motor expiry stays observable.
4. **Unavailable patches.** The default `unavailable_policy` is `no_command`: one unavailable patch makes the batch non-actionable. `mapping` sends the mapping's explicit unavailable entry.
5. **Subscriber cap** raised from 4 to 6 because one tab now opens three streams.
6. **Reference-compatibility tests skipped.** `MEDT_REFERENCE_ROOT` / `MEDT_REFERENCE_MAIN_ROOT` checkouts were not present in this session, so 10 reference-compat tests skipped (Phase 3.11 ran with them: 2 skips). Phase 4B does not touch `vision/reference/`. Re-run with the checkouts for full evidence.
7. **Coordinator state.** `state` is the coordinator's state (`idle` with no current session); the last session remains visible as history with `current: false`.
8. **Test hooks.** `IntegrationCoordinator._test_hooks["before_comms_start"]` exists for the startup-failure test only.

## 7. Technical debt

- **TD-11:** partially addressed. The Integrated workspace shows unresolved/incomplete/dropped/no-command totals, per-packet outcome and `reason_basis` (host-inferred labelled), mixed provenance and evidence-skipped applications. Not shown: outstanding receiver-event counts, per-event receiver details, accounting-recovery state.
- **TD-13:** unchanged; documented as a limitation for integrated sessions with sustained truncation.
- **TD-15 (new):** bounded receiver-applied log and 10 ms polling; loss is counted.
- **TD-16 (new):** API-level exclusion over shared engines.

## 8. Limitations

- Webcam sources work through the vision engine but have no automated test.
- All classifiers, mappings and motor parameters are examples (`EXPERIMENTAL EXAMPLE - not a team-approved configuration`). The modeled motor response is not measured behaviour.
- The legacy profile has no motor model; its output is the firmware's LED drive.

## 9. Decisions (project lead, after the Phase 4B report)

| Question | Decision | Status in code |
|---|---|---|
| Which classifier, mapping and motor parameters replace the examples? | Keep the configurable examples until the team supplies its actual algorithms and hardware parameters. | As built: all presets selectable and labelled `EXPERIMENTAL EXAMPLE`. |
| Should the experimental receiver accept exactly the mapping's wire states? | Yes, provided the mapping is pinned per session and the behaviour is explicitly experimental. | As built: mapping and nibble set fixed at session start (changing either needs a restart); the workspace shows an "Experimental receiver policy" notice listing the accepted states. |
| Unavailable-patch policy default? | No new command for the entire batch. | As built: `unavailable_policy = "no_command"` is the default. |
| Move standalone exclusion into the engines? | Defer unless a supported integrated workflow can bypass ownership. | Checked: every state-changing vision and comms route is guarded; `/api/config` is routed through the integrated session (grid refused); the webcam probe is refused while any webcam session runs and changes no engine state. Only direct in-process engine calls bypass it, which is not a supported workflow. TD-16 stays deferred. |

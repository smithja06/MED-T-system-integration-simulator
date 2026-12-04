# Integrated vision-to-tactile runtime (Phase 4B)

This document describes the integrated pipeline: one session that runs the accepted vision engine, the Phase 4A tactile components and the Phase 3 comms runtime together. Code: `backend/medt_sim/integration.py` (`IntegrationCoordinator`). UI: the **Integrated pipeline** workspace (`frontend/src/workspaces/IntegratedWorkspace.tsx`). Decision record: [ADR-0014](adr/0014-integrated-session-and-receiver-authority.md).

Every classifier, mapping and motor parameter used here is an **example** (`EXPERIMENTAL EXAMPLE - not a team-approved configuration`). The experimental 24-patch receiver is not production firmware. Modeled motor values are not measurements.

## 1. Pipeline

```
source (synthetic | recorded video | webcam)
  -> vision Engine session: preprocessing, Canny edge density, DIS flow  -> FeatureFrame        [vision threads]
  -> classify_feature_frame (pinned classifier + mapping, live normalization) -> TactileFrameResult [coordinator thread]
  -> canonical export: experimental_wire_states() | legacy_wire_states()  (whole batch or nothing)
  -> ClassifierStateSource.next(): newest NEW actionable result, sent once                       [comms worker]
  -> V1 encode (CRC-16, COBS) -> virtual UART (delay, drop, corrupt, truncate, FIFO)
  -> receiver: Experimental24Receiver (6x4) | native legacy firmware (4x4)
  -> receiver-APPLIED event log (comms runtime)
  -> ErmArray.apply_wire_states at receiver virtual time, pinned mapping                         [coordinator thread]
     | firmware-observed LED output (legacy profile; no motor model)
  -> snapshot -> /ws/integrated -> Integrated workspace
```

No algorithm is duplicated. The coordinator only orchestrates `Engine`, `classify_feature_frame`, `CommsEngine` and `ErmArray`.

## 2. Profiles

| Profile | Grid | Receiver | Tactile output | Wire states |
|---|---|---|---|---|
| `experimental24` | 6x4 (24 patches) | `Experimental24Receiver` (simulator-only, exact delimiter-arrival time) | Modeled `ErmArray` (24 channels), driven only by receiver-applied commands | The pinned mapping's wire states |
| `legacy16` | 4x4 (16 patches) | Production LED sketch, native build, mock HAL (ADR-0003) | Firmware-observed GPIO/PCA9685 drive, shown in canonical patch layout | Legacy nibbles `0,1,2,4,5,6,8,9,10`; state 0 is 25 %, 1 Hz (not off) |

The profile fixes the vision grid. While an integrated session runs, a grid change is refused (`409`).

**Receiver nibble set (experimental profile).** The Phase 4A nine-state example mapping uses wire states 1–8 and 15, which are not all legacy nibbles. For an integrated experimental session the encoder and the experimental receiver are therefore pinned to exactly the mapping's wire states (`CommsSession.valid_nibbles`). The V1 frame layout, CRC and COBS are unchanged; only the experimental receiver's validity set changes, and only for that session. A packet with a nibble outside the set is rejected by the receiver. The standalone comms workspace and the native profile are unaffected. This policy is explicitly experimental (the workspace shows an "Experimental receiver policy" notice) and is accepted only because the mapping is pinned for the session (project-lead decision, `phase-04b-handoff.md` §9).

## 3. Session lifecycle and ownership

`IntegrationCoordinator` owns at most one integrated session. That session coordinates exactly one vision session and one comms session through their accepted lifecycles (ADR-0011, ADR-0013, Phase 3.10/3.11 transaction rules). No weaker lifecycle is introduced.

| Operation | Behaviour |
|---|---|
| Start | Refused if a standalone vision or comms session is running (`integration_busy`); ended/idle standalone sessions are stopped first. Then: vision grid set from the profile → comms configured (profile, send rate, UART, pinned nibble set) → vision start → comms start with the classifier state source → coordinator thread → continuous transmission. Any failure rolls back everything acquired. If `CommsEngine.start` fails and leaves its provisional session retained in `start_failed` (for example a native EOF with the stdout reader still alive), the integrated session adopts exactly that session (identified as new and carrying this session's classifier source) and stays current as `start_failed` (Phase 4B.1). |
| Stop | Joins the coordinator thread, stops continuous transmission, stops the comms session (physical release **and** accounting; a retained `start_failed` comms session is retried through the accepted comms Stop), applies the final receiver events, stops the vision session. Reports success only when everything is retired and the comms session is no longer current; otherwise the session stays current (`retiring` / `start_failed`), Stop returns `500 stop_incomplete` and can be retried. No standalone cleanup is ever needed. |
| Restart | Stop, then Start with the requested configuration. This is how pinned settings change. |
| Pause / Resume | Pause/resume the vision source. No new frames → no new results → no packets; the receiver timeline (and motor expiry) keeps advancing. |
| Source change | `PATCH /api/config` (source, preprocessing, edge, flow; not grid) is routed to `IntegrationCoordinator.update_vision`. A source change starts a new vision session inside the same integrated session; both vision session ids are recorded. |

**Exclusion (operation gate, Phase 4B.1).** While an integrated session exists, including `start_failed` or `retiring`, the standalone vision and comms state-changing routes return `409 integrated_session_active`. The ownership check and the mutation are one critical section: every standalone state-changing route runs through `IntegrationCoordinator.standalone(fn, ...)` (or `route_vision_config` for `/api/config`), which holds the coordinator's operation gate, and integrated Start, Stop, Restart, Pause, Resume, configuration and vision updates hold the same gate. A standalone operation therefore either completes entirely before integrated ownership is acquired (Start then configures the engines itself, or refuses if a standalone session now exists) or is refused/routed afterwards. Lock order: gate → coordinator lifecycle → engine/comms locks. The coordinator thread, the publisher, status routes and WebSockets never take the gate. A gate wait longer than 30 s returns `409 integration_busy`.

**Experiments (Phase 5A).** `configure_and_start(vision_patch, integration_patch, owner)` configures the vision engine and the integrated session and starts it in one operation-gate section, then records the experiment as the session's owner. While an experiment owns the session:
- integrated Stop, Restart, Pause, Resume and configuration without that owner return `409 experiment_active`;
- standalone routes keep returning `409 integrated_session_active`.

The experiment runner stops the session with its owner id and then restores the previous configuration (`performance-lab.md` §5).

**Health.** The coordinator marks the integrated session `error` (and stops showing current output) if the comms session leaves `running`, the comms worker exits, the native host fails or the vision session errors. Stop is still required to release resources.

## 4. Configuration: pinned and live

| Field | When it applies |
|---|---|
| `profile`, `strategy`, `experimental_mapping`, `legacy_mapping` | Pinned per session (restart) |
| `unavailable_policy` (`no_command` default, `mapping`) | Pinned |
| `motor` (`ErmParams`; default `command_timeout_us` 250 000) | Pinned |
| `send_hz`, `uart` (baud, delay, drop/corrupt/truncate probability, seed, FIFO) | Pinned |
| `normalization` (edge/motion ranges, motion source) | **Live**. A new normalization applies to the next classified frame and its id is recorded in that result's provenance |
| Vision settings except grid | Live, through the vision engine's own rules (some start a new continuity generation or vision session) |

The mapping and classifier snapshots are recorded by id (`config_id()`) in every packet's `source_frame`. A packet is never interpreted under a different mapping: an application whose `mapping_id` differs from the session's is skipped and reported.

## 5. Time model

Five clocks are kept separate and labelled wherever they are shown:

| Clock | Source | Used for |
|---|---|---|
| Source time | `FeatureFrame.source_time_s` with its `time_basis` (video position, synthetic index, webcam capture) | Provenance |
| Vision wall clock | Engine monotonic ns (capture, processing) | Vision FPS, capture → classified latency |
| Classification wall clock | `perf_counter` in the coordinator | Classification rate and duration |
| Comms virtual time | Starts at 0 per comms session; advances one send period per tick; the worker paces ticks in wall time | Packet enqueue, UART serialization/delay, delivery, receiver application |
| Motor time | **Equal to comms virtual time** | `ErmArray` command times, expiry, pulse phase, response trace |

A receiver-applied command is applied to the motors at `ceil(vt_applied_us)`: the first integer microsecond at which the receiver has applied it. Between commands the motors advance to the comms session's settled virtual horizon, so expiry and pulses evolve even when no packet arrives. Wall-clock and virtual latencies are never added together.

## 6. Freshness policy (latest-valid, bounded)

- The coordinator classifies the newest vision frame once. Only the newest result is kept as the transmit candidate.
- Each comms tick sends the candidate **once** if it is new and actionable. Otherwise the tick sends nothing and records why (`no_command_reason`: no result yet, no new result, not actionable).
- An actionable result replaced before any tick sent it is counted as `superseded_unsent`. Vision frames the coordinator never saw are counted as `frames_skipped`.
- A stale result is never re-sent as fresh and nothing is fabricated to fill a tick.

## 7. Actionability and fault semantics

| Situation | Packet | Motors |
|---|---|---|
| Actionable batch (every patch has a command) | One V1 packet | Applied when the receiver applies it |
| Any patch unavailable (for example no flow history), policy `no_command` | None | Unchanged (no implied off) |
| Any patch unavailable, policy `mapping` | Sent with the mapping's explicit `unavailable` entry (the example maps it to off) | As received |
| Classification error | None | Unchanged |
| Explicit off (for example `e0_m0` → wire 15) | Sent | Channels commanded off at receiver time |
| Packet dropped / FIFO overflow | Lost | **No new command**; previous command continues until its configured expiry |
| Corrupted / truncated → receiver rejection or `incomplete` | Not applied | No new command |
| `receiver_unresolved`, `abandoned`, host-inferred outcome | Not applied | No new command |
| Accepted but `mixed` frame provenance | Not applied (reported as skipped) | No new command |
| Native host failure | — | No current output; session `error` |

The applied states are the **receiver-decoded** states, never the transmitted or intended ones.

**Final admission (Phase 4B.1).** A receiver-applied event becomes an integrated application only if all of these hold; otherwise it is recorded as a skipped application with the reason:

- confirmed receiver evidence: basis `receiver` (experimental) or `firmware_observed` (legacy), single-packet frame provenance;
- the packet's `source_frame` names this integrated session;
- it names a classification result (`result_seq`) of one of this session's vision sessions;
- the classifier id and the pinned mapping id (experimental) or legacy mapping id match the session.

A packet from a standalone source (no integrated provenance) can therefore never drive the integrated motors, even with valid wire states.

## 8. Provenance links

Every link is carried on records rather than reconstructed:

```
vision session id + frame_id  ->  result_seq (classification, with classifier / normalization / mapping ids)
  -> packet_seq / wire_frame_id (comms record; source_frame = full classification provenance)
  -> receiver outcome (result, reason, reason_basis, frame_provenance, decoded_states, vt_applied_us)
  -> application entry (index in receiver-applied log, packet_seq, result_seq, frame_id, vt_motor_us)
```

`GET /api/comms/packets/{session}/{seq}` returns the full record for any packet in the integrated workspace.

## 9. API

All `POST`/`PATCH` routes require the control token (ADR-0012).

| Route | Purpose |
|---|---|
| `GET /api/integrated/status` | Snapshot (same shape as the WebSocket message) |
| `GET /api/integrated/config`, `PATCH /api/integrated/config` | Requested configuration; pinned fields refused (`409 integration_busy`) while running |
| `POST /api/integrated/start`, `stop`, `restart`, `pause`, `resume` | Lifecycle |
| `WS /ws/integrated` | Snapshot stream (~10 Hz) with `seq` and `epoch_wall_time` |

Performance instrumentation (Phase 5A): the coordinator emits `classified`, `applied`, `application_skipped` and `motor_advance` events (wall-clock classify/export/motor timings and virtual enqueue/delivery/application times) to an optional `event_sink`. See `performance-lab.md`.

The subscriber cap is 6 sockets in total (one dashboard tab opens live, comms and integrated streams).

## 10. UI (Integrated pipeline workspace)

- **A. Session controls:** profile, classifier, mapping, unavailable policy, UART faults, motor timeout; session, vision and comms ids; pinned settings locked while running; example and experimental labels.
- **B. Vision:** source, preprocessed, edges, edge density, DIS flow and motion views, only for frames of this integrated session.
- **C. Classification:** category grid in canonical order with wire state, actionability and reason; timing labelled wall clock.
- **D. Packets:** packets linked to result and frame ids, faults, receiver outcomes (mixed and host-inferred labelled), virtual timing.
- **E. Tactile output:** modeled ERM grid (commanded drive, explicit off, expiry, modeled speed) and a response trace in virtual time, or firmware-observed LEDs in canonical layout; last receiver application and whether it lags the newest result.
- **F. Patch inspector:** raw and normalized features, availability, category, intended, transmitted and receiver-applied state, motor command and modeled response.
- **Metrics:** vision FPS (wall), classification rate (wall), counts, receiver-authorized applications, motor virtual time.

## 11. Measured behaviour (this machine, synthetic `global_translation`, 20 Hz, 6 s)

| | experimental24 | legacy16 |
|---|---|---|
| Classification rate (wall) | 30.3 Hz | 29.9 Hz |
| Classification time (wall, mean) | 5.39 ms | 1.33 ms |
| Results classified / sent / superseded unsent | 180 / 117 / 62 | 180 / 118 / 62 |
| Receiver accepted and applied | 117 / 117 | 118 / 118 |
| Virtual enqueue → receiver application | 1 649.3 µs (19-byte frame, exact delimiter arrival) | 50 000–52 000 µs (firmware consumed by window end) |
| Capture → classified (wall, one sample) | 20.8 ms | 15.8 ms |

The legacy virtual latency reflects the native host's observation window (`firmware_consumed_by_window_end`), not a firmware property.

## 12. Limitations

- The coordinator polls at 10 ms. A receiver-applied event log larger than 4 096 entries between two polls would be lost and counted (`rx_events_lost`); at the supported send rates this does not happen. If it does, the snapshot reports `trajectory.complete = false` with the number of lost events, and the workspace shows an **Incomplete trajectory** banner (TD-15). Lost commands are never applied or substituted.
- **Status publication (accepted, deferred).** Delayed background publication can briefly republish an old `running` snapshot after Stop has published `idle` (TD-18). The next publication is correct; control decisions never use published snapshots.
- **Native EOF status (Phase 3.11, accepted, deferred).** After a valid Start, a delayed EOF callback can briefly leave the comms status `running` while native health already shows the failure (TD-17). Send fails closed and earlier confirmed history is intact.
- The first frame of every vision session or continuity generation has no flow history. With `no_command` it produces no packet.
- TD-13 is resolved (Phase 5B): open-frame provenance is bounded (`FrameSources`; first/last 8 identities, exact total, truncation flag). See `technical-debt.md`.
- Webcam sources are supported through the vision engine but are not covered by automated tests (no camera in CI).
- Motor parameters, mappings and classifier thresholds are examples. Nothing here is a clinical or hardware-validated setting.

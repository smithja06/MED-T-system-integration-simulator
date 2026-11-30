# Development Roadmap

Today is 2026-11-29. Systems Control demonstration: **2026-12-01**. Subteam use: **2026-12-03**. Project lead supervision budget: about 6 h, plus remote CLI.

**Scheduling reality:** Phases 2-4 must largely land by Dec 1. That is only achievable with the narrow scope below. Each phase is gated by project-lead review (and Codex review where time allows), and each ends in a local commit.

| Phase | Target | Supervision |
|---|---|---|
| 2: CV pipeline and initial dashboard | Nov 30 AM | 1.5 h |
| 3: Production binary comms and firmware simulation | Nov 30 PM | 1.5 h |
| 4: Classification and virtual tactile output | Dec 1 AM | 1 h |
| 6 (demo slice): integrated demonstration | Dec 1 | 1 h |
| 5: Compensation and performance instrumentation | Dec 2 | 0.5 h |
| 7: Team distribution and reliability | Dec 2-3 | 0.5 h |
| 8: Hardware in the loop | after Dec 3, hardware-gated | — |

---

## Phase 2: Functional CV pipeline and initial dashboard

- **Objective:** video or webcam → production-derived edge density and DIS → canonical 6×4 `PatchFeatures`, visible live in the browser.
- **Dependencies:**
  - Phase 1 review;
  - confirmation that vendoring Apache-2.0 MED-T code into this repository is authorised (Q-08);
  - Python 3.11-3.13 recommended. 3.14 works locally, but wheel availability for other subteams must be checked.
- **Tasks:**
  1. `pyproject.toml` / `requirements.txt` (opencv-python, numpy, fastapi, uvicorn, pydantic, psutil, pyserial, pytest).
  2. `simulator/contracts/` with frame, features, timing and config models.
  3. `simulator/cv/production/{dis_flow,edge_density}.py`, vendored with provenance headers. Add `PROVENANCE.md` and the NOTICE file.
  4. `simulator/sources/`: video file (realtime and every_frame modes), webcam, synthetic (moving bars and checkerboard for deterministic tests).
  5. `simulator/runtime/engine.py`: capture and processing threads, latest-frame slots, stop event.
  6. `simulator/server/app.py`: start/stop/config REST, WebSocket for preview (JPEG, ≤ 12 FPS) and features (10 Hz).
  7. `static/`: Live workspace with a 6×4 overlay, edge and motion heatmaps, and FPS.
  8. Copy `IMG_4228.MOV` into `samples/`, or document a fetch step. It is 14.7 MB and Apache-2.0; ask the lead before committing media (Q-09).
- **Tests:**
  - `test_edge_density_compat`: the vendored function equals the `ast`-extracted original on 10 frames (skipped without `MEDT_REFERENCE_ROOT`).
  - `test_dis_grid_compat` (with `bounds="dis_floor"`).
  - `test_patch_indexing`: a synthetic bright square in patch (r=1, c=3) gives a maximum at index 7.
  - `test_engine_shutdown`: start and stop 20 times with no leaked threads.
- **Acceptance:**
  - `python -m simulator.server` opens the UI and plays `IMG_4228.MOV` with live 6×4 edge and motion values.
  - Desktop processing is ≥ 30 FPS at 240×320.
  - All tests pass.
  - Every vendored function has a provenance header.
- **Risks:** R-01, R-05, R-08.
- **Deferred:** compensation beyond `none`; classification; React.

## Phase 3: Production binary communication and firmware simulation

- **Objective:** run real V1 packets through a virtual UART into the **real** V1 firmware, compiled natively, with a packet inspector.
- **Dependencies:** Phase 2; g++ available (MinGW here; WSL2 or Linux g++ for others).
- **Tasks:**
  1. `simulator/protocol/v1.py`: production-derived encoder; codecs `v1_bd_nibble`, `sk17_dense`.
  2. Promote the Phase 1 spike to `simulator/protocol/fixtures/`. The fixtures are stored as JSON with a manifest (reference SHA, generator), so tests run with no reference checkout.
  3. `simulator/firmware/vendored/ESP32_CodeForHeatmap.cpp`, an unmodified copy with SHA, plus the mock HAL with virtual µs clock and trace, plus `host_main.cpp` (stdin/stdout protocol), plus `build.py`.
  4. `simulator/firmware/bridge.py` (subprocess lifecycle, lock-step time).
  5. `simulator/transport/virtual_uart.py` (byte timing, bounded FIFO, seeded faults).
  6. `simulator/firmware/compat_decoder.py` for 24-patch V1, labelled as an adapter.
  7. Packet inspector workspace: hex, fields, CRC, accept or reject, fault sliders.
- **Tests:**
  - `test_v1_encoder_golden` (byte equality);
  - `test_native_decoder_golden` (the 9 Phase 1 cases plus fuzz: 1 000 random corruptions, none accepted with a wrong CRC, unless a CRC collision is explicitly computed);
  - `test_compat_decoder_matches_native` at N=16 on the same corpus;
  - `test_uart_timing` (a 19-byte packet takes 1.649 ms at 115200 8N1);
  - `test_vendored_unmodified` (hash equals the manifest).
- **Acceptance:**
  - The live pipeline sends V1 packets at 20 Hz.
  - Firmware-applied grids are visible.
  - Injecting 10 % bit errors shows matching rejected-packet counts in host-side diagnosis.
  - Native firmware is clearly labelled "production firmware (native build)".
- **Risks:** R-03, R-04, R-06.
- **Deferred:** legacy JSON firmware; a derived 24-channel sketch (needs Q-03).

## Phase 4: Classification and virtual tactile output

- **Objective:** configurable classification into codec states; virtual LED 4×4 (from firmware trace) and ERM 6×4 (model) output.
- **Tasks:**
  1. `classify.py`: `percentile_frame`, `minmax_frame`, `fixed`; EMA; hysteresis; presets `v1_9state` and `intensity5_experimental`.
  2. `PatchToChannelMap` profiles `led_4x4_v1` (with a declared 6×4 → 4×4 reduction) and `erm_24_provisional`.
  3. `output/led_matrix.py` (trace → perceived brightness); `output/erm_model.py`.
  4. Tactile workspace: channel map, motor response plots.
- **Tests:**
  - `test_hysteresis` (no chatter on a value oscillating ±ε around a threshold);
  - `test_led_reconstruction` (the ramp packet gives the expected per-LED duty within 2 %);
  - `test_erm_step_response` (63 % at τ_up);
  - `test_preset_roundtrip`.
- **Acceptance:**
  - Switching preset or codec live takes effect within 1 s.
  - The LED view matches the firmware transpose.
  - The ERM view shows commanded versus estimated response, with a "provisional model" badge.
- **Deferred:** a perceptual pattern library; calibrated ERM constants.

## Phase 5: Ego-motion compensation and performance instrumentation

- **Tasks:**
  - Compensation methods `median`, `affine_ransac`, and `homography_orb` (production-derived), with status propagation and an optional suppress-on-failure;
  - full telemetry (§5.1 of the architecture doc), p50/p95/p99, `psutil`, measurement classes;
  - the Performance workspace;
  - a `desktop_constrained` Docker profile, if Docker is available.
- **Tests:**
  - synthetic global translation and rotation: residual magnitude < 10 % of raw for median (translation) and affine (rotation);
  - `test_homography_compat` against the original;
  - telemetry percentile correctness.
- **Acceptance:** on `IMG_4228.MOV`, the UI shows raw versus residual side by side with per-stage timing and a compensation success rate.
- **Risks:** R-07 (homography cost), R-10.

## Phase 6: Integrated demonstration and validation

- **Tasks:**
  - a scripted demo config (`configs/experiments/demo_dec1.json`);
  - a recorded-run export (JSONL plus CSV);
  - an Experiments workspace to batch-run a config over a video in `every_frame` mode;
  - an end-to-end latency report;
  - a demo checklist.
- **Tests:**
  - an end-to-end deterministic run of `IMG_4228.MOV` produces an identical packet stream hash across two runs;
  - a Playwright smoke test (page loads, start/stop) if time allows.
- **Acceptance:** `mvp-acceptance-criteria.md` §1 is satisfied.

## Phase 7: Team distribution and reliability

- **Tasks:**
  - a one-command setup (`scripts/setup.ps1` and `setup.sh`);
  - a prebuilt firmware host binary or a documented g++ requirement;
  - a pinned dependency lock;
  - a user guide per subteam;
  - error handling for missing webcam, missing g++ and an occupied port;
  - log files;
  - an optional move to Vite, React and TS if UI complexity warrants it.
- **Acceptance:** a clean Windows machine goes from zero to a running demo in ≤ 15 min following the README. Two subteam members complete this unaided.

## Phase 8: Hardware in the loop

- **Dependencies:** DFR1154 transport (Q-05), ESP32-S3 board config (Q-04), ERM driver topology (Q-06), CM4 availability.
- **Tasks:**
  - a PySerial transport to a physical ESP32 running V1 firmware;
  - a physical camera source;
  - a `simulator.bench` headless runner for the CM4 that exports `cm4_measured` telemetry;
  - ERM calibration from bench data;
  - an ERM firmware simulation once ERM firmware exists (same native host approach).
- **Acceptance:** the same packet stream drives the virtual and physical LED boards with identical applied grids, and CM4-measured stage timings are imported into the dashboard.

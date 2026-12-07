# Development Roadmap

> **Historical plan; current status (0.10.0rc2, 2026-12-06).** Phases 2-7 are implemented in software, plus
> dashboard-started constrained runs with frame review (ADR-0017). Phase 8 (hardware in the loop) has not started:
> nothing has run on a physical Raspberry Pi, ESP32 or motor. The status lines and dates below are as written at the time.

Updated 2026-11-29 after Phase 2. Systems Control demonstration: **2026-12-01**. Subteam use: **2026-12-03**. Project lead supervision budget: about 6 h, plus remote CLI.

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

## Phase 2: Functional CV engine and React dashboard (**complete, awaiting review**)

Scope, results and deviations are in `phase-02-handoff.md`; criteria are in `phase-02-acceptance-criteria.md`.

**Delivered:**
- synthetic, video and webcam sources;
- shared preprocessing;
- independent edge-density and DIS extractors (production-derived, reference-tested);
- `FeatureFrame` contracts;
- threaded latest-frame engine;
- measured telemetry;
- FastAPI + WebSocket;
- React/TS/Vite Live workspace;
- optional experimental homography compensation;
- the `CombinedStrategy` extension point.

**Carried forward:**
- median and affine compensation (Phase 5);
- Docker-constrained profile (Phase 5, optional);
- experiment recording (Phase 6).

---

## Phase 2.1: Review remediation (**complete, awaiting re-review**)

See `phase-02.1-handoff.md` and `phase-02-review-remediation.md`. Resolved:
- the three blockers (RT-01, PERF-01, API-01);
- RT-02, RT-03, CV-01, CV-02, CV-03, UI-01, SETUP-01, PROV-01, EXT-01 (essential).

Partially resolved: API-02, COMP-01. Deferred: FW-01 to Phase 3.

---

## Phase 2.2: Retirement and publication integrity (**complete, awaiting re-review**)

RT-01A, PUB-01 and PERF-01A closed with deterministic tests, plus RT-01B, CV-03, UI-01, PERF-01B and API-02 remainders. See `phase-02.2-handoff.md`.

---

## Phase 3: Production binary communication and firmware simulation

> **Status (2026-11-30): implemented, awaiting review.** See `docs/phase-03-handoff.md` and `docs/phase-03-acceptance-criteria.md`.
>
> The final paths differ from the task list below. Everything lives under `backend/medt_sim/comms/` (`v1.py`, `uart.py`, `states.py`, `receivers.py`, `native_host.py`, `runtime.py`, `native/`, `fixtures/`), and the build script is `scripts/build_native.py`.

- **Objective:** run real V1 packets through a virtual UART into the **real** V1 firmware, compiled natively, with a packet inspector.
- **Dependencies:**
  - Phase 2;
  - g++ available (MinGW here; WSL2 or Linux g++ for others).
- **Phase 2.1 requirements (FW-01, ADR-0011):**
  - Before accepting native integration, the native harness must:
    - assert complete decoded arrays;
    - preserve the last valid state after rejects;
    - record timestamped GPIO/PWM traces;
    - advance the virtual µs clock in `delayMicroseconds`;
    - test split arrivals, corruption, truncation with and without a delimiter, overflow and recovery, duplicate ids, and wraparound at 0xFFFF;
    - keep legacy arrival-order behaviour and the channel transpose.
  - The firmware subprocess and virtual UART are **session-owned** resources with bounded shutdown.
  - Host identity `(session_id, frame_id, config_revision)` stays separate from the 16-bit V1 wire id.
  - g++ becomes a prerequisite.
- **Phase 1.1 constraint (ADR-0009):** label "native legacy 16-patch firmware (unmodified)" separately from any "experimental 24-patch receiver". Input to the 16-patch firmware comes from the `4x4` processing grid, never from truncating 24 patches.
- **Tasks:**
  1. `backend/medt_sim/protocol/v1.py`: production-derived encoder; codecs `v1_bd_nibble`, `sk17_dense`.
  2. Promote the Phase 1 spike to `backend/medt_sim/protocol/fixtures/`. The fixtures are stored as JSON with a manifest (reference SHA, generator), so tests run with no reference checkout.
  3. `backend/medt_sim/firmware/vendored/ESP32_CodeForHeatmap.cpp`, an unmodified copy with SHA, plus the mock HAL with virtual µs clock and trace, plus `host_main.cpp` (stdin/stdout protocol), plus `build.py`.
  4. `backend/medt_sim/firmware/bridge.py` (subprocess lifecycle, lock-step time).
  5. `backend/medt_sim/transport/virtual_uart.py` (byte timing, bounded FIFO, seeded faults).
  6. An experimental 24-patch receiver (compat adapter or derived sketch), labelled as such, never as production firmware.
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

> **Status (2026-12-04): Phase 5A (performance and experimentation laboratory) implemented, awaiting review.** See `docs/phase-05a-handoff.md` and `docs/performance-lab.md`. Phase 5B (container resource profiles) not started. The compensation-method tasks below were not part of 5A.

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

### Phase 5B (next major phase)

Container resource profiles (`desktop_constrained`), as planned. Phase 5B remains the next major development phase after Phase 5A acceptance.

### Hardware architecture update (2026-12-04, proposed, recorded only)

- **Proposal.** The hardware team proposes an ESP32-S3 driving 24 individual MOSFET ERM modules through 2× PCA9685 (I2C 0x40/0x41, 8 channels unused). The prototype is one PCA9685 with a 2×2 array. See `hardware-profiles.md` §4.3.
- **Not a finalized electrical design.** No code changes were made. Phases 3, 4A and 4B are not reopened, and the canonical patch ordering, V1 protocol, integrated runtime and ERM model are unchanged.
- **Future hardware-aware simulation** (candidate work after Phase 5B, before or as part of Phase 8; **not scheduled, not implemented**):
  - PCA9685 channel mapping;
  - 12-bit PWM quantization;
  - configurable carrier frequency, kept separate from vibration pattern timing;
  - I2C register updates and latency;
  - controller failure and output-enable behaviour;
  - optional power-demand estimation, only after actual motor current measurements.
- **Unconfirmed:**
  - physical pins;
  - motor specification;
  - MOSFET input compatibility;
  - flyback protection;
  - PWM frequency;
  - power supply.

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

- **Dependencies:** DFR1154 transport (Q-05), ESP32-S3 board config (Q-04), ERM driver topology (Q-06; proposed 2026-12-04 as per-motor MOSFET on 2× PCA9685, not final), CM4 availability.
- **Tasks:**
  - a PySerial transport to a physical ESP32 running V1 firmware;
  - a physical camera source;
  - a `simulator.bench` headless runner for the CM4 that exports `cm4_measured` telemetry;
  - ERM calibration from bench data;
  - an ERM firmware simulation once ERM firmware exists (same native host approach).
- **Acceptance:** the same packet stream drives the virtual and physical LED boards with identical applied grids, and CM4-measured stage timings are imported into the dashboard.

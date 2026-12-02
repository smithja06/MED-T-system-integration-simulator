# Phase 4A Handoff: Independent Classification and ERM Model Components

**Date:** 2026-12-01.
**Base:** `de8818a`. Phase 3.4 independent verification is pending; **Phase 3 is not declared approved**.
**Scope:** isolated, deterministic components only. Nothing is connected to the communications runtime, native host, UART, codec, firmware or UI.

## Commits

| Commit | Content |
|---|---|
| `2130b65` | Normalisation, classifier (4 strategies), experimental and legacy mappings, traceability contracts, example presets; 24 tests |
| `d8884f0` | First-order ERM model with integer-µs virtual time, pulse patterns, optional expiry; 15 tests |
| docs commit | `docs/tactile-components.md` and this handoff |

## Results

- **Tactile tests:** 39 pass (`test_tactile_classify.py` + `test_tactile_erm.py`). Expected values are hand-computed:
  - threshold boundaries and weighted scores;
  - analytic ERM points (τ, 3τ, half-lives);
  - exact pulse transitions 1/2 → 1/4 → 5/8 → 5/16;
  - step-size independence;
  - 10 000 rapid commands;
  - 10¹² µs steps.
- **Provenance tests** run real `FeatureFrame`s from the vision pipeline for both 6×4 and 4×4. They confirm that the first frame (no flow) and a discontinuity leave motion unavailable, never zero.
- **Full backend:** 380 passed, 2 skipped (with both reference roots). The comms runtime, codec, fixtures, sketch, vision and frontend are unchanged.

**Example** (synthetic 4×4, example combined table and 9-state mapping, `ErmParams()` defaults):

| Patch | Edge (raw → norm) | Motion px (raw → norm) | Category | Experimental | Legacy state |
|---|---|---|---|---|---|
| 0 | 0.02 → 0.067 | 1.0 → 0.05 | `e0_m0` | wire 15, **off** | 0 (25 %, 1 Hz; legacy has no off) |
| 1 | 0.12 → 0.40 | 9.0 → 0.45 | `e1_m1` | wire 4, duty 0.6, pulse 200/200 | 5 |
| 2 | 0.25 → 0.833 | 18.0 → 0.90 | `e2_m2` | wire 8, duty 1.0, pulse 60/60 | 10 |
| 3 | missing | 5.0 → 0.25 | none | wire 15, off (mapping's unavailable command) | none: reasons recorded |

The modeled speed of patch 2 (target 9000 rpm, τ_up 50 ms, pulse 60/60 ms):

| t (ms) | Speed (rpm) | Phase |
|---|---|---|
| 25 | 3541 | on |
| 50 | 5689 | on |
| 100 | 4216 | off (target 0) |
| 200 | 6000 | off |
| 400 | 6806 | on |

These are model outputs, not measurements.

## Phase 4B integration requirements

1. Integrate only after Codex passes the Phase 3 lifecycle gate (Phase 3.4).
2. Run classification from published `FeatureFrame`s, keeping the `TactileFrameResult` provenance (session, frame, config revision) end to end. The comms trace's `source_frame` must hold that identity, never a fabricated one.
3. Feed a `StateSource`:
   - legacy16 uses `legacy_wire_states()` from a **4×4** classification;
   - experimental24 uses `experimental_wire_states()` from a **6×4** classification.

   Never truncate. Decide which grid drives which receiver explicitly.
4. Drive `ErmArray` from virtual comms time (receiver application time, `vt_applied_us`), not from browser time.
5. Add API/UI configuration for the normalisation, classifier and mapping configs. Every config gets a revision, and the ids are recorded in results.
6. Keep the example presets labelled as examples until the team approves a mapping.

## Limitations

- **Placeholders.** All mappings, thresholds and motor parameters are placeholders.
- **ERM model.** Illustrative: first-order, no dead zone, no electrical model, not calibrated.
- **Amplitude.** `amplitude_proxy` is not measured vibration.
- **Not delivered.** No UI and no transmission.
- **Technical debt.** TD-04, TD-05 and TD-06 remain open and non-blocking.

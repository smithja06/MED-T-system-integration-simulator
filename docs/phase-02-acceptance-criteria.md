# Phase 2 Acceptance Criteria and Results

Evaluated 2026-11-29 on the desktop host (AMD Ryzen AI 9 HX 370, Windows 11, Python 3.14.2, OpenCV 5.1.0).

Status values:

- **Pass:** verified by an automated test or a recorded run.
- **Partial:** verified, but with stated gaps.
- **Not met:** not achieved.

| # | Criterion (from the Phase 2 brief §21) | Status | Evidence |
|---|---|---|---|
| 1 | The personal repository contains a functional local simulator | Pass | `python -m medt_sim` serves API and UI; fresh-clone setup and all suites passed (`phase-02-handoff.md` §7) |
| 2 | The official MED-T repository remains unchanged | Pass | Read-only clones in a scratch directory only; `git status` clean; branch tips re-verified unchanged; nothing pushed |
| 3 | Source provenance and authorisation status documented | Pass | `PROVENANCE.md`, `NOTICE`, SPDX headers in `vision/reference/*.py`. Authorisation: project-lead statement. Repository visibility **not independently verified**. |
| 4 | A synthetic or prerecorded source executes the real pipeline | Pass | `test_engine.py`, `test_api.py`, Playwright; IMG_4228.MOV runs in §6 of the handoff |
| 5 | Webcam support implemented; validation status documented | Pass | `WebcamSource`, probe endpoint; `test_webcam.py` passed on physical camera 0 (opt-in); manual run at 640×480 delivered 15.0 FPS (camera-limited) |
| 6 | Edge density and DIS execute independently from shared frame data | Pass | `FeaturePipeline.process`: one `preprocess()`, then two extractors fed the same `pre.gray` |
| 7 | Both feature outputs synchronised by frame id | Pass | One `FeatureFrame` per frame id containing both; `test_both_extractors_synchronised_per_frame` |
| 8 | Both 4×4 and 6×4 modes work | Pass | `test_grid_switch_4x4_and_6x4`; Playwright grid test; patch ordering tests |
| 9 | 6×4 is the default | Pass | `test_default_config_is_6x4_and_round_trips` |
| 10 | Feature maps display actual processing results | Pass | Heatmaps are drawn from `FeatureFrame.patches`; Playwright checks canvases are drawn; the Canny threshold change visibly lowers edge density in the UI table (Playwright) |
| 11 | Raw feature values available through a patch inspector | Pass | `PatchInspector`; Vitest selection test; Playwright click-to-patch test (patch 9 in 4×4) |
| 12 | Configuration controls affect real engine behaviour | Pass | Every control maps to a `SimulatorConfig` field consumed by the engine. Overlay and heat-scale toggles are labelled display-only. |
| 13 | Real performance metrics available | Pass | `PerformanceSnapshot` from rolling measurements; `test_performance_snapshot_is_measured`; no synthetic values (unmeasured shows `—`/`null`) |
| 14 | Frame queues remain bounded | Pass | `LatestSlot` capacity 1; `test_latest_slot_overwrites_and_is_bounded`; queue occupancy reported |
| 15 | Slow frontend clients do not block processing | Pass | `test_slow_websocket_client_does_not_block_processing`: real uvicorn and a non-reading client; processing > 20 FPS and a second client still served |
| 16 | The React application builds | Pass | `npm run build` (tsc strict + Vite) |
| 17 | Relevant automated tests pass | Pass | Backend 60/60 with reference checkouts and webcam enabled (51 passed + 9 skipped without them); Vitest 10/10; Playwright 6/6 |
| 18 | Installation and startup instructions reproducible | Pass, with caveat | `scripts/setup_windows.ps1 -Dev` on a fresh clone of the committed tree took 56 s with warm pip and npm caches. Not yet tested on a second machine or with Python older than 3.14. |
| 19 | Combined-pipeline integration point documented | Pass | ADR-0010, `combined-pipeline-integration.md`, `extensions.py`, engine tests exercise the hook |
| 20 | No finalised classification or unsupported hardware performance claims | Pass | No classifier or codec code; CM4 profile is label-only (`test_performance_snapshot_is_measured`) |
| opt. | Motion compensation (optional) | Pass (experimental) | `homography_orb` with status, plausibility checks, separate timing; `test_homography_compensation_*`; reference-equivalence test |

Not met: none. Partial: none beyond the caveat on #18.

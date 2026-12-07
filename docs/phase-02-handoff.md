# Phase 2 Handoff: Functional Computer Vision Engine

> **Correction (Phase 2.1, 2026-11-29):**
> - The statements below that the branch was "local only, not pushed" were true when written. The commits were later pushed to `origin/main` (through `282b133`) at the project lead's request.
> - The repository is **public** (verified). See `PROVENANCE.md`.
> - Codex's review of this phase and its remediation: `phase-02-review-remediation.md`.

**Date:** 2026-11-29.
**Next:** Codex independent review, then project-lead approval.
**Phase 3 not started.**

## 1. Repository state

| | |
|---|---|
| Branch | `main`, local only, not pushed |
| Phase 1 checkpoint | `b478888` |
| Phase 2 commits | `34f20a8` (Phase 1.1 ADRs), `e092987` (backend), `24d43c4` (frontend), `046ece0` (docs), plus the handoff commit containing this file |
| User changes | none existed; nothing was overwritten |
| MED-T reference | read-only scratch clones. `Full-Pipeline-LED-Array` `27a34f6`, `main` `50371a0` and `system-control-led-tests` `d6607b6` were re-verified as the current remote tips |

## 2. Phase 1.1 decisions resolved

See `architecture.md` §0 and ADRs 0007-0010:

- React/TS/Vite frontend, superseding the no-build ADR;
- 6×4 default and 4×4 legacy grids, computed directly;
- V1 protocol baseline, with 16-patch native and 24-patch experimental receivers kept distinct;
- independent extractors plus a `CombinedStrategy` hook;
- Depth Anything excluded;
- aspect ratio preserved, no implicit mirroring;
- uncompensated DIS as the baseline;
- classification deferred;
- real instrumentation now;
- the CM4 profile is a label only.

## 3. What is implemented

| Area | Completed | Notes |
|---|---|---|
| Synthetic source (4 deterministic scenes) | yes | uniform, static_shapes, translating_object, global_translation |
| Video source | yes | media directory only; realtime and every_frame; pause, resume, restart, loop, end-of-video |
| Webcam source | yes | device, resolution, FPS, backend; probe; inaccessible-camera error; release on stop |
| Preprocessing | yes | rotation, explicit mirror, `preserve_aspect` (default) and `reference_stretch` |
| Edge density | yes | production-derived, AST-identical, numerically equal |
| DIS | yes | production-derived; reset rules; dx, dy, px/s; finite-pixel validity |
| Homography compensation | yes, **experimental** | production-derived estimator plus simulator plausibility checks |
| Median / affine compensation | **deferred** | Phase 5 |
| Contracts and schema export | yes | Pydantic → JSON Schema → TS; drift test |
| Engine | yes | capture, processing and publisher threads; size-1 slots; drop accounting |
| Telemetry | yes | measured only |
| API | yes | REST + WebSocket, localhost-only, Host check |
| Live workspace | yes | 7 canvas views, inspector, performance, config |
| Other workspaces | **deferred** | shown disabled with phase labels |
| Combined strategy | interface only | **blocked** on receiving the team's code |

## 4. Implemented pipeline

```text
source → capture thread → LatestSlot(1) → processing thread:
  rotate → [mirror] → resize (aspect-preserving, 320 px wide default) → BGR→gray
  → edge density (Canny 60/150 → edge px / valid px per patch)
  → DIS ULTRAFAST(prev gray, gray) → per-patch mean |flow|, dx, dy, px/s
  → [ORB+RANSAC homography → residual → per-patch mean |residual|]   (optional, experimental)
  → FeatureFrame (6x4 or 4x4, row-major ids, bounds, validity)
  → [CombinedStrategy]                                                (none by default)
publisher thread (10 Hz default) → JSON + JPEG previews + subsampled vectors → /ws/live → React/Canvas
```

## 5. Provenance and compatibility results

These were run with `MEDT_REFERENCE_ROOT` and `MEDT_REFERENCE_MAIN_ROOT` set to the scratch clones. 8 of 8 passed.

| Test | Result |
|---|---|
| Vendored `patch_means` and `edge_density_patch_values` are AST-identical to `main` | pass |
| Simulator edge extractor equals the original `edge_density_patch_values` on IMG_4228 frames at widths 320, 240 and 333 | pass (atol 1e-6) |
| Vendored DIS grid functions equal the original `DIS.py` | pass (array-equal) |
| `reference_stretch` 720×960 path equals `DIS.py` end to end | pass (identical grayscale; patch means rtol 1e-5) |
| Linspace versus floor-division bounds | **intentional difference**, pinned by a test |
| Vendored homography equals the original `DIS_SubtractRotation.py` | pass (same counts; flow atol 1e-4) |

## 6. Measured performance (desktop host; **not CM4**)

**Configuration and method:**

- Host: AMD Ryzen AI 9 HX 370 (24 logical threads), Windows 11, Python 3.14.2, OpenCV 5.1.0 (24 threads).
- 6×4 grid, `preserve_aspect`, width 320, DIS ULTRAFAST, preview 10 Hz, previews enabled, backend running alone.
- Each row is about 6 s; stage figures are p50/p95/p99 in ms.

| Run | Capture FPS | Processing FPS | Total | Edge | DIS | Aggregation | Compensation | Frame age @ publish p50 | Drops | CPU % / RSS MB |
|---|---|---|---|---|---|---|---|---|---|---|
| Synthetic 640×480, realtime | 30.2 | 30.1 | 2.90/3.79/4.11 | 0.99/1.30/1.45 | 0.44/0.60/0.80 | 0.78/1.34/1.92 | — | 17.0 | 0 | 140 / 115 |
| IMG_4228 (1080×1920 → 320×569), realtime | 30.2 | 29.8 | 5.28/6.18/6.98 | 0.72/0.98/1.09 | 1.14/1.49/1.56 | 1.09/1.60/2.25 | — | 15.1 | 0 | 270 / 271 |
| IMG_4228, every_frame (as fast as possible) | 153 | 153 | 5.67/7.93/10.29 | 0.50/0.75/1.67 | 1.23/1.59/2.10 | 1.21/2.44/4.93 | — | 14.8 | 0 | 857 / 264 |
| IMG_4228, every_frame, 4×4 | 150 | 150 | 5.73/8.01/10.91 | 0.57/0.88/1.23 | 1.29/1.79/2.29 | 1.18/2.42/5.53 | — | 14.2 | 0 | 762 / 276 |
| IMG_4228, realtime, homography (experimental) | 30.1 | 30.2 | 14.4/16.9/22.5 | 0.67/0.88/0.94 | 1.11/1.45/1.61 | 0.98/1.40/1.66 | 9.36/11.7/16.1 | 33.8 | 34 of 180 superseded | 267 / 429 |
| IMG_4228, every_frame, `reference_stretch` 720×960 | 82.9 | 83.0 | 10.3/15.2/17.1 | 1.06/1.61/2.70 | 3.24/4.02/4.57 | 4.45/8.39/11.2 | — | 38.2 | 0 | 652 / 452 |
| Webcam 0, requested 640×480 at 30 FPS | **15.0** (camera-delivered) | 15.0 | 2.18/3.22/4.57 | 0.27/0.36/0.54 | 0.39/0.55/0.69 | 0.88/1.64/2.72 | — | 39.1 | 0 | 7 / 308 |

Observations:

- At 320 px, the core pipeline (edge + DIS + aggregation) takes about 3-6 ms per frame on this desktop. Preprocessing of 1080×1920 video (decode excluded, resize included) is about 2 ms.
- **Python per-patch aggregation is now as expensive as DIS itself** (vectorising it is a cheap Phase 5 optimisation).
- Homography compensation adds about 9-17 ms and caused 19 % superseded frames in realtime mode, even though p95 total (17 ms) is below the 33 ms budget. The likely causes are GIL contention between threads and first-call ORB setup. **This was not investigated further.**
- The webcam delivered 15 FPS against the 30 requested (likely exposure-limited). No images were saved.
- `every_frame` CPU % exceeds 100 % because OpenCV parallelises internally.
- **None of these numbers predict CM4 performance.**

## 7. Automated tests (final runs)

| Suite | Result |
|---|---|
| Backend `pytest` (dev tree, with reference and webcam enabled) | **60 passed** |
| Backend `pytest` (fresh clone, no reference, no webcam) | 51 passed, 9 skipped (8 reference, 1 webcam) |
| `npm run typecheck` / `npm run build` | pass |
| Vitest (jsdom) | 10 passed: telemetry display and update, disconnected state, patch selection, grid-switch request, validation-error display, unavailable states, CM4 label, unreachable backend, WebSocket hook reconnect |
| Playwright (Chromium, real backend on :8799, fresh build) | 6 passed: start and render (pixel check on 6 canvases), 4×4/6×4 switch plus click-to-patch, validation error, Canny change visible in data, experimental compensation view, pause/resume/restart/stop |

## 8. Browser and webcam validation

- **Browser:** validated in Playwright Chromium headless (1600×1000) against the real backend. The screenshot taken then has been replaced by current ones in `docs/images/`. Not validated in Firefox, Safari or a manually driven desktop Chrome.
- **Webcam:** validated on one integrated laptop camera (device 0, DirectShow, 640×480, 15 FPS delivered): start, features, pause/resume flow reset, and release on stop. Other cameras, USB webcams, MSMF and the DFR1154 are untested.

## 9. Setup and startup

See `setup.md`.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Dev
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1     # http://127.0.0.1:8765
```

## 10. Deviations from the brief

| Brief | Implemented | Why |
|---|---|---|
| Suggested `backend/{api,contracts,engine,...}/` sub-packages | `backend/medt_sim/` with single modules (`contracts.py`, `engine.py`, `api.py`, `sources.py`, `telemetry.py`) and a `vision/` package | Avoids empty nesting; each module is under 450 lines |
| `configuration/` package | config is `SimulatorConfig` in `contracts.py`; no config files on disk | No behaviour yet requires persisted profiles |
| Optional normalised visualisation | heat-scale toggle (absolute or frame-relative), display only | Normalisation for *classification* is Phase 4 |
| Compensated output "fall back safely to uncompensated flow" | compensated values are `null` with a status; raw flow is always present separately | Avoids presenting raw flow as residual; downstream code chooses the fallback explicitly |

## 11. Known limitations

See `simulation-limitations.md` §5. Most important:

- motion depends on processed resolution;
- per-frame Canny saturation;
- DIS bleeding into textureless regions;
- 19 % drops with homography in realtime mode;
- no CM4 data.

## 12. Deferred

- Median and affine compensation.
- V1 encoder, UART, firmware host and 24-patch receiver (Phase 3).
- Classification, tactile mapping, ERM (Phase 4).
- Performance lab, Docker-constrained profile, aggregation vectorisation (Phase 5).
- Experiment recording and replay (Phase 6).
- HIL (Phase 8).

## 13. Open questions (carried and new)

- Q-02 (carried): the combined pipeline's semantics. **Now blocking only the integration of the team's code.**
- Q-11 (new): when will the team's combined implementation and its source location be shared? Pin by commit when received.
- Q-12 (new): is width 320 an acceptable default processing resolution for the CM4? The upstream scripts used 720×960 or 580×720 with distortion. A CM4 benchmark is needed.
- Q-13 (new): should the media directory ship a small redistributable clip for subteams, or should each subteam fetch IMG_4228.MOV?
- Phase 1 questions Q-01 and Q-03 to Q-10 remain open except Q-08 (authorisation: answered).

## 14. Recommended Phase 3 scope

1. V1 encoder, production-derived from `Heatmap_Create&Send.py`, with golden fixtures promoted from the Phase 1 spike.
2. Native firmware host for the **unmodified** 16-patch `ESP32_CodeForHeatmap.cpp`, fed from the **4×4 grid**, using a **temporary, explicitly labelled test-state mapping** (not a classifier) until Phase 4 defines states.
3. Virtual UART: timing, a bounded buffer and basic drop/corrupt injection.
4. Packet inspector workspace.
5. A labelled experimental 24-patch receiver adapter, only if the team confirms it is wanted (Q-03).

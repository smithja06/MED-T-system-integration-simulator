# Source Provenance

**Authorisation and publication record.**
- On 2026-11-29 the project lead stated that this repository is private and authorised reuse of the relevant MED-T source within it for simulator development.
- The upstream MED-T repository is public and Apache-2.0 licensed.
- **Verified visibility (Phase 2.1, 2026-11-29):** the unauthenticated GitHub API reports `smithja06/MED-T-system-integration-simulator` as `"private": false, "visibility": "public"`. Codex independently observed the same. **The repository is public**, contrary to the earlier statement.
- Commits through `282b133` were pushed to `origin/main` on 2026-11-29 at the project lead's explicit request, after the Phase 2 handoff had described them as local-only.
- Visibility has **not** been changed by any agent.
- **Open item:** confirm whether publishing this derived Apache-2.0 code and the accompanying documentation in a public repository is authorised. No further MED-T material is added until it is.

**Licensing.**

| Code | Licence | Where |
|---|---|---|
| Simulator-specific code | Apache-2.0 (relicensed from MIT on 2026-11-29) | `LICENSE` |
| Production-derived code | Apache-2.0 | `LICENSES/Apache-2.0.txt`, `NOTICE`, file headers |

Every production-derived file starts with an SPDX header, the source path, branch, commit, line range and a list of modifications.

## Reference revisions

| Branch | Commit |
|---|---|
| `Full-Pipeline-LED-Array` | `27a34f643021676ee48dc3649eaa1326e70ffb02` |
| `main` | `50371a03a5a80c3a16b3c90bcea4d83441cb30b3` |
| `system-control-led-tests` | `d6607b640b0c60aa3b38c94ce792b0e7ce497d48` (inspected; nothing reused) |

All three tips were re-verified unchanged on 2026-11-29 before Phase 2.

## Production-derived files

| Simulator file | Upstream source | Upstream lines | Modifications | Compatibility evidence |
|---|---|---|---|---|
| `backend/medt_sim/vision/reference/edge_density_ref.py` | `main:EdgeDensity/all_in_one_depth_edge_pipeline.py` | 38-39, 109-121, 132-138 | None to the function bodies. Only `patch_means` and `edge_density_patch_values` are included; no Depth Anything, classification or packet code. | `test_vendored_edge_functions_are_textually_unchanged` (AST identical); `test_edge_density_matches_reference` (simulator extractor equals the original on IMG_4228 frames at 3 widths, atol 1e-6) |
| `backend/medt_sim/vision/reference/dis_ref.py` | `Full-Pipeline-LED-Array:MedT-ESP32 test/scripts/DepthMetricTesting/DIS.py` | 20-36, 55-62, 69-109 | `GRID_ROWS` and `GRID_COLUMNS` globals became keyword arguments (same defaults); the DIS object is created by the caller | `test_vendored_dis_grid_matches_original` (array-equal); `test_reference_stretch_pipeline_matches_dis_py` (simulator `reference_stretch` path equals DIS.py end to end: identical grayscale, patch means rtol 1e-5) |
| `backend/medt_sim/vision/reference/global_motion_ref.py` | `Full-Pipeline-LED-Array:MedT-ESP32 test/scripts/DepthMetricTesting/DIS_SubtractRotation.py` | 30-33, 50-53, 73-168 | `orb`, `matcher`, `MINIMUM_GOOD_MATCHES` and `RANSAC_REPROJECTION_THRESHOLD` globals became keyword arguments (same defaults); objects are created once by the caller | `test_vendored_homography_matches_original` (same match and inlier counts, global flow atol 1e-4) |

### Phase 3 production-derived files

| Simulator file | Upstream source (`Full-Pipeline-LED-Array` @ `27a34f6`) | Modifications | Compatibility evidence |
|---|---|---|---|
| `backend/medt_sim/comms/native/vendored/ESP32_CodeForHeatmap.cpp` | `MedT-ESP32 test/scripts/Individual_Testing/ESP32_CodeForHeatmap.cpp` (last modified in `28e4387`; blob `dcaea93`) | **None.** The file is byte-identical. It is stored `-text`, its sha256 is pinned in `vendored/PROVENANCE.json`, and `build_native.py` refuses to build on any mismatch. | `test_vendored_sketch_is_unmodified`; 32 FW-01 native tests |
| `backend/medt_sim/comms/v1.py` (`pack_states`, `crc8`, `raw_frame`/`cobs_frame`/`build_packet`) | `MedT-ESP32 test/scripts/Individual_Testing/Heatmap_Create&Send.py` lines 7-56 | The validity set is a parameter. `build_packet` is split into `raw_frame` and `cobs_frame`. Byte output is unchanged. | Golden fixtures (`fixtures/v1_golden.json`, generated from the reference encoder via `ast`, sha256 of the sources recorded); `generate_v1_fixtures.py --check` |

The mock HAL, the host, the virtual UART, the receivers and the runtime are simulator-specific.

## Production-*inspired* simulator code (not copies)

These modules reproduce production behaviour but are written for the simulator. They are tested against the reference functions above.

| File | Relationship |
|---|---|
| `vision/edge_density.py` | Same algorithm as `edge_density_patch_values`, but takes the shared grayscale frame and any grid. Numerically identical (test above). |
| `vision/optical_flow.py` | Same DIS call and magnitude mean as DIS.py. It differs in linspace bounds (documented by `test_documented_difference_linspace_vs_floor_bounds`), finite-pixel filtering, history and reset rules, and the extra dx/dy and px/s outputs. |
| `vision/motion_compensation.py` | Wraps `estimate_global_camera_flow`. Its plausibility checks and "unavailable instead of raw fallback" behaviour are simulator additions. |
| `vision/preprocessing.py` | `reference_stretch` reproduces `DIS.py:390` exactly (tested). `preserve_aspect` is simulator-specific. |

## Pinned reference fixture

| File | Upstream identity | Content hash |
|---|---|---|
| `MedT-ESP32 test/scripts/DepthMetricTesting/IMG_4228.MOV` | Git blob `4a8d368b5c5470ef4578e8450a9de1709e1d2e6b` at `27a34f6` | SHA-256 `10a3b44bac45158ff7ffad8e127e68d32bf1b830669ae4bf9ad906f913e8fee2` |

`test_reference_compat.py` fails (it does not skip) if the clip is present but its hash differs, or if fewer than 6 frames / 3 pairs decode. It is never committed here.

## Running the compatibility tests

```bash
git clone --branch Full-Pipeline-LED-Array https://github.com/McMaster-MED-T/MEDT_SensorySubstitution.git ../medt-ref
git clone --branch main --single-branch https://github.com/McMaster-MED-T/MEDT_SensorySubstitution.git ../medt-ref-main
MEDT_REFERENCE_ROOT=../medt-ref MEDT_REFERENCE_MAIN_ROOT=../medt-ref-main python -m pytest backend/tests/test_reference_compat.py -v
```

The tests load the original functions with `ast`, so the upstream scripts' camera loops, windows and model downloads never execute. The reference checkouts are read-only inputs; the simulator never depends on them at runtime.

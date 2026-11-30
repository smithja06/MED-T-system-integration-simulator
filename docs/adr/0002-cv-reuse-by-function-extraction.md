# ADR-0002: Reuse CV algorithms at function level, not script level

**Status:** Accepted (implemented in Phase 2).

**Context.**
- `DIS.py`, `DIS_SubtractRotation.py`, `brightnessThreshold.py` and the `main` edge pipeline run their capture, display and serial loops at module top level.
- Wrapping a whole script would require subprocess and screen scraping, and would inherit bugs: the stretch resize, the flip-before-`ok` crash, and the display-only normalisation.

**Decision.**
- Extract pure functions: `calculate_dense_flow_grid`, `estimate_global_camera_flow`, `patch_means`, `edge_density_patch_values`, `percentile_thresholds`, `classify_three_level`, and the brightness thresholding.
- Keep their bodies unchanged and turn module globals into parameters with production defaults.
- Surrounding orchestration is simulator code.

**Consequences.**
- Behaviour is preserved where it matters (features), and verified numerically.
- Orchestration differences, such as resize and mirroring, are explicit config.

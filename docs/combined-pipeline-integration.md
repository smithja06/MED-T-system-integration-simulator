# Integrating the Combined Edge-Density + DIS Pipeline

## Status

| | |
|---|---|
| Pending | The team's combined implementation, reportedly shown at the 2026-11-24 meeting, is **not in any visible branch tip or pull request** of the MED-T repository (verified 2026-11-29). It may exist locally or elsewhere. Nothing here assumes how it works. |
| In place | Independent extractors and a `CombinedStrategy` extension point (ADR-0010). |
| Not in place | No combined classifier ships. |

## 1. What the engine already provides (do not duplicate)

Each frame, the engine produces one `FeatureFrame`, defined in `backend/medt_sim/contracts.py`, containing for every patch:

| Field | Meaning |
|---|---|
| `patch_id`, `row`, `col`, `bounds` | 6×4 or 4×4 grid, `patch_id = row*cols + col`, pixel bounds |
| `edge_density` | Canny edge px / valid px, 0..1 (production algorithm, `main`) |
| `motion_raw_px` | mean DIS \|flow\|, px per processed frame pair (production algorithm, DIS.py) |
| `mean_dx_px`, `mean_dy_px` | signed mean flow per patch |
| `motion_raw_px_per_s` | magnitude divided by source-time `dt` |
| `motion_comp_px` | residual after experimental compensation, when enabled and valid |
| validity flags | `null` means not computed, never zero |

At frame level it also carries:

- `flow_interval` (`dt_s`, `frame_gap`) and `flow_reset_reason`;
- `compensation` status;
- sizes, grid, config revision;
- `stage_ms`.

## 2. Input contract for a combined strategy

```python
from medt_sim.extensions import StrategyInputs
inputs.features       # FeatureFrame: a deep copy owned by this call (mutations do not reach the engine)
inputs.gray           # read-only np.ndarray uint8 HxW: the exact grayscale both extractors used
inputs.flow           # read-only np.ndarray float32 HxWx2 raw DIS flow, or None (no history)
inputs.residual_flow  # read-only np.ndarray float32 HxWx2 compensated flow, or None
```

The arrays are read-only views (`flags.writeable == False`); writing raises `ValueError`. Copy them if you need scratch space.

**Lifetime (Phase 2.1):**
- One instance per engine session.
- It is re-created only when `combined_strategy` changes, so state survives unrelated config changes such as thresholds or grid.
- If the strategy defines `reset(reason: str)`, it is called whenever optical-flow continuity breaks: pause/resume of a webcam, video loop, preprocessing or flow change, or a frame gap.

## 3. Output contract

```python
CombinedOutput(
    strategy="team_combined",            # registry name
    version="<git sha or tag of the team's code>",
    label="MED-T team combined pipeline (source: <repo/branch/sha>); approval: <status>",
    per_patch={"some_metric": [float | None, ...]},   # length == len(features.patches), patch_id order
    notes=["anything the UI should show"],
)
```

- Lists are in `patch_id` order. **Each list must have exactly one entry per active patch** (24 on 6×4, 16 on 4×4).
- Values must be finite floats or `None` for unavailable values.
- Invalid output (wrong length, NaN or inf, wrong type), or an exception, is dropped and reported in `FeatureFrame.combined_error`. The independent features are unaffected.
- Strategy time is reported as `stage_ms.combined_strategy` and is **included** in `stage_ms.total`.
- The frontend does **not** render `CombinedOutput` yet. It is available on `/ws/live` and in tests. A renderer will be added when the team's output schema is known.
- Do **not** encode wire-protocol states here. Classification into V1 nibbles or any new protocol version is a Phase 4 contract (`system-contracts.md` §5-6, ADR-0009).

## 4. Where to put it

1. Add the team's code under `backend/medt_sim/vision/reference/` if it is a copy of production code, with a provenance header and `PROVENANCE.md` and `NOTICE` updates. Otherwise put it under `backend/medt_sim/strategies/`.
2. Write a thin adapter class with `name`, `version`, `label` and `process(inputs) -> CombinedOutput`.
3. Register it at import time, in `backend/medt_sim/strategies/__init__.py` (create it) imported from `api.py`:

   ```python
   from medt_sim import extensions
   extensions.register("team_combined", TeamCombined)
   ```

4. It then appears in `GET /api/sources → combined_strategies`. Select it with `PATCH /api/config {"combined_strategy": "team_combined"}`. Its runtime is reported as the `combined_strategy` stage.

## 5. Preserving the independent extractors

- Do not modify `EdgeDensityExtractor`, `DisFlowExtractor` or `FeaturePipeline` to accommodate the team's code. If the team pipeline needs different preprocessing, compute it inside the strategy from `inputs.gray`, or raise it as a design change.
- If the team's code recomputes edges or flow itself, keep that inside the strategy. **Then compare its intermediate values with `features.patches` (§6) rather than replacing them.**

## 6. Compatibility and comparison procedure

1. **Pin the source:** record repo, branch and commit of the received code in `PROVENANCE.md`.
2. **Reference-equivalence test:** extend `backend/tests/test_reference_compat.py` with a test that loads the team's original functions via `ast` (as the existing tests do) and checks that the adapter returns identical results on frames from `IMG_4228.MOV` at the team's own resolution and grid. State tolerances explicitly.
3. **Cross-check against the simulator's independent features:** on the same frames, compare the team's per-patch edge and motion intermediates with `edge_density` and `motion_raw_px`. Report the differences (resize, mirror, grid bounds, thresholds) in a table, as `test_documented_difference_linspace_vs_floor_bounds` does. Differences are acceptable only if documented.
4. **Determinism:** run `playback: every_frame` twice and assert identical `CombinedOutput` sequences.
5. **Timing:** compare the `combined_strategy` stage time against the 33 ms frame budget on the desktop. Repeat on a CM4 when available. Do not extrapolate.

## 7. Configuration requirements

If the strategy has parameters, add a Pydantic model (for example `TeamCombinedConfig`) to `contracts.py` under a new optional `SimulatorConfig` field. Then regenerate the schema and types (`docs/setup.md` §8). Until then, the strategy must use fixed, documented defaults.

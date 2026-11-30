# ADR-0010: Independent extractors plus a CombinedStrategy extension point

**Status:** Accepted (Phase 1.1).

**Context.**
- A combined edge-density + DIS implementation was reportedly demonstrated on 2026-11-24, but it is not in any visible branch or pull request. It may exist locally or in another repository.

**Decision.**
- Edge density and DIS are independent extractors fed by the same preprocessed grayscale frame. Their raw outputs are kept separately in one `FeatureFrame` per frame id.
- Edge density is not coupled to intensity, nor DIS to pattern.
- `medt_sim/extensions.py` defines `CombinedStrategy`. It is given the finished `FeatureFrame` plus read-only gray, flow and residual arrays, and returns a `CombinedOutput` that is attached to the frame and timed as the `combined_strategy` stage.
- Strategies are registered by name and selected through `SimulatorConfig.combined_strategy`. Only `none` ships. A strategy's `label` must state its approval status. `EXPERIMENTAL_LABEL` is provided for simulator-authored strategies.
- No classifier ships in Phase 2.

**Consequences.**
- The team's implementation, a future one by the project lead, or experimental strategies can be added without changing the engine (see `combined-pipeline-integration.md`).

**Phase 2.1 amendment (EXT-01):**
- Strategy inputs are a deep-copied `FeatureFrame` plus read-only array views.
- Output is validated: per-patch length equals the active grid, and values are finite or `None`. Failures are reported in `FeatureFrame.combined_error`; the features stay valid.
- The strategy instance persists across unrelated config changes and receives an optional `reset(reason)` on continuity breaks.
- Its time is included in `stage_ms.total`.
- The frontend does not render `CombinedOutput` yet. A renderer will follow when the team's output schema is known.

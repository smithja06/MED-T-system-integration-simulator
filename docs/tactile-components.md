# Tactile Components (Phase 4A)

**Package:** `backend/medt_sim/tactile/`. Everything here is simulator-specific and experimental.

These components are **not** connected to the communications runtime or the UI (that is Phase 4B, after the Phase 3 lifecycle gate). None of the presets is a MED-T team-approved mapping.

Flow: `FeatureFrame` / synthetic arrays → **normalise** → **classify** → **experimental command** and/or **legacy state** → **ERM model**.

## 1. Inputs and normalisation (`classify.py`, `contracts.NormalizationConfig`)

| Feature | Source field | Unit | Default range (example) |
|---|---|---|---|
| Edge density | `PatchFeature.edge_density` | fraction (Canny edge pixels / valid pixels) | 0 to 0.3 |
| Motion (one selected source) | `motion_raw_px` | px per processed-frame pair (mean DIS \|flow\|) | 0 to 20 |
| | `motion_raw_px_per_s` | px/s (`motion_raw_px` / flow `dt_s`) | configure |
| | `motion_comp_px` | px per frame pair, residual after global-motion compensation | configure |

- **The scale.** Normalised value = `(raw − lo) / (hi − lo)`, clipped to [0, 1] unless `clip: false`.
- **What motion means.** DIS magnitude is apparent image motion, not depth or distance. Edge density is a texture proxy.

**Unavailable, never zero.** Each of these gives `None` plus a reason; none ever becomes a 0 measurement:

| Input condition | Reason |
|---|---|
| Missing or invalid feature | `edge_unavailable` |
| First frame, or after a discontinuity (`flow_interval` is None) | `no_flow_history: <flow_reset_reason>` |
| Compensation not ok | `compensated_motion_unavailable: compensation <status>` |
| NaN / ±inf | `*_non_finite` |
| Negative value, or edge density > 1 | `*_out_of_domain` |

## 2. Classifier interface (`Classifier`, `ClassifierConfig`)

`Classifier(cfg).classify(edge_norm, motion_norm) -> (category | None, reason | None)` is pure and deterministic.

| Strategy | Inputs needed | Rule |
|---|---|---|
| `edge_only` | edge | `level_categories[level(e, edge_thresholds)]` |
| `motion_only` | motion | `level_categories[level(m, motion_thresholds)]` |
| `combined_weighted` | both | score = (w_e·e + w_m·m)/(w_e + w_m); `level_categories[level(score, score_thresholds)]` |
| `combined_table` | both | `table[level(e)][level(m)]`, an explicit lookup table |

- **Thresholds.** They are in normalised units. `level(x, t)` is the number of thresholds ≤ x, so a value exactly on a threshold goes to the higher level.
- **Validation.** Configs are checked: ascending finite thresholds, correct category and table sizes, and a positive total weight.
- **Identity.** Every result records `classifier_strategy`, `classifier_revision` and `classifier_id` (a hash of the canonical config).

**Frame level.** `classify_feature_frame(frame, norm, clf, mapping?, legacy?)` and `classify_inputs(...)` process 6×4 or 4×4 grids directly.
- Every input carries the grid it was **measured on**, so the first 16 patches of a 6×4 grid are refused as a 4×4 grid.
- `legacy_wire_states()` only accepts a 4×4 classification.

## 3. Mappings (`ExperimentalMapping`, `LegacyMapping`)

**Experimental mapping.** Each category maps to one `MappingEntry`:
- `wire_state`: a 4-bit V1 nibble, 0..15, validated.
- An explicit `off`.
- `intensity_level`: an index into `intensity_duty`, the normalised drive 0..1.
- `pattern`: a `PatternSpec`, either continuous or pulse (`on_ms`/`off_ms`).

Other settings:
- `off_is_intensity_level` chooses whether off is one of the levels (level 0, duty 0) or a separate command.
- `unavailable` optionally defines what an unavailable patch sends (for example, explicit off). Otherwise it has no command.

**Legacy mapping.** Each category maps to one of the **nine unchanged firmware states** (`(brightness<<2)|depth`). It is a completely separate type:
- There is no off. `legacy_semantics(0)` = 25 % intensity, blinking at 1 Hz.
- A value outside the nine states, such as 3 or 15, is rejected.

**Example presets** (`presets.py`, all labelled "EXPERIMENTAL EXAMPLE - not a team-approved mapping"):
- **Example 9-state mapping:**
  - Categories `e{edge}_m{motion}` (3×3 table) map to wire states 0..8.
  - Five intensity levels (0.2 to 1.0), with off separate as wire 15.
  - `e0_m0` and unavailable patches send off.
  - Edge level selects the pattern (steady / pulse 200/200 ms / pulse 60/60 ms); motion level selects the intensity.
- **Example 5-level mapping** with off as level 0.
- **Example legacy table:** `e{e}_m{m}` → `(e<<2)|m`.

## 4. ERM response model (`erm.py`)

- **Equation.** Per channel, over any interval of constant target speed (exact solution of a first-order lag):
  `omega(t0+dt) = omega_target + (omega(t0) − omega_target) · exp(−dt / tau)`.
- **Time constant.** `tau = tau_up_s` when `omega < target`, `tau_down_s` when `omega > target`. The sign cannot change within an interval.
- **Target.** `duty · omega_max_rpm` while the pattern gate is on and the command is active; otherwise 0.
- **Time.** Virtual and in integer µs. `advance_to(t)` splits at pulse edges and command expiry, so results are exact and independent of how often they are sampled (no rendering-rate dependence). Time must not decrease.
- **Bounds.** Steps move monotonically toward the target, so speed is never negative and never overshoots.

| Parameter | Unit | Default | Meaning |
|---|---|---|---|
| `omega_max_rpm` | rpm | 9000 | Illustrative nominal speed at duty 1 (the 5 V, 9000 rpm ERM class). Not measured. |
| `tau_up_s` / `tau_down_s` | s | 0.05 / 0.10 | Illustrative placeholders. Not calibrated. |
| `command_timeout_us` | µs | none | Experimental expiry (standalone model only; not legacy firmware behaviour) |

**Distinct outputs** per channel:
- `duty_command`: the commanded PWM fraction.
- `target_rpm`: the modeled steady state.
- `omega_rpm`: the current modeled speed.
- `amplitude_proxy` = (ω/ω_max)²: unitless, illustrative, based on centripetal force on a fixed eccentric mass. It is **not** measured vibration, acceleration, current or tactile intensity.

**Arrays.** `ErmArray(n)` keeps independent per-patch state. `apply_result(t, TactileFrameResult)` drives each channel from its patch's command; a patch without a command gets zero drive.

## 5. Traceability contracts (`contracts.py`)

**`SourceIdentity`** has one of two forms:
- `feature_frame`: `session_id`, `frame_id`, `config_revision` (required), plus `continuity_generation` and `source_frame_index`.
- `synthetic`: only a `synthetic_label`. A camera-frame identity is rejected.

**`PatchResult`** has:
- identity: `patch_id`, `row`, `col`;
- the original `edge_density` and `motion`, with `motion_source` and `motion_unit`;
- `edge_norm`, `motion_norm`;
- `category`, `valid`, `unavailable_reasons`;
- `experimental` (a `TactileCommand`) and/or `legacy_state`.

**`TactileFrameResult`** has the source, the grid, the classifier strategy/revision/id, the normalisation config and id, the mapping names/labels/ids, and the patches. `experimental_wire_states()` and `legacy_wire_states()` produce the arrays a later integration would transmit.

## 6. Limitations

- **Placeholders.** The thresholds, categories, wire states, intensities, patterns and motor parameters are examples. The final nine-state and five-level semantics are unresolved.
- **ERM model.** A single first-order lag with no start-up dead zone, no electrical model and no measured response.
- **Not connected yet.** No camera-to-motor transmission, UI or communications wiring yet (Phase 4B).

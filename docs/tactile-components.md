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
- Since Phase 4A.1, several categories may share a wire state only if their commands are equivalent (see §7).

**Legacy mapping.** Each category maps to one of the **nine unchanged firmware states** (`(brightness<<2)|depth`). It is a completely separate type:
- There is no off. `legacy_semantics(0)` = 25 % intensity, blinking at 1 Hz.
- An unclassified patch never gets a legacy state. The Phase 4A `unavailable_state` option was removed in 4A.1.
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

## 7. Contract rules (Phase 4A.1)

### Configuration integrity and identity

- **Immutable.** Every configuration is frozen, forbids unknown fields and rejects NaN/±inf.
  - Maps (`patterns`, `entries`) are `FrozenMap`: an immutable, key-sorted copy made at validation. Neither the model nor the dict passed to its constructor can change it afterwards.
  - `model_copy(update=…)` re-validates.
- **Semantic identity.** `config_id()` is sha256 (16 hex characters) of canonical JSON: keys sorted, no NaN/inf, threshold and table sequences kept in their order.
  - It **excludes `revision`**, which is a separate, human-managed counter recorded next to the id in results (`classifier_revision`).
  - Dictionary insertion order never changes the id. Any semantic change (a threshold, a duty, a pattern timing, a state) does.
  - IDs differ from the Phase 4A ones, which hashed insertion-ordered JSON and included `revision`.

### Wire-state meaning (C-01)

Within one `ExperimentalMapping`, every wire state has exactly one command meaning.

**What makes two commands equivalent:**
- off, or
- (intensity level, duty, pattern kind, `on_ms`, `off_ms`).

Category names, pattern names and labels don't count. Equivalent aliases are allowed (the example preset's `e0_m0` and `unavailable` both send off on wire 15); contradictory ones are rejected.

**Recovery.** `mapping.command_for_wire_state(s)` returns a `WireCommand` with the mapping id, off, level, duty, `pattern_spec` and all alias categories. It rejects unmapped states and anything that is not an integer 0..15. Exported commands are built from this lookup, so export and recovery always agree.

The V1 wire format is unchanged. Phase 4B must carry the mapping id in host-side session/trace identity.

### Layout (C-02)

`check_layout(rows, cols, patches)` is the single canonical check:
- the grid is 4×4 (16 patches) or 6×4 (24 patches);
- the patch count is exact;
- `patch_id = row·cols + col`, in canonical order.

It never infers a grid from the patch count. It is applied at:
- FeatureFrame adaptation, which also rejects `grid_mode` vs rows/cols contradictions;
- `PatchInput` construction;
- classification;
- `TactileFrameResult` construction and deserialization (results carry `grid_mode`);
- both exports;
- motor application. `ErmArray.apply_result` assigns commands **by canonical patch id** after re-validating.

### Legacy safety

- **Allowed states.** Only `0, 1, 2, 4, 5, 6, 8, 9, 10`. This is enforced at mapping construction, at result validation and deserialization (`PatchResult.legacy_state`), and again at export.
- **Export.** `legacy_wire_states()` returns exactly 16 states, only from a canonical 4×4 result in which every patch is classified.

### Availability (P2)

A `PatchInput` value is present exactly when no unavailability reason is given.

**FeatureFrames.** A frame is rejected when its flags and values disagree:
- `edge_valid` vs `edge_density`, `motion_valid` vs `motion_raw_px`, or `motion_comp_valid` vs `motion_comp_px`;
- motion is present without a flow interval;
- a flow interval and a reset reason are present together.

**Distinct cases.** A measured zero, a missing value (`*_unavailable`), an invalid value (`*_non_finite`, `*_out_of_domain`), and arithmetic overflow (`*_normalisation_overflow`, `combined score overflow`) stay distinct.

**Stored values.** Raw values are stored only when they are finite.

### Motor command semantics (provisional simulator behaviour, not a team requirement)

| Transition | Phase | Expiry |
|---|---|---|
| Refresh: active, same pattern (any duty) | **kept** | extended to t + timeout |
| New activation: after explicit off | new cycle at t | armed |
| New activation: after expiry (a command exactly at the expiry instant counts as expired) | new cycle at t | armed |
| Pattern change | new cycle at t | armed |
| Active with duty 0 | an active command with target 0 rpm (keeps or starts a cycle) | armed |
| Explicit off | inactive, drive 0 | n/a |

- **Timestamps** are integers (µs). Floats, bools and strings are rejected, never rounded.
- **Patterns** must be an explicit `PatternSpec`. `None` or an empty pattern name never means continuous drive.

### Advancement cost

- **The solver is exact.** Its cost is proportional to the number of pattern edges (about 1.2 µs per segment on the development PC).
- **Measured:** advancing 24 channels by 60 s costs 1.7 s with 1/1 ms pulses (about 1.44 M segments), 0.17 s with 10/10 ms and 0.02 s with 60/60 ms. Continuous drive is effectively free.
- **Bound.** `advance_to(t, max_segments=…)` refuses an advance that would exceed the bound, before doing any work.
- **Deferred.** Constant-time periodic advancement is deferred (TD-07).

## 8. Authority, atomicity and identity (Phase 4A.2)

### Authoritative command meaning

The `ExperimentalMapping` is the only authority for what a wire state means.

- **Snapshots.** A `TactileFrameResult` embeds immutable snapshots of everything that produced it: `classifier`, `normalization`, `mapping` (experimental) and `legacy_mapping`. The `*_id`, `*_name`, `*_label`, strategy and revision fields must equal what those snapshots give.
- **Recomputation.** On every construction, deserialization or (validated) copy, `verify_result` recomputes each patch from its raw values:
  - the normalised values;
  - the category, from the classifier;
  - the experimental command (`experimental_command`, built from `mapping.command_for_wire_state`);
  - the legacy state.

  The stored fields must be **exactly** those values.
- **What is rejected.** A result whose command contradicts its wire state under its mapping is rejected, and so is a stale, removed or substituted identity, or a category the classifier would not produce.
- **No mapping, no commands.** A result without a mapping snapshot can carry no experimental command, so it is neither exportable (`experimental_wire_states`) nor actionable (`apply_result`). Without `legacy_mapping`, there is no legacy export.
- **Re-validation at boundaries.** `experimental_wire_states`, `legacy_wire_states` and `ErmArray.apply_result` re-validate the whole result first (`revalidated()`), so objects built with pydantic's unvalidated `model_construct` cannot bypass the check either.
- **Equivalent application paths.** `ErmArray.apply_result` takes each command from the mapping's canonical meaning of the patch's wire state. It is therefore equivalent to the receiver-side `ErmArray.apply_wire_states(states, mapping)`, and tests assert identical channel state. Equivalent aliases remain valid.

### Atomic motor-array operations

`advance_to`, `apply`, `apply_wire_states` and `apply_result` are all-or-nothing:

1. **Validate everything first:**
   - time is an `int` in `0..2^63-1`, and no channel is already past the target;
   - the work bound fits `max_segments`, which must be an `int` ≥ 1 (no bool, float, NaN or inf);
   - there is exactly one command per channel;
   - every command is re-validated (an active command must have a `PatternSpec`);
   - every wire state decodes under the mapping.
2. **Execute** under a snapshot of every channel's state (time, speed, duty, off, pattern, pattern phase, expiry). If anything still raises, every channel is restored.

A rejected operation leaves no channel with any change. The ERM equation, event splitting, refresh/re-arm/expiry and zero-drive semantics are unchanged; a 50-digit decimal oracle agrees to better than 1e-8 rpm at 102 timestamps.

### Work bound

`work_bound(t)` is a conservative upper bound on analytic segments, summed over channels for non-negative deltas only. A channel that is ahead of the target is a rejection, never a negative contribution.
- **Per channel:** an off channel counts 1; a continuous one counts 2; a pulse counts `2·⌊Δt/period⌋ + 4`, which covers partial periods and an expiry boundary.
- **Cap:** a cap equal to the bound is accepted; one below it is rejected before any work. The tests check that the segments actually computed never exceed the bound.

### Identity

- **Signed zero:** `config_id()` canonicalises −0.0 to 0.0, so ranges, thresholds and duties that differ only by the sign of zero have the same id.
- **Copies:** a validated copy (`model_copy`) that changes a configuration without matching identities and derived values is rejected.
- **PatchInput:** copies re-validate (no value together with an unavailable reason), and `classify_inputs` re-validates every input it receives.

### Implications for Phase 4B

- **Session identity** must carry the experimental mapping (or its snapshot and id). The receiver side must decode with `apply_wire_states(states, mapping)` under that mapping, and the transmit side may apply `apply_result`. Both produce identical motor state.
- **Results are self-describing.** Persisting or transmitting a `TactileFrameResult` keeps its configuration snapshots; never strip them and re-attach other ones.
- **Advancement** should pass `max_segments` sized for the update rate.

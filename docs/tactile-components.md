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
  - **Memoised per instance (Phase 5C).** Because instances are frozen and deeply immutable, `config_id()` and `ExperimentalMapping.command_for_wire_state()` are computed once per instance. The memo is a side table keyed by `id()` and guarded by a weak reference, so model equality is unchanged and entries are released with their instance. It never crosses instances: every embedded snapshot and revalidated copy computes its own identity, so stale or substituted identities are still rejected by `verify_result`. Errors are never memoised. Values are byte-identical to the uncached computation.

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

## 9. Actionability, transactions and the public operation contract (Phase 4A.3)

### Diagnostic vs actionable results

Every classification produces a **diagnostic** `TactileFrameResult`, which is always representable. It may contain patches without an experimental command:
- an unclassified patch when the mapping has no `unavailable` entry;
- a classified category absent from the mapping when there is no `unmapped` entry.

A result is **actionable** (exportable and able to drive motors) only if `experimental_wire_states()` succeeds: it has its mapping snapshot, and **every** patch has a canonical command. Otherwise the whole batch is refused, and the error names every patch without a command. A missing command is **never** turned into an implicit off.

There are two explicit, validated fallbacks; both take part in the one-meaning-per-wire-state check:
- `ExperimentalMapping.unavailable`: for unclassified patches;
- `ExperimentalMapping.unmapped` (new): for classified categories that have no entry.

### One application path

`ErmArray.apply_result(t, result)` has no command interpretation of its own. It runs these steps in order:
1. re-validate the result (identities, snapshots, recomputed patches and provenance);
2. check its grid against the array;
3. `experimental_wire_states()`, the authoritative actionability check;
4. `apply_wire_states(t, states, result.mapping)`.

Direct and receiver-side application therefore share eligibility, errors and execution by construction. Tests show identical full channel state across refresh, expiry and re-arm.

### Transactions and diagnostics

Every public `ErmArray` operation validates everything first, then executes under one snapshot of every channel's state:
- `t_us`, `omega_rpm`, `duty`, `off`, `pattern`, `pattern_t0_us`, `command_t_us`;
- `segments`.

On any failure, every channel is restored; the channel objects themselves are kept.

**`segments` counts COMMITTED analytic segments only.** It is part of the transactional state, so a rejected or failed operation leaves it unchanged. There is no separate attempted-work counter.

### `trace(times, max_segments=None)`

- **Accepted input.** A finite `list`/`tuple`/`range` (other iterables are refused) of at most `MAX_TRACE_POINTS` (100 000) integer times in `0..2^63−1`. Times must be non-decreasing; a repeated time is a zero-length step that repeats the snapshot. The first time must not be earlier than any channel.
- **Work budget.** `max_segments` bounds the **whole trace**: the sum, over every step and every channel, of the conservative per-step bounds (pulse edges, partial periods, expiry). It cannot be bypassed by splitting work across steps.
- **Execution.** Everything is validated before any change, then the trace runs as one transaction; a failure at any step restores every channel and returns nothing.
- **On success.** The array is left at the final time (unchanged behaviour). The returned snapshots are independent dicts that keep their historical values.

### Work-budget policy

Every `max_segments` argument must be an `int` ≥ 1, and it is a budget for the **whole public operation**:
- `advance_to`, `apply`, `apply_wire_states` and `apply_result`: one advancement of all channels;
- `trace`: all of its steps.

`work_bound(t)` and `segments_bound` give the conservative bound; the cap is accepted at exactly the bound and refused one below it. Single-channel `ErmChannel.command` has no budget argument: it advances one channel only.

### Unavailable-feature provenance

- **Stored fields.** Results store the input's source reasons (`edge_unavailable`, `motion_unavailable`) as **validated source metadata**. These hold the text the source gave (for example `no_flow_history: …`, `compensated_motion_unavailable: compensation disabled`, `… (synthetic input)`); they are not independently authenticated.
- **Canonical list.** `unavailable_reasons` must equal the canonical list recomputed from those source reasons, the raw values and the configuration snapshots. That covers the normalisation reasons (`*_non_finite`, `*_out_of_domain`, `*_normalisation_overflow`) and the classifier, mapping and legacy reasons.
- **Rejected tampering.** Erasing, reordering or inventing a reason is rejected, and so is a source reason on a present value.
- **Non-finite values.** A non-finite raw value is identifiable without a source reason, because inputs are availability-coherent.

### Nested configuration validation

Every contract model sets `revalidate_instances="always"`, so nested model **instances** (including `model_construct` objects) are fully validated in constructors, validated copies and deserialization. That covers mapping entries, patterns, fallbacks, legacy entries, classifier tables and thresholds, and normalisation ranges. Identity rules are unchanged: sorted, key-order independent, signed zero canonicalised, `revision` excluded, immutable.

### Expiry beyond the supported timeline

Expiry is the exact Python-integer sum `command_t_us + command_timeout_us`, with no wrap-around and no clamping. Virtual time is limited to 0..2^63−1 (`MAX_TIME_US`). If that sum exceeds `MAX_TIME_US`, the command simply **never expires within the supported timeline**: it stays active up to and including `MAX_TIME_US`, and advancing past `MAX_TIME_US` is itself rejected. The work bound and `trace` preflight use the same arithmetic. This policy is intentional and is pinned by `test_tactile_phase4a5.py::test_expiry_beyond_the_supported_timeline_is_never_reached`.

### Public operation contract matrix

| Operation | Kind | Input contract | Actionability | Time | Budget | Preflight → transaction | Errors |
|---|---|---|---|---|---|---|---|
| `classify_inputs` / `classify_feature_frame` | pure | Canonical grid; coherent availability; inputs re-validated | Produces a diagnostic result | – | – | Validation, then construction | `ValueError` / `ValidationError` |
| `TactileFrameResult` construction, `model_copy`, `model_validate(_json)` | pure | Snapshots and ids, layout, recomputed patches and provenance | Diagnostic | – | – | Full validation | `ValidationError` |
| Config construction / `model_copy` / deserialization | pure | Frozen, finite, nested instances re-validated | – | – | – | Full validation | `ValidationError` |
| `experimental_wire_states()` | pure | Re-validated result with mapping | **The actionability check** | – | – | – | `ValueError` naming patches |
| `legacy_wire_states()` | pure | Canonical 4×4, legacy snapshot, all patches classified | Legacy only | – | – | – | `ValueError` |
| `ErmChannel(params, t)` / `ErmArray(n, params, t)` | constructor | `ErmParams` or a mapping of its fields, **re-validated** (§10) | – | – | – | Parameters admitted before any motor state exists | `TypeError` / `ValidationError` |
| `ErmChannel.advance_to` | mutating (1 channel) | int time ≥ channel time | – | yes | optional `max_segments` | Validate, then **channel transaction** (Phase 4A.4) | `TypeError` / `ValueError` |
| `ErmChannel.command` / `apply` | mutating (1 channel) | Shared admission `_admit_drive`: bool `off`, real duty in 0..1, re-validated `PatternSpec`; or a re-validated command model | – | to t | – | Validate, then **channel transaction** | `TypeError` / `ValueError` / `ValidationError` |
| `ErmArray.advance_to` | mutating | int time ≥ every channel | – | yes | per operation | Preflight, then snapshot/restore | as above |
| `ErmArray.apply` | mutating | One validated command per channel | Commands given directly | to t | per operation | Preflight, then snapshot/restore | as above |
| `ErmArray.apply_wire_states` | mutating | One state per channel, decoded under the mapping | Mapping decodes every state | to t | per operation | Decode all, then `apply` | as above |
| `ErmArray.apply_result` | mutating | Re-validated actionable result | Via `experimental_wire_states` | to t | per operation | Export, then `apply_wire_states` | as above |
| `ErmArray.trace` | mutating (compound) | Finite sequence, whole-sequence checks | – | to the last time | **whole trace** | Whole preflight, then one transaction | as above |
| `snapshot` / `sample` / `work_bound` | observational | – | – | – | – | No mutation | `work_bound` raises for a time behind a channel |
| `segments_bound(pattern, dt)` | pure | Re-validated `PatternSpec`, int dt ≥ 0 | – | – | – | – | `TypeError` / `ValueError` / `ValidationError` |

### Phase 4B requirements

- Drive motors only from **actionable** batches, through `apply_result` or `apply_wire_states`. Treat a refused batch as "no new command" for that tick (motors keep their committed state), never as off.
- Carry the experimental mapping (snapshot or id) in session/trace identity. Size `max_segments` and trace lengths for the update rate.

## 10. Motor configuration and entry-point integrity (Phase 4A.4)

### Motor parameter admission

Every motor constructor (`ErmChannel`, `ErmArray`) admits its parameters through one function, `_admit_params`, before any motor state exists:
- **Accepted input:** an `ErmParams` instance or a mapping of its fields. Anything else is a `TypeError`.
- **Never trusted as-is:** an instance's raw stored values (`vars()`, no serializer coercion) are re-validated as an exact `ErmParams`. An object from `model_construct` (for example `omega_max_rpm=inf`) is therefore rejected.

Supported domains:

| Field | Domain | Rejected |
|---|---|---|
| `omega_max_rpm` | Finite real > 0 (no upper bound: every derived quantity is bounded by it, so results stay finite) | NaN, ±inf, ≤ 0, `bool`, `str`, `Decimal`, ints too large for a float |
| `tau_up_s`, `tau_down_s` | Finite real in (0, 60] | NaN, ±inf, ≤ 0, > 60, `bool`, `str` |
| `command_timeout_us` | `None` or int in 1..2^63−1 | 0, negative, > int64, `bool`, `float`, `str` |

Every field has a default, so a mapping may omit fields. Unknown fields are rejected.

### Ownership and immutability

- **Owned copy.** Each channel holds its own validated, frozen copy, exposed read-only as `p` / `params`. Assigning to it is an `AttributeError`; mutating it is a frozen-model error.
- **Isolation.** The caller's object, or a configuration object shared between motors, cannot change an existing motor. This holds even for deliberate private mutation of the caller's object.
- **Copies.** `ErmParams.model_copy` re-validates.

### Shared command admission

`_admit_drive(duty, pattern, off)` is the single command admission rule for every motor entry point:
- `ErmChannel.command` and `apply`;
- `ErmArray.apply`, `apply_wire_states` and `apply_result`, all via `_plan_command`.

It requires a `bool` off flag, a real duty (not `bool`, `str` or `Decimal`) that is finite and in 0..1, and a pattern re-validated as an exact `PatternSpec`.

Command models are also re-validated as their exact class (`TactileCommand` / `WireCommand`), and nested instances are re-validated too. Their `duty` field now refuses `bool`, `str` and `Decimal`, the same rule as `ErmChannel.command`.

`PatternSpec.on_ms` / `off_ms` must be integers; `True`, `"60"` and `60.0` are refused, not coerced. A constructed zero- or negative-period pulse is therefore refused everywhere, including the public `segments_bound`.

The established command semantics are unchanged: explicit off, zero-duty active, refresh preserving phase, pattern change, expiry and re-arm.

### Finite-output guarantee

- **Valid domains give finite results.** With admitted parameters and commands, every successful operation leaves finite `omega_rpm`, `target_rpm`, `duty_command` and `amplitude_proxy`, with 0 ≤ ω ≤ ω_max and amplitude in [0, 1]. This holds even at the domain edges (ω_max = 1e308 or 5e−324, τ = 5e−324 or 60, timeout 1 or 2^63−1).
- **Defence in depth.** A non-finite intermediate in `_step` raises `FloatingPointError` (which rolls back) rather than being clamped. The existing clamp to [min(ω₀, target), max(ω₀, target)] remains the no-overshoot guarantee for finite values.

### Standalone transactions

- **Channel operations are transactions.** `ErmChannel.advance_to` and `ErmChannel.command`/`apply` validate first, then execute as one transaction. Any failure restores the complete channel state: time, speed, duty, off, pattern, phase, expiry time and committed segments.
- **No double snapshots.** `ErmArray` operations call the channels' **private** execution paths (`_advance`, `_command`) inside the single array transaction, after the array's own complete preflight. So there is no per-channel snapshot inside an array transaction, and no public unchecked bypass (a test replaces every public channel operation with a failure and runs all array operations).

### Trace input bounds

- **Exact length.** For a `range`, `trace` computes the length arithmetically (`_sequence_len`), because `len(range(0, 2**70))` itself raises `OverflowError`.
- **Rejection before work.** A range or sequence over `MAX_TRACE_POINTS` (100,000, unchanged) is rejected before anything is materialised, with the array unchanged.

### Diagnostic completeness

`experimental_wire_states()` names **every** patch without a command, as "k of n patch(es) without a command (patch i: reason; …)". There are at most 24, so nothing is truncated. The actionability policy is unchanged: the batch is refused and never becomes an implicit off.

### Strict boolean admission (Phase 4A.5)

Every behaviour-affecting flag is a pydantic `StrictBool`:
- `TactileCommand.off` and `WireCommand.off` (motor command semantics);
- `MappingEntry.off` and `ExperimentalMapping.off_is_intensity_level` (mapping interpretation);
- `FeatureRange.clip` (normalisation behaviour);
- `PatchResult.valid` (result actionability and availability).

Only `True` and `False` are admitted, from Python and from JSON (`true`/`false`). `1`, `0`, `1.0`, `"yes"`, `"true"`, `"1"`, `""`, `None` and every other value are refused, never coerced.

Contract models re-validate the **raw stored** value (`revalidate_instances="always"`, and `_plan_command` re-validates as the exact class before choosing the off branch). So an instance built with `model_construct` cannot carry a coerced flag through:
- `revalidated()`, `model_copy` or deserialization;
- a nested result or mapping;
- `ErmChannel.apply`, `ErmArray.apply`, `apply_result` or `apply_wire_states`.

`ErmChannel.command(off=…)` already required a real `bool` (`_admit_drive`, Phase 4A.4).

Valid presets serialise identically, so every preset `config_id` is unchanged. No boolean in the tactile package is still coerced.

### Non-overridable semantic validation (Phase 4A.6)

`StrictBool` alone was not enough. Pydantic lets the **caller** override strictness: `model_validate(..., strict=False)` and `model_validate_json(..., strict=False)` turned `off="yes"` or `off=1` into a genuine `True`, and `model_validate_strings` parsed `"yes"` as `True`. After that conversion every later check, including motor admission, saw a legitimate boolean.

The rule is now a semantic type whose `BeforeValidator` examines the **original** input before any pydantic conversion. It runs in every mode, whatever strictness the caller selects (verified with pydantic 2.14.4):
- **`ActualBool`** (`Annotated[StrictBool, BeforeValidator(_actual_bool)]`): only `True`/`False` (Python `bool`, JSON `true`/`false`). Used by the six behavioural flags listed above.
- **`ActualInt`**: only actual integers (Python `int`, JSON integer). Booleans, floats (`15.0`), strings (`"15"`) and every other value are refused. Used by the integers that select motor commands: `wire_state` (`MappingEntry`, `WireCommand`, `TactileCommand`), `intensity_level` (same three models), `LegacyMapping.entries` and `PatchResult.legacy_state`. This is the rule `command_for_wire_state` already applied.

**Supported public deserialization modes** for every tactile contract:

| Entry point | Behaviour |
|---|---|
| Constructor, `model_validate` (default, `strict=True`, `strict=False`) | Supported; the semantic rules hold in every mode |
| `model_validate_json` (default, `strict=True`, `strict=False`) | Supported; JSON `true`/`false` and JSON integers only |
| `model_copy`, `revalidated()` | Supported; always re-validated in full |
| Nested models, `model_construct` instances passed to any of the above | Re-validated from the raw stored value (`revalidate_instances="always"`) |
| `model_validate_strings` (any options) | **Not supported** for models with an `ActualBool` or `ActualInt` field. A string supplied for such a field is always rejected, never converted into a command. Input that omits those fields still validates and the field takes its default (for example `FeatureRange.model_validate_strings({"lo": "0", "hi": "1"})` succeeds with `clip=True`); a model whose `ActualBool`/`ActualInt` field is required (for example `MappingEntry.wire_state`) therefore always rejects. Corrected in Phase 4B: earlier text said every input is rejected |

`PatternSpec` timing, command `duty` and `ErmParams` values already had raw-value `before` validators (Phase 4A.4). These run in every mode as well and were already safe against `strict=False` and strings mode. Their rules are unchanged.

### Remaining limitations

- **Plain attributes.** Channel state attributes (`omega_rpm`, `duty`, …) are ordinary Python attributes. Writing them directly is outside the public contract.
- **Expiry.** A command whose expiry lies beyond `MAX_TIME_US` never expires within the supported timeline (§9, "Expiry beyond the supported timeline").
- **TD-07 and TD-08** stay deferred.

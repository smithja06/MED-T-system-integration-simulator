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

## Phase 4A.1 remediation (2026-12-01)

The Codex review of `de8818a..d5e1095` passed the classifiers and the ERM mathematics (a 50-digit oracle, 102 timestamps, max error 5.46e-12 rpm). It raised three P1 blockers and several P2 findings.

**Fixed in `25fd85e`**, documented in `tactile-components.md` §7:

| Finding | Root cause | Correction |
|---|---|---|
| **C-01:** off and full drive shared wire 15 | Entries were validated one at a time; nothing checked that a wire state has one meaning | Equivalence check over all command-affecting fields; `command_for_wire_state` reverse lookup; exports built from it |
| **C-02:** sliced 6×4 frame exported as legacy; reversed result drove the wrong motors; a 1-patch "4×4" exported one nibble | Layout was checked only inside `classify_inputs`; results, FeatureFrame adaptation, exports and motors trusted their input | One `check_layout` at every boundary; `grid_mode` in results; FeatureFrame field and flag coherence; motors assigned by patch id |
| **C-03:** mutated mapping or deserialized result exported state 15; insertion order changed ids | "Frozen" models held mutable dicts; `model_copy` skipped validation; ids hashed insertion-ordered JSON; `PatchResult.legacy_state` was unconstrained | `FrozenMap`; validating `model_copy`; canonical semantic id (revision excluded); legacy state validated at every boundary; `unavailable_state` removed |
| **P2** | Non-finite and overflowing configs, contradictory availability, fractional timestamps, an empty pattern name meaning continuous | All rejected or reported unavailable; explicit pattern required |
| **Motor semantics** | Refresh, re-arm and zero duty were undefined; zero duty meant off | Documented table (refresh keeps phase; off, expiry and pattern change start a new cycle; zero duty is active) |

**Evidence:**
- `scripts/repro_phase4a1.py`: all 7 cases FAIL on `d5e1095` (and on the pre-fix working tree) and PASS after.
- **Tests:** 46 new regressions in `test_tactile_phase4a1.py`. All 85 tactile tests pass.
- **Analytic pulse example** (9000 rpm, 50/100 ms, 60/60 ms) is unchanged: 3541.224 / 5689.085 / 4215.812 / 6000.362 / 6805.690 rpm at 25 / 50 / 100 / 200 / 400 ms.
- **Full backend:** 439 passed, 2 skipped.

**Phase 4B must also:**
1. Carry the experimental `mapping_id` (and `classifier_id` + revision) in session/trace identity, so the receiver side can call `command_for_wire_state` under the right mapping.
2. Apply results only through `ErmArray.apply_result`, which assigns by patch id.
3. Impose an advancement bound (`max_segments`) and minimum pulse durations suited to the update rate.

## Phase 4A.2 remediation (2026-12-03)

The Codex review of Phase 4A.1 (`231ad0c`) found all seven 4A.1 cases fixed and raised two P1 blockers plus related gaps.

**Implementation:** `1272502`. **Documentation:** the docs commit. Details are in `tactile-components.md` §8.

| Finding | Root cause | Correction |
|---|---|---|
| **A:** a deserialized result kept a valid mapping id and wire state with a contradictory command; direct application ≠ receiver decoding | Results checked each command only for self-consistency; ids were opaque strings unrelated to any configuration | Results embed classifier, normalization, mapping and legacy snapshots; `verify_result` recomputes every patch and requires exact agreement; exports and `apply_result` re-validate and use the mapping's canonical meaning; new `apply_wire_states` (receiver side) |
| **B:** partial advance with desynchronised channels; partial application before a later invalid command | Validation happened lazily during mutation: time was checked against channel 0 only, negative deltas reduced the work bound, commands were checked channel by channel | Validate-then-execute plan for every array operation, plus snapshot/restore of every channel on any failure |
| Signed zero | −0.0 and 0.0 serialised differently | Canonicalised in `config_id()` |
| Stale identities in copies | Ids were never checked against configs | Covered by `verify_result` |
| PatchInput copies | `PatchInput` was not a re-validating model | Re-validating copy; `classify_inputs` re-validates inputs |
| Segment caps | Only compared numerically | `int` ≥ 1 required at every boundary |

**Evidence:**
- `scripts/repro_phase4a2.py`: all 7 cases FAIL on `231ad0c` and PASS after.
- `scripts/repro_phase4a1.py` (7) still passes.
- Tests: 36 new regressions in `test_tactile_phase4a2.py` (including the independent 50-digit oracle); all 120 tactile tests pass.
- Full backend: 507 passed, 2 skipped.
- Only tactile files changed; Phase 3.6 (`399a457`) and the comms, native, V1, UART, vision and frontend code are untouched.

**One test change:** `test_c02_motor_assignment_by_canonical_patch_id` (4A.1) used to hand-build a result whose commands had no mapping. That is exactly what Blocker A now forbids, so it builds the same 16 distinct commands through a 16-category table and mapping. Its assertions are unchanged.

### Phase 4A acceptance (after 4A.2)

| Criterion | Result |
|---|---|
| Every actionable result's commands are the canonical commands of its wire states under its (preserved, valid) mapping | Pass |
| Direct application ≡ receiver-decoded application (4×4 and 6×4) | Pass |
| Deserialization, validated copies, export and application cannot bypass the invariant (including `model_construct`) | Pass |
| Mapping/classifier/legacy identity removal or substitution rejected; no mapping → not exportable or actionable | Pass |
| Every public motor-array operation is atomic (validation and application) | Pass |
| Conservative work bound exact at the cap; invalid caps rejected | Pass |
| Signed-zero ids equal; stale identities rejected; PatchInput copies re-validated | Pass |
| ERM mathematics unchanged (analytic tests and a 50-digit oracle) | Pass |
| All earlier 4A / 4A.1 criteria | Pass |

**Phase 4A remains unapproved until Codex reviews 4A.2.**

### Remaining limitations

- **Cost:** results re-derive every patch on validation (and again at export and application). This is cheap for 16 or 24 patches.
- **Size:** results are larger because they carry their configuration snapshots.
- **Open debt:** TD-07 (pulsed advancement cost) remains deferred.

## Phase 4A.3 remediation (2026-12-03)

The Codex review of Phase 4A.2 (`aeac2a3`) confirmed the 4A.1/4A.2 fixes (including a 50-digit oracle at 107 points, max error 1.82e-12 rpm). It raised **C-04** (a non-exportable result still drove motors) and **C-05** (a rejected trace partially advanced the array), plus three non-blocking gaps.

**Implementation:** `3f0119c`. **Documentation:** the docs commit. Details are in `tactile-components.md` §9, including the public operation contract matrix.

| Finding | Root cause | Correction |
|---|---|---|
| **C-04** | `apply_result` built commands patch by patch and turned a missing command into an implicit off, so it accepted batches that export refused | One path: re-validate → `experimental_wire_states()` → `apply_wire_states`. Explicit `unmapped` fallback; a missing command is never off |
| **C-05** | `trace` called `advance_to` per step, so each step committed independently | Whole-sequence preflight (finite sequence, bounded length, int domain, monotonic, first ≥ channels) with a **total** work budget, then one transaction |
| `segments` changed on failed operations | It was not part of the transactional state | It now counts committed work only and is restored on rollback |
| Deserialization erased reasons | Reasons were free-form and not recomputed | Source reasons stored as validated metadata; `unavailable_reasons` must equal the canonical recomputed list |
| Copies kept unvalidated nested entries | Pydantic does not re-validate nested instances by default | `revalidate_instances="always"` on every contract model |

**Evidence:**
- `scripts/repro_phase4a3.py`: all 5 cases FAIL on `aeac2a3` and PASS after.
- `scripts/repro_phase4a1.py` (7) and `scripts/repro_phase4a2.py` (7) still pass.
- **Tests:** 48 new regressions, and no existing test changed. All 169 tactile tests pass on 3 consecutive runs, including the independent 50-digit oracle and the 9000 rpm pulse example.
- **Vision, engine and continuity:** 55 pass. **Full backend:** 703 passed, 2 skipped.
- **Scope:** only `backend/medt_sim/tactile/` changed; Phase 3.7 (`dd4e90d`) and all other subsystems are untouched.

### Phase 4A.3 acceptance

| # | Criterion | Result |
|---|---|---|
| 1 | Non-exportable results cannot drive motors | Pass |
| 2 | Missing commands never become explicit off | Pass |
| 3 | Explicit exportable fallbacks (`unavailable`, `unmapped`) supported | Pass |
| 4 | Direct and receiver-side application share eligibility (one path) | Pass |
| 5 | Rejected applications do not modify motor state | Pass |
| 6 | Invalid trace sequences rejected before mutation | Pass |
| 7 | Mid-trace failures restore the complete array (future trajectory equals a control) | Pass |
| 8 | Valid trace behaviour unchanged (analytic values, historical snapshots) | Pass |
| 9 | Work budgets cannot be split across compound operations | Pass |
| 10 | `segments` counts committed work only | Pass |
| 11 | Unavailable-feature provenance survives round trips; tampering rejected | Pass |
| 12 | Nested configuration copies, construction and deserialization fully validated | Pass |
| 13 | Configuration identity deterministic and immutable | Pass |
| 14 | ERM mathematics and event timing unchanged | Pass |
| 15 | All previous Phase 4A regressions pass | Pass |
| 16 | Contract matrix matches the implementation (property table over public operations) | Pass |
| 17 | Tactile components independent of the comms lifecycle | Pass |

**Phase 4A remains unapproved until Codex reviews 4A.3.**

### Remaining limitations

- **Source reasons are not authenticated.** They are validated for coherence, not proven.
- **Snapshot cost.** `trace` copies channel state once per call, which is negligible next to the solver.
- **TD-07** (pulsed advancement cost) remains deferred.

## Phase 4A.4 remediation (2026-12-03)

Codex's review of 4A.3 (`b88a744`) confirmed the 4A.3 fixes, including the 50-digit oracle at 102 comparisons within 1.82e-12 rpm. It raised one P1 blocker: **unvalidated motor configuration became actionable through public motor entry points**. It also raised three non-blocking gaps, all corrected here. Details are in `tactile-components.md` §10, and the contract matrix in §9 is updated.

| Finding | Root cause | Correction |
|---|---|---|
| **A**: `ErmParams.model_construct(omega_max_rpm=inf)` drove an `ErmArray` (non-finite speed and amplitude on 16/16 channels at 25 ms) | Constructors stored the given object as-is; validation was assumed | `_admit_params` re-validates every constructor input as an exact `ErmParams` and keeps an owned, frozen copy. Strict numeric domains: no `bool`/`str` coercion; timeout ≤ int64 |
| **B**: a constructed zero-period pulse was committed by `ErmChannel.command`; the next advance raised `ZeroDivisionError` | `command` checked only `isinstance(PatternSpec)` | One admission function `_admit_drive` for channels and arrays re-validates the pattern; command models also re-validate as their exact class; `PatternSpec` timing and command `duty` refuse `bool`/`str`/`Decimal` |
| Standalone failure kept 10 ms and one segment | Only `ErmArray` operations were transactions | `ErmChannel.advance_to`/`command` are transactions; the array uses the private `_advance`/`_command` inside its own transaction |
| `trace(range(0, 2**70))` raised a raw `OverflowError` | `len()` of a huge range overflows | Arithmetic range length; rejected before materialisation |
| Diagnostic listed only 6 missing patches | Deliberate truncation | Every missing patch is named, with "k of n" |

**Evidence:**
- **Reproductions.** `scripts/repro_phase4a4.py`: all 7 cases FAIL on `b88a744` (run in a detached worktree) and PASS after. The 4A.1 (7), 4A.2 (7) and 4A.3 (5) reproductions all pass.
- **Tests.** `test_tactile_phase4a4.py` adds 261 tests: the parameter matrix through four routes, nested pattern/duty/off admission for channels and arrays, finite-output sequences at the domain edges, standalone rollback, an invariant table, range bounds, diagnostics, and an independent 50-digit Decimal oracle.
- **Repeated runs.** 430 tactile tests pass on 3 of 3 consecutive runs.
- **Pulse example.** The values are unchanged: 3541.224, 5689.085, 4215.812, 6000.362 and 6805.690 rpm at 25, 50, 100, 200 and 400 ms. These are illustrative, not measured.
- **Other suites.** Vision, feature-contract and continuity: 59 passed. Full backend: 1022 passed, 2 skipped.
- **Scope.** Only `backend/medt_sim/tactile/` changed. Phase 3.8 (`715f58d`) and the comms code are untouched.

**Intentional test changes.** Three earlier tests (one in 4A.2, two in 4A.3) injected faults by patching the public `ErmChannel.command`/`advance_to`, which the array no longer calls. The injection now targets the private `_command`/`_advance` the array runs, and the assertions are unchanged.

`scripts/repro_phase4a3.py` now injects at `_step`, which exists in every version. It still FAILs on `aeac2a3` (verified in a worktree) and PASSes now.

**Contract tightening:** `PatternSpec` timing must be an integer, and `TactileCommand`/`WireCommand` duty must be a real number. Valid existing configurations and presets are unaffected, and their ids are unchanged.

### Phase 4A.4 acceptance

| # | Criterion | Result |
|---|---|---|
| 1 | Invalid constructed motor parameters cannot become actionable | Pass |
| 2 | Standalone motors and arrays both validate their configuration | Pass |
| 3 | Invalid nested patterns cannot become committed commands | Pass |
| 4 | Valid parameters immutable through public interfaces (owned frozen copy, read-only property) | Pass |
| 5 | Successful operations produce finite modeled state | Pass |
| 6 | Standalone and array command validation consistent (one admission function) | Pass |
| 7 | Rejected standalone operations do not mutate committed state | Pass |
| 8 | Unexpected standalone failures roll back completely | Pass |
| 9 | Future trajectories equal untouched controls after rollback | Pass |
| 10 | Committed segment diagnostics truthful | Pass |
| 11 | Oversized trace ranges rejected safely | Pass |
| 12 | Missing-command diagnostics complete | Pass |
| 13 | Analytical mathematics unchanged (pulse example, 50-digit oracle) | Pass |
| 14 | All previous tactile reproductions pass | Pass |
| 15 | Contract documentation matches the implementation | Pass |
| 16 | Tactile components isolated from the comms runtime | Pass |

**Recommendation:** Phase 4A is ready for independent review at the 4A.4 checkpoint. **It remains unapproved until Codex verifies this.** Phase 4B is not started.

### Remaining limitations

- **Plain attributes.** Channel state attributes are plain attributes; direct writes are outside the public contract.
- **Unauthenticated reasons.** Source reasons are validated for coherence, not authenticated.
- **Deferred debt.** TD-07 (periodic solver) and TD-08 (attempted-work diagnostics) stay deferred.

## Phase 4A.5 remediation (2026-12-04)

Codex's review of 4A.4 (`771a115`) confirmed the 4A.4 fixes and raised one blocker. `ErmChannel.command` refused `off="yes"` and `off=1`, but `TactileCommand`, `WireCommand` and `MappingEntry` coerced those same values to `True`. The coerced command then switched a running motor off through `ErmChannel.apply`, `ErmArray.apply`, `apply_result` and `apply_wire_states`, including from constructed nested instances.

| | |
|---|---|
| **Root cause** | The flags were plain `bool` fields. Pydantic's lax mode turns `1`, `"yes"`, `"true"` and similar into `True`, and re-validation of a constructed instance applied the same coercion, so `_plan_command` saw `off=True` before choosing the off branch |
| **Correction** | `StrictBool` on every behaviour-affecting flag: command and mapping `off`, `off_is_intensity_level`, `clip` and `PatchResult.valid`. Strict validation of the raw value happens before the off branch on every route (`tactile-components.md` §10) |
| **Expiry** | The existing policy, under which an expiry beyond `MAX_TIME_US` is never reached, is now documented in §9 and pinned by a test. Behaviour is unchanged |

**Evidence:**
- **Reproductions.** `scripts/repro_phase4a5.py` covers model coercion and all four application routes, each with `off="yes"` and `off=1`. All FAIL on the `771a115` tactile code: the running motor at 70 ms is switched off at 100 ms (t=100000, off=True, duty 0). All PASS now: the command is rejected and the full state is unchanged (t=70000, off=False, duty 1.0). The 4A.1–4A.4 reproductions all pass.
- **Tests.** `test_tactile_phase4a5.py` adds 87 tests:
  - 16 malformed values across construction, copy, JSON and constructed instances;
  - the channel's `command`/`apply`, with the future compared against a control;
  - array `apply` with the malformed command first, in the middle and last;
  - nested result and mapping flags through `apply_result`/`apply_wire_states`;
  - valid True/False semantics (explicit off, zero-duty active, pulse refresh, expiry, re-arm), identical through a channel and an array;
  - the 8 preset `config_id`s recorded before the change;
  - the expiry boundary.
- **Repeated runs.** Tactile: 517 passed on 3 of 3 runs (corrected in 4A.6; the original text said 516, Codex observed 517), including the analytic pulse example and the 50-digit oracle.
- **Other suites.** Vision, feature-contract and continuity: 59 passed. Full backend: 1153 passed, 2 skipped.
- **Scope.** Only `tactile/contracts.py` changed, plus the new tests, reproduction script and docs. `erm.py`, comms (Phase 3.9), vision, API and frontend are untouched.

**Phase 4A remains unapproved until Codex verifies 4A.5.** Phase 4B is not started.

## Phase 4A.6 remediation (2026-12-04)

Codex's review of 4A.5 (`5eaa1bd`) confirmed the four `model_construct` routes were closed and raised one blocker. With pydantic 2.14.4, `model_validate(..., strict=False)` and `model_validate_json(..., strict=False)` override `StrictBool`, and `MappingEntry.model_validate_strings` turns `off="yes"` into `True`. The converted flag then switched a running motor off (30000 to 73000 us) through all four application routes.

| | |
|---|---|
| **Root cause** | `StrictBool` is pydantic's strict mode for one field, and pydantic lets the caller's `strict=False` override it. String mode parses `"yes"`/`"true"` as booleans. The conversion happened before any tactile code ran, so the motor admission saw a genuine `True` |
| **Correction** | Semantic types `ActualBool` and `ActualInt` in `tactile/contracts.py`, whose `BeforeValidator` checks the original input in every validation mode. Applied to the six behavioural flags and to the integers that select commands (wire state, intensity level, legacy state). `model_validate_strings` is documented as unsupported for these models: a string value for one of these fields is always rejected (`tactile-components.md` §10). **Phase 4B correction:** input that omits such a field still validates with the default, so "always rejects" holds only for models where the field is required |
| **Adjacent audit** | Wire state, intensity level, `LegacyMapping.entries` and `PatchResult.legacy_state` accepted `True`, `15.0` and `"15"` even in default mode. They now use `ActualInt`. Pattern timing, command duty and every `ErmParams` field already had raw `before` validators and were already safe under `strict=False` and strings mode (verified, unchanged) |

**Evidence:**
- **Reproductions.** `scripts/repro_phase4a6.py`, 14 cases: `strict=False` (Python and JSON) with `off="yes"` and `off=1`, `model_validate_strings`, a `True` legacy state, and the four routes for each value. All FAIL at `5eaa1bd` (t=73000, off=True, duty 0). All PASS now: the input is rejected and the motor state is unchanged (t=30000, off=False, duty 1.0). The 4A.1 to 4A.5 reproductions all pass.
- **Tests.** `test_tactile_phase4a6.py` adds 151 tests:
  - the six flags times seven entry points (constructor, `model_validate` default/strict/lax, `model_validate_json` default/strict/lax) with 16 malformed values each, plus valid `True`/`False` and round trips;
  - wire-state and intensity integers in the same seven modes, and legacy states;
  - `model_validate_strings` rejects a string for these fields (inputs omitting a defaulted field still validate; corrected in Phase 4B);
  - nested flags (mapping entries, unavailable and unmapped fallbacks, result patches, mapping and normalization snapshots) and nested wire states under lax and strict modes;
  - constructed, copied and nested `model_construct` instances;
  - the four routes under three modes, comparing the full state before and after, with the future trajectory compared against an untouched control;
  - valid behaviour (explicit off, zero-duty active, pulse refresh, expiry, re-arm, direct and receiver-side equivalence) through each mode;
  - the 8 recorded preset `config_id`s through every JSON mode.

  73 of these fail with the `5eaa1bd` contracts.
- **Repeated runs.** Tactile: 668 passed on 3 of 3 runs.
- **Other suites.** Vision, feature-contract and continuity: 59 passed. Analytical motor selection (`erm`, `pulse`, `oracle`, `analytic`): 36 passed. Full backend: 1403 passed, 2 skipped.
- **Scope.** Only `tactile/contracts.py` changed, plus the new tests, reproduction script and docs. `erm.py`, comms (Phase 3.10), V1, UART, vision, API and frontend are untouched.

**Phase 4A remains unapproved until Codex verifies 4A.6.** Phase 4B is not started.

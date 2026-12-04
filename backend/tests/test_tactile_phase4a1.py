"""Phase 4A.1 regressions: C-01 wire-state ambiguity, C-02 grid/patch identity, C-03 immutability and legacy safety,
P2 numeric/availability/pattern/timestamp validation, and motor command refresh / re-arm semantics."""
import json
import math

import numpy as np
import pytest
from pydantic import ValidationError

from medt_sim.contracts import SimulatorConfig
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import (classify_feature_frame, classify_inputs, inputs_from_arrays,
                                       inputs_from_feature_frame, normalize)
from medt_sim.tactile.contracts import (LEGACY_STATES, ClassifierConfig, ExperimentalMapping, FeatureRange,
                                        LegacyMapping, MappingEntry, NormalizationConfig, PatchInput, PatchResult,
                                        PatternSpec, SourceIdentity, TactileCommand, TactileFrameResult)
from medt_sim.tactile.erm import CONTINUOUS, ErmArray, ErmChannel, ErmParams
from medt_sim.vision.pipeline import FeaturePipeline

STEADY = PatternSpec(kind="continuous")
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
NORM = P.EXAMPLE_NORMALIZATION
W = 9000.0


def mapping(entries, patterns=None, duty=(0.5, 1.0), **kw):
    return ExperimentalMapping(name="t", intensity_duty=duty, patterns=patterns or {"steady": STEADY, "p60": P60},
                               entries=entries, **kw)


def frame(grid, n=2):
    p = FeaturePipeline(SimulatorConfig.model_validate({"grid": {"mode": grid}}), "sess")
    img = np.random.default_rng(3).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    f = None
    for i in range(n):
        f = p.process(np.roll(img, 3 * i, axis=1), frame_id=i, source_kind="synthetic", source_index=i,
                      source_time_s=i / 30, capture_ns=i).features
    return f


def legacy_result(edge=None, motion=None):
    edge = edge if edge is not None else [i / 16 * 0.3 for i in range(16)]
    motion = motion if motion is not None else [(15 - i) * 1.3 for i in range(16)]
    src, inp = inputs_from_arrays(4, 4, edge, motion, "motion_raw_px", "t")
    return classify_inputs(src, 4, 4, inp, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING,
                           P.EXAMPLE_LEGACY_TABLE)


# =============================================================================================== C-01
def test_c01_off_and_full_drive_cannot_share_a_wire_state():
    with pytest.raises(ValidationError, match="wire state 15 is ambiguous"):
        mapping({"a": MappingEntry(wire_state=15, off=True),
                 "b": MappingEntry(wire_state=15, intensity_level=1, pattern="steady")})


def test_c01_same_drive_incompatible_patterns_rejected():
    with pytest.raises(ValidationError, match="ambiguous"):
        mapping({"a": MappingEntry(wire_state=3, intensity_level=1, pattern="steady"),
                 "b": MappingEntry(wire_state=3, intensity_level=1, pattern="p60")})


def test_c01_same_pattern_kind_different_timing_rejected():
    with pytest.raises(ValidationError, match="ambiguous"):
        mapping({"a": MappingEntry(wire_state=3, intensity_level=1, pattern="p60"),
                 "b": MappingEntry(wire_state=3, intensity_level=1, pattern="p40")},
                patterns={"p60": P60, "p40": PatternSpec(kind="pulse", on_ms=40, off_ms=40)})


def test_c01_same_duty_different_intensity_level_rejected():
    with pytest.raises(ValidationError, match="ambiguous"):
        mapping({"a": MappingEntry(wire_state=3, intensity_level=0, pattern="steady"),
                 "b": MappingEntry(wire_state=3, intensity_level=1, pattern="steady")}, duty=(0.5, 0.5))


def test_c01_identical_aliases_accepted_including_equal_patterns_under_other_names():
    m = mapping({"a": MappingEntry(wire_state=3, intensity_level=1, pattern="p60"),
                 "b": MappingEntry(wire_state=3, intensity_level=1, pattern="also60"),
                 "z": MappingEntry(wire_state=15, off=True)},
                patterns={"p60": P60, "also60": PatternSpec(kind="pulse", on_ms=60, off_ms=60)},
                unavailable=MappingEntry(wire_state=15, off=True))
    wc = m.command_for_wire_state(3)
    assert wc.categories == ("a", "b") and wc.duty == 1.0 and wc.pattern_spec == P60 and not wc.off
    off = m.command_for_wire_state(15)
    assert off.off and off.duty == 0.0 and off.categories == ("<unavailable>", "z")


def test_c01_existing_example_preset_is_valid_and_its_off_aliases_agree():
    m = P.EXAMPLE_NINE_STATE_MAPPING
    off = m.command_for_wire_state(15)
    assert off.off and off.categories == ("<unavailable>", "e0_m0")


def test_c01_forward_and_reverse_mapping_agree():
    rng = np.random.default_rng(11)
    src, inp = inputs_from_arrays(6, 4, list(rng.uniform(0, 0.3, 24)), list(rng.uniform(0, 20, 24)),
                                  "motion_raw_px", "t")
    r = classify_inputs(src, 6, 4, inp, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    m = P.EXAMPLE_NINE_STATE_MAPPING
    assert r.mapping_id == m.config_id()
    for p, state in zip(r.patches, r.experimental_wire_states()):
        wc = m.command_for_wire_state(state)
        c = p.experimental
        assert (wc.off, wc.duty, wc.pattern_spec, wc.intensity_level) == (c.off, c.duty, c.pattern_spec, c.intensity_level)
        assert p.category in wc.categories


@pytest.mark.parametrize("state", [9, 10, 14])
def test_c01_unmapped_wire_state_rejected(state):
    with pytest.raises(ValueError, match=f"wire state {state} is not mapped"):
        P.EXAMPLE_NINE_STATE_MAPPING.command_for_wire_state(state)


@pytest.mark.parametrize("bad", [16, -1, 255, True, 3.0, "3"])
def test_c01_wire_state_outside_four_bits_rejected(bad):
    with pytest.raises(ValueError):
        P.EXAMPLE_NINE_STATE_MAPPING.command_for_wire_state(bad)
    if isinstance(bad, int) and not isinstance(bad, bool):
        with pytest.raises(ValidationError):
            MappingEntry(wire_state=bad, off=True)


# =============================================================================================== C-02
@pytest.mark.parametrize("grid,rows", [("4x4", 4), ("6x4", 6)])
def test_c02_valid_real_frames(grid, rows):
    f = frame(grid)
    r = classify_feature_frame(f, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_LEGACY_TABLE)
    assert (r.grid_mode, r.grid_rows, r.grid_cols, len(r.patches)) == (grid, rows, 4, rows * 4)
    assert [(p.patch_id, p.row, p.col) for p in r.patches] == [(p.patch_id, p.row, p.col) for p in f.patches]
    if grid == "4x4":
        states = r.legacy_wire_states()
        assert states == [P.EXAMPLE_LEGACY_TABLE.entries[p.category] for p in r.patches]  # positions, not just count
    else:
        with pytest.raises(ValueError, match="4x4"):
            r.legacy_wire_states()


def _bad_frame(**update):
    return frame("6x4").model_copy(update=update)  # pydantic's unvalidated copy, as in Codex's reproduction


def test_c02_plain_truncation_of_6x4_rejected():
    f = frame("6x4")
    with pytest.raises(ValueError, match="exactly 24 patches, got 16"):
        classify_feature_frame(f.model_copy(update={"patches": f.patches[:16]}), NORM, P.EXAMPLE_EDGE_ONLY)


def test_c02_truncation_with_contradictory_grid_rows_rejected():
    f = frame("6x4")
    bad = f.model_copy(update={"patches": f.patches[:16], "grid_rows": 4})
    with pytest.raises(ValueError, match="grid_mode 6x4 contradicts"):
        classify_feature_frame(bad, NORM, P.EXAMPLE_COMBINED_TABLE, legacy=P.EXAMPLE_LEGACY_TABLE)


def test_c02_contradictory_mode_and_dimensions_rejected():
    with pytest.raises(ValueError, match="contradicts"):
        inputs_from_feature_frame(_bad_frame(grid_mode="4x4"), "motion_raw_px")
    with pytest.raises(ValueError, match="unsupported grid"):
        inputs_from_feature_frame(_bad_frame(grid_cols=6), "motion_raw_px")


def test_c02_missing_duplicate_reordered_invalid_patches():
    f = frame("4x4")
    ps = list(f.patches)
    cases = {
        "missing": ps[:7] + ps[8:],
        "duplicate": ps[:3] + [ps[2]] + ps[4:],
        "reversed": list(reversed(ps)),
        "invalid id": ps[:5] + [ps[5].model_copy(update={"patch_id": 99})] + ps[6:],
        "wrong row": ps[:5] + [ps[5].model_copy(update={"row": 3})] + ps[6:],
        "wrong col": ps[:5] + [ps[5].model_copy(update={"col": 0})] + ps[6:],
    }
    for name, patches in cases.items():
        with pytest.raises(ValueError):
            classify_feature_frame(f.model_copy(update={"patches": patches}), NORM, P.EXAMPLE_EDGE_ONLY)


def test_c02_one_patch_result_and_invalid_deserialized_results_rejected():
    d = legacy_result().model_dump()
    for mutate in (lambda x: x.update(patches=x["patches"][:1]),
                   lambda x: x.update(patches=list(reversed(x["patches"]))),
                   lambda x: x.update(grid_mode="6x4"),
                   lambda x: x.update(grid_rows=6),
                   lambda x: x["patches"][4].update(patch_id=5),
                   lambda x: x["patches"][4].update(row=0)):
        bad = json.loads(json.dumps(d))
        mutate(bad)
        with pytest.raises(ValidationError):
            TactileFrameResult.model_validate(bad)
    ok = TactileFrameResult.model_validate_json(legacy_result().model_dump_json())
    assert ok == legacy_result()


def test_c02_export_boundaries_revalidate_even_unvalidated_objects():
    good = legacy_result()
    broken = TactileFrameResult.model_construct(**{**dict(good), "patches": tuple(reversed(good.patches))})
    with pytest.raises(ValueError, match="canonical order"):
        broken.experimental_wire_states()
    with pytest.raises(ValueError, match="canonical order"):
        broken.legacy_wire_states()
    arr = ErmArray(16, ErmParams())
    with pytest.raises(ValueError, match="canonical order"):
        arr.apply_result(0, broken)
    assert all(c.off for c in arr.channels)  # nothing was applied


def test_c02_motor_assignment_by_canonical_patch_id():
    # Phase 4A.2: a result can no longer carry commands that its embedded mapping does not derive, so the 16 distinct
    # commands come from a 4x4 lookup table (16 categories) and a mapping with 16 distinct states and duties.
    k = range(16)
    clf = ClassifierConfig(strategy="combined_table", edge_thresholds=(0.25, 0.5, 0.75),
                           motion_thresholds=(0.25, 0.5, 0.75),
                           table=tuple(tuple(f"c{e * 4 + m}" for m in range(4)) for e in range(4)))
    m16 = ExperimentalMapping(name="distinct16", intensity_duty=tuple((i + 1) / 16 for i in k),
                              patterns={"steady": STEADY},
                              entries={f"c{i}": MappingEntry(wire_state=i, intensity_level=i, pattern="steady") for i in k})
    edge = [((i // 4) + 0.5) / 4 * 0.3 for i in k]  # edge level i // 4
    motion = [((i % 4) + 0.5) / 4 * 20.0 for i in k]  # motion level i % 4  ->  patch i gets category c{i}
    src, inp = inputs_from_arrays(4, 4, edge, motion, "motion_raw_px", "distinct")
    r = classify_inputs(src, 4, 4, inp, NORM, clf, m16)
    assert [p.category for p in r.patches] == [f"c{i}" for i in k]
    arr = ErmArray(16, ErmParams())
    arr.apply_result(0, r)
    assert [c.duty for c in arr.channels] == [(i + 1) / 16 for i in range(16)]  # channel i <- patch i
    assert r.experimental_wire_states() == list(range(16))
    with pytest.raises(ValueError, match="does not match"):
        ErmArray(24, ErmParams()).apply_result(0, r)


def test_c02_standalone_input_construction():
    with pytest.raises(ValidationError, match="unsupported grid"):
        PatchInput(grid_rows=5, grid_cols=5, patch_id=0, row=0, col=0, edge_density=0.1, motion=1.0,
                   motion_source="motion_raw_px")
    with pytest.raises(ValidationError, match="not a canonical"):
        PatchInput(grid_rows=4, grid_cols=4, patch_id=5, row=0, col=1, edge_density=0.1, motion=1.0,
                   motion_source="motion_raw_px")
    with pytest.raises(ValueError, match="unsupported grid"):
        inputs_from_arrays(5, 4, [0.1] * 20, [1.0] * 20, "motion_raw_px", "t")


# =============================================================================================== C-03
def test_c03_validated_legacy_mapping_cannot_be_mutated():
    m = P.EXAMPLE_LEGACY_TABLE
    with pytest.raises(TypeError):
        m.entries["e0_m0"] = 15
    with pytest.raises(ValidationError):
        m.entries = {"e0_m0": 15}
    with pytest.raises(TypeError):
        m.entries._d = {}
    with pytest.raises(ValidationError, match="not a legacy firmware state"):
        m.model_copy(update={"entries": {"e0_m0": 15}})  # copies re-validate
    assert m.entries["e0_m0"] == 0


def test_c03_constructor_input_mutation_does_not_leak():
    src = {"x": 0, "y": 5}
    m = LegacyMapping(name="m", entries=src)
    before = m.config_id()
    src["x"] = 15
    assert m.entries["x"] == 0 and m.config_id() == before
    pats, ents = {"steady": STEADY}, {"a": MappingEntry(wire_state=1, intensity_level=0, pattern="steady")}
    em = mapping(ents, patterns=pats)
    pats["steady"] = P60
    ents["a"] = MappingEntry(wire_state=1, off=True)
    assert em.patterns["steady"] == STEADY and not em.entries["a"].off


def test_c03_nested_experimental_configuration_is_immutable():
    m = P.EXAMPLE_NINE_STATE_MAPPING
    with pytest.raises(TypeError):
        m.patterns["steady"] = P60
    with pytest.raises(ValidationError):
        m.patterns["pulse_fast"].on_ms = 1
    with pytest.raises(ValidationError):
        m.entries["e2_m2"].wire_state = 15
    with pytest.raises((TypeError, AttributeError)):  # FrozenMap has no mutating methods at all
        m.entries.pop("e2_m2")


def test_c03_invalid_legacy_state_rejected_on_deserialization_and_export():
    d = legacy_result().model_dump()
    for bad in (15, 3, 11, -1):
        x = json.loads(json.dumps(d))
        x["patches"][0]["legacy_state"] = bad
        with pytest.raises(ValidationError, match="legacy"):
            TactileFrameResult.model_validate(x)
    good = legacy_result()
    p0 = PatchResult.model_construct(**{**dict(good.patches[0]), "legacy_state": 15})
    broken = TactileFrameResult.model_construct(**{**dict(good), "patches": (p0,) + good.patches[1:]})
    with pytest.raises(ValueError, match="not a legacy firmware state"):
        broken.legacy_wire_states()


def test_c03_canonical_identity():
    a = LegacyMapping(name="m", entries={"x": 0, "y": 5})
    b = LegacyMapping(name="m", entries={"y": 5, "x": 0})
    assert a.config_id() == b.config_id() and a == b
    e1 = mapping({"a": MappingEntry(wire_state=1, intensity_level=0, pattern="steady"),
                  "b": MappingEntry(wire_state=2, intensity_level=1, pattern="p60")})
    e2 = mapping({"b": MappingEntry(wire_state=2, intensity_level=1, pattern="p60"),
                  "a": MappingEntry(wire_state=1, intensity_level=0, pattern="steady")},
                 patterns={"p60": P60, "steady": STEADY})
    assert e1.config_id() == e2.config_id()
    # semantic changes change the id
    assert e1.model_copy(update={"intensity_duty": (0.5, 0.9)}).config_id() != e1.config_id()
    assert mapping(dict(e1.entries), patterns={"steady": STEADY, "p60": PatternSpec(kind="pulse", on_ms=60, off_ms=61)}
                   ).config_id() != e1.config_id()
    assert LegacyMapping(name="m", entries={"x": 0, "y": 6}).config_id() != a.config_id()
    # ordered thresholds stay ordered; revision is not semantic
    c = P.EXAMPLE_COMBINED_TABLE
    assert c.model_copy(update={"revision": 9}).config_id() == c.config_id()
    with pytest.raises(ValidationError, match="ascending"):
        c.model_copy(update={"edge_thresholds": (2 / 3, 1 / 3)})


def test_c03_historical_results_and_round_trips():
    r = legacy_result()
    snapshot = r.model_dump_json()
    m2 = P.EXAMPLE_NINE_STATE_MAPPING.model_copy(update={"intensity_duty": (0.1, 0.2, 0.3, 0.4, 0.5)})
    assert m2.config_id() != r.mapping_id and r.model_dump_json() == snapshot  # history unchanged
    for cfg in (P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_LEGACY_TABLE, P.EXAMPLE_COMBINED_TABLE, NORM):
        back = type(cfg).model_validate_json(cfg.model_dump_json())
        assert back == cfg and back.config_id() == cfg.config_id()
    assert TactileFrameResult.model_validate_json(snapshot) == r


def test_c03_legacy_export_exactly_16_valid_states_and_unavailable_stays_unavailable():
    states = legacy_result().legacy_wire_states()
    assert len(states) == 16 and set(states) <= set(LEGACY_STATES) and 15 not in states
    r = legacy_result(edge=[None] + [0.1] * 15)
    assert r.patches[0].legacy_state is None and not r.patches[0].valid
    assert r.patches[0].experimental.off and r.patches[0].experimental.wire_state == 15  # experimental off, separate
    with pytest.raises(ValueError, match="patch 0 has no legacy state"):
        r.legacy_wire_states()
    with pytest.raises(ValidationError):
        LegacyMapping(name="m", entries={"x": 0}, unavailable_state=0)  # no substitute state exists any more


# =============================================================================================== P2
def test_p2_contradictory_availability_rejected():
    with pytest.raises(ValidationError, match="marked available"):
        PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=None, motion=1.0,
                   motion_source="motion_raw_px")
    with pytest.raises(ValidationError, match="marked unavailable"):
        PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=0.1, motion=1.0,
                   motion_source="motion_raw_px", edge_unavailable="x")
    f = frame("4x4")
    ps = list(f.patches)
    for upd in ({"edge_valid": True, "edge_density": None}, {"edge_valid": False},
                {"motion_valid": True, "motion_raw_px": None}, {"motion_valid": False},
                {"motion_comp_valid": True}):
        bad = f.model_copy(update={"patches": [ps[0].model_copy(update=upd)] + ps[1:]})
        with pytest.raises(ValueError, match="contradicts"):
            inputs_from_feature_frame(bad, "motion_raw_px")
    with pytest.raises(ValueError, match="no flow interval"):
        inputs_from_feature_frame(f.model_copy(update={"flow_interval": None}), "motion_raw_px")
    with pytest.raises(ValueError, match="flow reset reason"):
        inputs_from_feature_frame(f.model_copy(update={"flow_reset_reason": "seek"}), "motion_raw_px")


def test_p2_single_feature_strategy_with_unused_feature_unavailable():
    f0 = frame("4x4", n=1)  # first frame: no flow
    r = classify_feature_frame(f0, NORM, P.EXAMPLE_EDGE_ONLY)
    assert all(p.valid and p.motion is None and p.motion_norm is None for p in r.patches)


def test_p2_numeric_validation():
    for lo, hi in ((float("nan"), 1.0), (0.0, float("inf")), (float("-inf"), 1.0), (-1e308, 1e308), (1.0, 1.0)):
        with pytest.raises(ValidationError):
            FeatureRange(lo=lo, hi=hi)
    with pytest.raises(ValidationError):
        ClassifierConfig(strategy="edge_only", edge_thresholds=(float("nan"),), level_categories=("a", "b"))
    for w in ({"edge_weight": float("inf")}, {"edge_weight": 1e308, "motion_weight": 1e308}, {"motion_weight": -1.0}):
        with pytest.raises(ValidationError):
            ClassifierConfig(strategy="combined_weighted", level_categories=("a", "b", "c"), **w)
    for kw in ({"omega_max_rpm": float("inf")}, {"omega_max_rpm": float("nan")}, {"tau_up_s": float("nan")},
               {"tau_up_s": 0.0}, {"tau_down_s": -1.0}, {"tau_down_s": float("inf")}):
        with pytest.raises(ValidationError):
            ErmParams(**kw)
    for d in (float("nan"), 1.5, -0.1, float("inf")):
        with pytest.raises(ValidationError):
            TactileCommand(category="a", wire_state=1, off=False, intensity_level=0, duty=d, pattern="s",
                           pattern_spec=STEADY)
        with pytest.raises(ValueError):
            ErmChannel(ErmParams()).command(0, d)
    with pytest.raises(ValidationError):
        ExperimentalMapping(name="x", intensity_duty=(float("nan"),), patterns={}, entries={})
    # arithmetic that would overflow is reported unavailable, never non-finite
    cfg = NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3), motion=FeatureRange(lo=0.0, hi=1e-300, clip=False))
    p = PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=0.1, motion=1e10,
                   motion_source="motion_raw_px")
    e, m, reasons = normalize(p, cfg)
    assert m is None and "motion_normalisation_overflow" in reasons and math.isfinite(e)


def test_p2_fractional_timestamps_rejected():
    c = ErmChannel(ErmParams())
    for t in (1.5, 1000.0, True, "1000"):
        with pytest.raises(TypeError):
            c.advance_to(t)
        with pytest.raises(TypeError):
            c.command(t, 0.5)
    with pytest.raises(TypeError):
        ErmArray(2, ErmParams()).advance_to(2.5)
    c.advance_to(np.int64(5))  # integral types are accepted
    c.advance_to(5)  # zero elapsed
    assert c.t_us == 5


def test_p2_patterns_cannot_silently_become_steady():
    with pytest.raises(ValidationError):
        MappingEntry(wire_state=1, intensity_level=0, pattern="")
    with pytest.raises(ValidationError, match="pattern names"):
        mapping({"a": MappingEntry(wire_state=1, intensity_level=0, pattern=" ")}, patterns={" ": P60})
    with pytest.raises(ValidationError, match="needs a defined pattern"):
        mapping({"a": MappingEntry(wire_state=1, intensity_level=0)})
    with pytest.raises(ValidationError, match="explicit pattern"):
        TactileCommand(category="a", wire_state=1, off=False, intensity_level=0, duty=1.0, pattern=None,
                       pattern_spec=None)
    with pytest.raises(ValidationError):
        PatternSpec(kind="pulse", on_ms=0, off_ms=60)
    with pytest.raises(TypeError, match="PatternSpec"):
        ErmChannel(ErmParams()).command(0, 1.0, None)


# =============================================================================================== motor semantics
def ch(timeout=None, up=0.05, down=0.10):
    return ErmChannel(ErmParams(omega_max_rpm=W, tau_up_s=up, tau_down_s=down, command_timeout_us=timeout))


def test_analytic_pulse_example_unchanged():
    c = ch()
    c.command(0, 1.0, P60)
    expected = {25_000: 3541.224, 50_000: 5689.085, 100_000: 4215.812, 200_000: 6000.362, 400_000: 6805.690}
    for t, w in expected.items():
        c.advance_to(t)
        assert c.omega_rpm == pytest.approx(w, abs=1e-3), t


def test_repeated_20hz_commands_preserve_phase():
    ref, refreshed = ch(), ch(timeout=100_000)
    ref.command(0, 1.0, P60)
    refreshed.command(0, 1.0, P60)
    for t in range(0, 1_000_001, 10_000):
        if t and t % 50_000 == 0:
            refreshed.command(t, 1.0, P60)  # 20 Hz refresh of the unchanged 60/60 pattern
        ref.advance_to(t)
        refreshed.advance_to(t)
        assert refreshed.gate_on(t) == ref.gate_on(t)
        assert refreshed.omega_rpm == pytest.approx(ref.omega_rpm, rel=1e-12)


def test_refresh_before_and_exactly_at_expiry():
    c = ch(timeout=100_000)
    c.command(0, 1.0, P60)
    c.command(90_000, 1.0, P60)  # before expiry: refresh, phase kept, expiry -> 190 ms
    assert c.active(150_000) and c.pattern_t0_us == 0
    assert c.gate_on(130_000) and not c.gate_on(70_000)  # still the cycle that began at t=0
    d = ch(timeout=100_000)
    d.command(0, 1.0, P60)
    d.command(100_000, 1.0, P60)  # exactly at expiry: expired, so a new activation
    assert d.pattern_t0_us == 100_000 and d.gate_on(100_000)  # old phase would be off at 100 ms (100 % 120 = 100)


def test_rearm_after_expiry_and_after_off_start_a_new_cycle():
    c = ch(timeout=100_000)
    c.command(0, 1.0, P60)
    c.advance_to(150_000)
    assert not c.active(150_000) and c.target_rpm(150_000) == 0.0
    c.command(170_000, 1.0, P60)
    assert c.pattern_t0_us == 170_000 and c.gate_on(200_000)  # kept phase would be off at 200 ms (200 % 120 = 80)
    d = ch()
    d.command(0, 1.0, P60)
    d.command(70_000, 0.0, off=True)
    d.command(100_000, 1.0, P60)
    assert d.pattern_t0_us == 100_000 and d.gate_on(100_000)


def test_zero_duty_active_command_keeps_phase():
    c = ch()
    c.command(0, 0.0, P60)
    assert c.active(0) and c.target_rpm(0) == 0.0 and not c.off
    c.command(50_000, 1.0, P60)  # refresh of an ACTIVE (zero-drive) command: phase kept from t=0
    assert c.pattern_t0_us == 0 and not c.gate_on(70_000)


def test_pattern_change_and_drive_change():
    c = ch()
    c.command(0, 1.0, P60)
    c.command(30_000, 1.0, PatternSpec(kind="pulse", on_ms=40, off_ms=40))  # different pattern -> new cycle
    assert c.pattern_t0_us == 30_000
    d = ch()
    d.command(0, 1.0, P60)
    d.command(70_000, 0.5, P60)  # same pattern, new drive: phase kept
    assert d.pattern_t0_us == 0 and not d.gate_on(70_000) and d.target_rpm(120_000) == 0.5 * W


def test_command_replacement_while_rotating():
    lnh = 0.6931471805599453
    c = ch(up=0.05 / lnh, down=0.1 / lnh)
    c.command(0, 1.0, CONTINUOUS)
    c.advance_to(50_000)
    assert c.omega_rpm == pytest.approx(W / 2, rel=1e-9)
    c.command(50_000, 0.25, CONTINUOUS)
    c.advance_to(150_000)
    assert c.omega_rpm == pytest.approx(2250 + 2250 / 2, rel=1e-9)


def test_advancement_bound_refuses_before_doing_work():
    arr = ErmArray(24, ErmParams())
    fast = PatternSpec(kind="pulse", on_ms=1, off_ms=1)
    for c in arr.channels:
        c.command(0, 1.0, fast)
    with pytest.raises(ValueError, match="pattern segments"):
        arr.advance_to(60_000_000, max_segments=100_000)
    assert arr.t_us == 0  # refused up front
    arr.advance_to(10_000, max_segments=100_000)
    assert arr.t_us == 10_000

"""Phase 4A: normalisation, classification and mapping. Expected values are written out by hand."""
import math

import numpy as np
import pytest
from pydantic import ValidationError

from medt_sim.comms import v1
from medt_sim.contracts import SimulatorConfig
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import (classify_feature_frame, classify_inputs, inputs_from_arrays, level, normalize)
from medt_sim.tactile.contracts import (ClassifierConfig, ExperimentalMapping, FeatureRange, LegacyMapping,
                                        MappingEntry, NormalizationConfig, PatchInput, PatternSpec, SourceIdentity,
                                        legacy_semantics)
from medt_sim.vision.pipeline import FeaturePipeline

NORM = P.EXAMPLE_NORMALIZATION


def run(rows, cols, edge, motion, clf, mapping=None, legacy=None, norm=NORM, label="unit-test"):
    src, inputs = inputs_from_arrays(rows, cols, edge, motion, norm.motion_source, label)
    return classify_inputs(src, rows, cols, inputs, norm, clf, mapping, legacy)


def one(e, m, **kw):
    return PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=e, motion=m,
                      motion_source="motion_raw_px", **kw)


# ------------------------------------------------------------------------------------------------ normalisation
def test_edge_normalisation_values_and_clipping():
    cfg = NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3), motion=FeatureRange(lo=0.0, hi=20.0))
    assert normalize(one(0.15, 5.0), cfg)[:2] == (pytest.approx(0.5), pytest.approx(0.25))
    assert normalize(one(0.6, 40.0), cfg)[:2] == (1.0, 1.0)  # clipped
    unclipped = NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3, clip=False), motion=FeatureRange(lo=0.0, hi=20.0, clip=False))
    assert normalize(one(0.6, 40.0), unclipped)[:2] == (pytest.approx(2.0), pytest.approx(2.0))
    offset = NormalizationConfig(edge=FeatureRange(lo=0.1, hi=0.2), motion=FeatureRange(lo=2.0, hi=4.0))
    assert normalize(one(0.05, 1.0), offset)[:2] == (0.0, 0.0)  # below lo clips to 0
    assert normalize(one(0.175, 3.5), offset)[:2] == (pytest.approx(0.75), pytest.approx(0.75))


def test_motion_sources_and_units():
    for src in ("motion_raw_px", "motion_raw_px_per_s", "motion_comp_px"):
        cfg = NormalizationConfig(motion_source=src, motion=FeatureRange(lo=0.0, hi=100.0))
        p = PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=0.1, motion=25.0,
                       motion_source=src)
        assert normalize(p, cfg)[1] == pytest.approx(0.25)
    with pytest.raises(ValueError, match="motion source"):
        normalize(one(0.1, 1.0), NormalizationConfig(motion_source="motion_comp_px"))


@pytest.mark.parametrize("bad,reason", [(float("nan"), "non_finite"), (float("inf"), "non_finite"),
                                        (-0.1, "out_of_domain")])
def test_invalid_values_are_unavailable_not_zero(bad, reason):
    e, m, reasons = normalize(one(bad, bad), NORM)
    assert e is None and m is None and f"edge_{reason}" in reasons and f"motion_{reason}" in reasons
    assert normalize(one(1.5, 1.0), NORM)[0] is None  # edge density is a fraction: > 1 is out of domain


def test_missing_features_stay_unavailable():
    r = run(4, 4, [None] * 16, [None] * 16, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    for p in r.patches:
        assert p.edge_norm is None and p.motion_norm is None and p.category is None and not p.valid
        assert "edge_unavailable (synthetic input)" in p.unavailable_reasons
    # the example mapping sends an explicit OFF for unavailable patches (it never invents a measurement)
    assert {p.experimental.wire_state for p in r.patches} == {15} and all(p.experimental.off for p in r.patches)


# ------------------------------------------------------------------------------------------------ classification
def test_threshold_boundaries_belong_to_the_higher_level():
    assert [level(x, (0.25, 0.5)) for x in (0.0, 0.2499999, 0.25, 0.4999999, 0.5, 1.0)] == [0, 0, 1, 1, 2, 2]
    clf = ClassifierConfig(strategy="edge_only", edge_thresholds=(0.25, 0.5), level_categories=("a", "b", "c"))
    # normalised edge = raw / 0.3: 0.075 -> 0.25 exactly, 0.15 -> 0.5 exactly
    r = run(4, 4, [0.075, 0.0749, 0.15, 0.1499] + [0.0] * 12, [None] * 16, clf)
    assert [p.category for p in r.patches[:4]] == ["b", "a", "c", "b"]


def test_edge_only_ignores_missing_motion_and_motion_only_ignores_missing_edge():
    r = run(4, 4, [0.3] * 16, [None] * 16, P.EXAMPLE_EDGE_ONLY)
    assert {p.category for p in r.patches} == {"texture_high"} and all(p.valid for p in r.patches)
    r = run(4, 4, [None] * 16, [10.0] * 16, P.EXAMPLE_MOTION_ONLY)
    assert {p.category for p in r.patches} == {"motion_mid"}  # 10/20 = 0.5 -> middle level


def test_combined_weighted_score():
    clf = ClassifierConfig(strategy="combined_weighted", edge_weight=1.0, motion_weight=3.0,
                           score_thresholds=(0.5,), level_categories=("lo", "hi"))
    # edge 0.3 -> 1.0, motion 4 -> 0.2: score = (1*1.0 + 3*0.2) / 4 = 0.4 -> lo
    # edge 0.0 -> 0.0, motion 14 -> 0.7: score = (0 + 2.1) / 4 = 0.525 -> hi
    r = run(4, 4, [0.3, 0.0] + [0.0] * 14, [4.0, 14.0] + [0.0] * 14, clf)
    assert [p.category for p in r.patches[:2]] == ["lo", "hi"]
    swapped = clf.model_copy(update={"edge_weight": 3.0, "motion_weight": 1.0})
    r = run(4, 4, [0.3, 0.0] + [0.0] * 14, [4.0, 14.0] + [0.0] * 14, swapped)
    # (3*1.0 + 0.2)/4 = 0.8 -> hi ; (0 + 0.7)/4 = 0.175 -> lo
    assert [p.category for p in r.patches[:2]] == ["hi", "lo"]


def test_combined_needs_both_features():
    r = run(4, 4, [0.3] * 16, [None] * 16, P.EXAMPLE_COMBINED_WEIGHTED)
    assert all(p.category is None and "combined classifier needs both" in " ".join(p.unavailable_reasons) for p in r.patches)


def test_configurable_lookup_table():
    table = (("calm", "moving", "moving"), ("textured", "busy", "busy"), ("textured", "busy", "alarm"))
    clf = ClassifierConfig(strategy="combined_table", edge_thresholds=(1 / 3, 2 / 3), motion_thresholds=(1 / 3, 2 / 3),
                           table=table)
    # (edge raw, motion raw) -> normalised (e/0.3, m/20) -> levels
    cases = [((0.0, 0.0), "calm"), ((0.0, 19.0), "moving"), ((0.15, 10.0), "busy"), ((0.29, 19.0), "alarm"),
             ((0.29, 0.0), "textured")]
    r = run(4, 4, [c[0][0] for c in cases] + [0.0] * 11, [c[0][1] for c in cases] + [0.0] * 11, clf)
    assert [p.category for p in r.patches[:5]] == [c[1] for c in cases]
    with pytest.raises(ValidationError, match="3x3 table"):
        ClassifierConfig(strategy="combined_table", table=(("a", "b"),))


def test_invalid_classifier_configs():
    with pytest.raises(ValidationError, match="ascending"):
        ClassifierConfig(strategy="edge_only", edge_thresholds=(0.5, 0.5), level_categories=("a", "b", "c"))
    with pytest.raises(ValidationError, match="level_categories"):
        ClassifierConfig(strategy="edge_only", level_categories=("a",))
    with pytest.raises(ValidationError, match="positive total weight"):
        ClassifierConfig(strategy="combined_weighted", edge_weight=0, motion_weight=0,
                         level_categories=("a", "b", "c"))


def test_deterministic_output_and_identity():
    rng = np.random.default_rng(7)
    edge, motion = list(rng.uniform(0, 0.3, 24)), list(rng.uniform(0, 20, 24))
    a = run(6, 4, edge, motion, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    b = run(6, 4, list(edge), list(motion), P.EXAMPLE_COMBINED_TABLE.model_copy(), P.EXAMPLE_NINE_STATE_MAPPING)
    assert a.model_dump_json() == b.model_dump_json()
    c = run(6, 4, edge, motion, P.EXAMPLE_COMBINED_TABLE.model_copy(update={"revision": 1}), P.EXAMPLE_NINE_STATE_MAPPING)
    # Phase 4A.1: revision is recorded separately and is NOT part of the semantic id; a semantic change is
    assert c.classifier_revision == 1 and c.classifier_id == a.classifier_id
    d = run(6, 4, edge, motion, P.EXAMPLE_COMBINED_TABLE.model_copy(update={"edge_thresholds": (0.3, 0.7)}),
            P.EXAMPLE_NINE_STATE_MAPPING)
    assert d.classifier_id != a.classifier_id


@pytest.mark.parametrize("rows,cols", [(6, 4), (4, 4)])
def test_cardinality_and_patch_identity(rows, cols):
    n = rows * cols
    r = run(rows, cols, [i / n * 0.3 for i in range(n)], [1.0] * n, P.EXAMPLE_EDGE_ONLY, P.EXAMPLE_NINE_STATE_MAPPING)
    assert len(r.patches) == n and (r.grid_rows, r.grid_cols) == (rows, cols)
    assert [(p.patch_id, p.row, p.col) for p in r.patches] == [(i, i // cols, i % cols) for i in range(n)]


def test_no_truncation_or_mismatched_grids():
    src, inputs = inputs_from_arrays(6, 4, [0.1] * 24, [1.0] * 24, "motion_raw_px", "t")
    with pytest.raises(ValueError, match="no truncation"):
        classify_inputs(src, 4, 4, inputs[:16] + inputs[16:], NORM, P.EXAMPLE_EDGE_ONLY)
    with pytest.raises(ValueError, match="never truncated"):
        classify_inputs(src, 4, 4, inputs[:16], NORM, P.EXAMPLE_EDGE_ONLY)  # first 16 of a 6x4 grid: still refused
    r = run(6, 4, [0.1] * 24, [1.0] * 24, P.EXAMPLE_COMBINED_TABLE, legacy=P.EXAMPLE_LEGACY_TABLE)
    with pytest.raises(ValueError, match="never truncated|instead of truncating"):
        r.legacy_wire_states()


# ------------------------------------------------------------------------------------------------ mapping
def test_wire_state_range_is_four_bits():
    with pytest.raises(ValidationError):
        MappingEntry(wire_state=16, intensity_level=0, pattern="x")
    with pytest.raises(ValidationError):
        MappingEntry(wire_state=-1, intensity_level=0, pattern="x")
    r = run(6, 4, [0.29] * 24, [19.0] * 24, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    states = r.experimental_wire_states()
    assert len(states) == 24 and all(0 <= s <= 15 for s in states)
    raw = v1.raw_frame(0, states, valid=range(16))  # packs into the V1 nibble format unchanged (24 patches -> 12 B)
    assert v1.unpack_states(raw[4:-1]) == states


def test_legacy_and_experimental_mappings_are_separate():
    r = run(4, 4, [0.0] * 16, [0.0] * 16, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_LEGACY_TABLE)
    p = r.patches[0]
    assert p.category == "e0_m0"
    assert p.experimental.off and p.experimental.wire_state == 15 and p.experimental.duty == 0.0
    assert p.legacy_state == 0 and legacy_semantics(0) == {"intensity_percent": 25, "blink_hz": 1, "off": False}
    assert r.legacy_wire_states() == [0] * 16
    with pytest.raises(ValidationError, match="not a legacy firmware state"):
        LegacyMapping(name="x", entries={"a": 3})  # (brightness 0, depth 3) is not a legacy state
    with pytest.raises(ValidationError, match="not a legacy firmware state"):
        LegacyMapping(name="x", entries={"a": 15})  # no legacy "off" exists


def test_explicit_off_configurable_inside_or_outside_intensity_levels():
    outside = P.EXAMPLE_NINE_STATE_MAPPING
    assert outside.off_is_intensity_level is False and len(outside.intensity_duty) == 5
    assert all(d > 0 for d in outside.intensity_duty)  # off is a separate command, not a level
    inside = P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED
    r = run(4, 4, [0.0] * 16, [0.0] * 16, P.EXAMPLE_COMBINED_WEIGHTED, inside)
    assert r.patches[0].category == "s0" and r.patches[0].experimental.off and r.patches[0].experimental.duty == 0.0
    with pytest.raises(ValidationError, match="level 0 is the off level"):
        ExperimentalMapping(name="x", intensity_duty=(0.0, 1.0), off_is_intensity_level=True,
                            patterns={"p": PatternSpec(kind="continuous")},
                            entries={"a": MappingEntry(wire_state=1, intensity_level=0, pattern="p")})
    with pytest.raises(ValidationError, match="intensity_duty\\[0\\] == 0"):
        ExperimentalMapping(name="x", intensity_duty=(0.5, 1.0), off_is_intensity_level=True, patterns={}, entries={})


def test_example_labels_never_claim_approval():
    for m in (P.EXAMPLE_NINE_STATE_MAPPING, P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED, P.EXAMPLE_LEGACY_TABLE):
        assert "not a team-approved" in m.label


# ------------------------------------------------------------------------------------------------ provenance
def _frames(n, grid):
    cfg = SimulatorConfig.model_validate({"grid": {"mode": grid}})
    p = FeaturePipeline(cfg, "session-xyz")
    rng = np.random.default_rng(3)
    base = rng.integers(0, 256, (240, 320, 3), dtype=np.uint8)
    out = []
    for i in range(n):
        img = np.roll(base, 3 * i, axis=1)
        out.append(p.process(img, frame_id=i, source_kind="synthetic", source_index=i, source_time_s=i / 30,
                             time_basis="synthetic_nominal_index", capture_ns=i).features)
    return out


@pytest.mark.parametrize("grid,rows", [("6x4", 6), ("4x4", 4)])
def test_feature_frame_provenance_and_first_frame_without_flow(grid, rows):
    f0, f1 = _frames(2, grid)
    r0 = classify_feature_frame(f0, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    assert r0.source == SourceIdentity(kind="feature_frame", session_id="session-xyz", frame_id=0,
                                       config_revision=f0.config_revision,
                                       continuity_generation=f0.continuity_generation, source_frame_index=0)
    assert all(p.motion is None and p.motion_norm is None and p.category is None for p in r0.patches)  # not zero
    assert all(any(x.startswith("no_flow_history") for x in p.unavailable_reasons) for p in r0.patches)
    r1 = classify_feature_frame(f1, NORM, P.EXAMPLE_COMBINED_TABLE, P.EXAMPLE_NINE_STATE_MAPPING)
    assert r1.source.frame_id == 1 and len(r1.patches) == rows * 4
    for p, fp in zip(r1.patches, f1.patches):
        assert (p.patch_id, p.row, p.col) == (fp.patch_id, fp.row, fp.col)
        assert p.edge_density == fp.edge_density and p.motion == fp.motion_raw_px  # original values carried
        assert p.valid and p.experimental is not None and p.motion_unit.startswith("px per processed-frame pair")
    # synthetic results never carry a camera-frame identity
    syn = run(4, 4, [0.1] * 16, [1.0] * 16, P.EXAMPLE_EDGE_ONLY, label="hand-made")
    assert syn.source.kind == "synthetic" and syn.source.frame_id is None and syn.source.session_id is None
    with pytest.raises(ValidationError):
        SourceIdentity(kind="synthetic", synthetic_label="x", frame_id=3)


def test_compensated_motion_unavailable_reason():
    f1 = _frames(2, "4x4")[1]  # compensation disabled by default
    norm = NormalizationConfig(motion_source="motion_comp_px")
    r = classify_feature_frame(f1, norm, P.EXAMPLE_MOTION_ONLY)
    assert all(p.category is None and any("compensated_motion_unavailable: compensation disabled" in x
                                          for x in p.unavailable_reasons) for p in r.patches)


def test_discontinuity_resets_motion_to_unavailable():
    cfg = SimulatorConfig.model_validate({"grid": {"mode": "4x4"}})
    p = FeaturePipeline(cfg, "s")
    img = np.random.default_rng(1).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    p.process(img, frame_id=0, source_kind="synthetic", source_index=0, source_time_s=0.0, capture_ns=0)
    f = p.process(img, frame_id=1, source_kind="synthetic", source_index=1, source_time_s=1 / 30, capture_ns=1,
                  generation=1, generation_reason="seek").features
    r = classify_feature_frame(f, NORM, P.EXAMPLE_COMBINED_TABLE)
    assert f.flow_interval is None and all(p.motion is None and p.category is None for p in r.patches)
    assert any("no_flow_history" in x for x in r.patches[0].unavailable_reasons)
    assert not math.isnan(r.patches[0].edge_norm)

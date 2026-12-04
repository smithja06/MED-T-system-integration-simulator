"""Phase 4A.3 regressions: unified actionability (C-04), complete trace transactions (C-05), committed diagnostics,
unavailable-feature provenance, nested configuration validation, and a public-operation property table."""
import json

import numpy as np
import pytest
from pydantic import ValidationError

from medt_sim.contracts import SimulatorConfig
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_feature_frame, classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ClassifierConfig, ExperimentalMapping, FeatureRange, LegacyMapping,
                                        MappingEntry, NormalizationConfig, PatternSpec, TactileCommand,
                                        TactileFrameResult)
from medt_sim.tactile.erm import CONTINUOUS, MAX_TIME_US, ErmArray, ErmChannel, ErmParams
from medt_sim.vision.pipeline import FeaturePipeline

NORM = P.EXAMPLE_NORMALIZATION
FULL = P.EXAMPLE_NINE_STATE_MAPPING
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
W = 9000.0
LN2 = 0.6931471805599453


def full_state(arr):
    return [c._snapshot() for c in arr.channels]


def partial(drop=("e1_m1",), unavailable=None, unmapped=None):
    return ExperimentalMapping(name="partial", intensity_duty=FULL.intensity_duty, patterns=dict(FULL.patterns),
                               entries={k: v for k, v in FULL.entries.items() if k not in drop},
                               unavailable=unavailable, unmapped=unmapped)


def classify(edge, motion, mapping, rows=4, legacy=None):
    src, inp = inputs_from_arrays(rows, 4, edge, motion, "motion_raw_px", "4a3")
    return classify_inputs(src, rows, 4, inp, NORM, P.EXAMPLE_COMBINED_TABLE, mapping, legacy)


E1M1 = (0.15, 9.0)  # -> category e1_m1
E2M2 = (0.29, 19.0)  # -> category e2_m2


def running_array(n=16, timeout=None):
    """Motors already running: pulse patterns with an armed expiry and non-zero speed and phase."""
    arr = ErmArray(n, ErmParams(command_timeout_us=timeout))
    good = TactileCommand(category="x", wire_state=8, off=False, intensity_level=4, duty=1.0, pattern="p",
                          pattern_spec=P60)
    arr.apply(0, [good] * n)
    arr.advance_to(70_000)
    return arr


# ============================================================================================ C-04
def test_c04_exact_reproduction_missing_category_no_fallback():
    r = classify([E1M1[0]] * 16, [E1M1[1]] * 16, partial())
    assert all(p.category == "e1_m1" and p.experimental is None for p in r.patches)  # diagnostic, representable
    with pytest.raises(ValueError, match=r"16 patch\(es\) without a command.*patch 0: no experimental mapping"):
        r.experimental_wire_states()
    arr = running_array()
    before = full_state(arr)
    with pytest.raises(ValueError, match="not exportable"):
        arr.apply_result(100_000, r)
    assert full_state(arr) == before  # time, speed, duty, off, pattern, phase, expiry and segments unchanged
    assert not arr.channels[0].off and arr.channels[0].omega_rpm > 0  # no running motor switched off


@pytest.mark.parametrize("positions", [(0,), (15,), (0, 7, 15), tuple(range(16))])
def test_c04_missing_commands_first_last_multiple(positions):
    edge = [E2M2[0]] * 16
    motion = [E2M2[1]] * 16
    for i in positions:
        edge[i], motion[i] = E1M1
    r = classify(edge, motion, partial())
    with pytest.raises(ValueError) as ei:
        r.experimental_wire_states()
    for i in positions[:6]:
        assert f"patch {i}:" in str(ei.value)
    arr = running_array(timeout=200_000)
    before = full_state(arr)
    with pytest.raises(ValueError):
        arr.apply_result(100_000, r)
    assert full_state(arr) == before


def test_c04_unmapped_category_with_explicit_fallback():
    fb = MappingEntry(wire_state=12, intensity_level=1, pattern="pulse_slow")  # 12 is unused by the mapping
    m = partial(unmapped=fb)
    r = classify([E1M1[0]] * 16, [E1M1[1]] * 16, m)
    states = r.experimental_wire_states()
    assert states == [12] * 16 and m.command_for_wire_state(12).categories == ("<unmapped>",)
    direct, receiver = running_array(), running_array()
    direct.apply_result(100_000, r)
    receiver.apply_wire_states(100_000, states, m)
    assert full_state(direct) == full_state(receiver) and direct.channels[0].duty == FULL.intensity_duty[1]
    with pytest.raises(ValidationError, match="ambiguous"):  # the fallback takes part in one-meaning-per-state
        partial(unmapped=MappingEntry(wire_state=8, intensity_level=0, pattern="steady"))


def test_c04_unavailable_features_with_and_without_fallback():
    edge = [None] + [E2M2[0]] * 15
    motion = [None] + [E2M2[1]] * 15
    with_fb = classify(edge, motion, FULL)  # FULL maps unavailable patches to an explicit off (wire 15)
    assert with_fb.experimental_wire_states()[0] == 15 and with_fb.patches[0].experimental.off
    arr = running_array()
    arr.apply_result(100_000, with_fb)
    assert arr.channels[0].off and not arr.channels[1].off  # an EXPLICIT, exportable off, not an implicit one
    without = classify(edge, motion, partial(drop=()))
    with pytest.raises(ValueError, match="patch 0: .*no unavailable command"):
        without.experimental_wire_states()
    arr2 = running_array()
    before = full_state(arr2)
    with pytest.raises(ValueError):
        arr2.apply_result(100_000, without)
    assert full_state(arr2) == before


@pytest.mark.parametrize("rows", [4, 6])
def test_c04_complete_batches_direct_equals_receiver(rows):
    rng = np.random.default_rng(rows)
    n = rows * 4
    r = classify(list(rng.uniform(0, 0.3, n)), list(rng.uniform(0, 20, n)), FULL, rows=rows)
    direct, receiver = ErmArray(n, ErmParams()), ErmArray(n, ErmParams())
    direct.apply_result(0, r)
    receiver.apply_wire_states(0, r.experimental_wire_states(), FULL)
    assert full_state(direct) == full_state(receiver)


def test_c04_direct_equals_receiver_across_refresh_expiry_and_rearm():
    params = ErmParams(command_timeout_us=120_000)
    direct, receiver = ErmArray(16, params), ErmArray(16, params)
    rng = np.random.default_rng(3)
    results = [classify(list(rng.uniform(0, 0.3, 16)), list(rng.uniform(0, 20, 16)), FULL) for _ in range(3)]
    # refresh at 50 ms (before expiry), expiry at 170 ms, re-arm at 300 ms, refresh again at 350 ms
    for t, r in ((0, results[0]), (50_000, results[0]), (300_000, results[1]), (350_000, results[2])):
        direct.apply_result(t, r)
        receiver.apply_wire_states(t, r.experimental_wire_states(), FULL)
        assert full_state(direct) == full_state(receiver)
    for t in (400_000, 470_000, 600_000):
        direct.advance_to(t)
        receiver.advance_to(t)
        assert full_state(direct) == full_state(receiver)


def test_c04_identity_and_snapshot_validation_before_mutation():
    r = classify([E2M2[0]] * 16, [E2M2[1]] * 16, FULL)
    d = json.loads(r.model_dump_json())
    d["mapping_id"] = "0" * 16
    broken = TactileFrameResult.model_construct(**{**dict(r), "mapping_id": "0" * 16})
    arr = running_array()
    before = full_state(arr)
    with pytest.raises(ValidationError):
        TactileFrameResult.model_validate(d)
    with pytest.raises(ValidationError):
        arr.apply_result(100_000, broken)
    assert full_state(arr) == before


# ============================================================================================ C-05
def active(n=2, pattern=P60):
    arr = ErmArray(n, ErmParams())
    for c in arr.channels:
        c.command(0, 1.0, pattern)
    return arr


def test_c05_exact_reproduction():
    arr = active()
    before = full_state(arr)
    with pytest.raises(ValueError, match="non-decreasing"):
        arr.trace([50_000, 40_000])
    assert full_state(arr) == before and arr.channels[0].t_us == 0 and arr.channels[0].omega_rpm == 0.0


@pytest.mark.parametrize("times,exc", [
    ([10_000, 20_000, 15_000], ValueError),  # invalid final timestamp
    ([-1, 10_000], ValueError),  # negative
    ([10_000, 20_000.5], TypeError),  # fractional
    ([True, 10_000], TypeError),  # boolean
    ([10_000, MAX_TIME_US + 1], ValueError),  # beyond the domain
    ((t for t in (10_000, 20_000)), TypeError),  # not a finite sequence
    ("10000", TypeError),
])
def test_c05_invalid_sequences_rejected_before_mutation(times, exc):
    arr = active()
    arr.advance_to(5_000)
    before = full_state(arr)
    with pytest.raises(exc):
        arr.trace(times)
    assert full_state(arr) == before


def test_c05_first_timestamp_earlier_than_a_channel():
    arr = active(3)
    arr.channels[1].advance_to(30_000)
    before = full_state(arr)
    with pytest.raises(ValueError, match=r"channel\(s\) \[1\]"):
        arr.trace([20_000, 40_000])
    assert full_state(arr) == before


def test_c05_too_many_points_and_empty_trace():
    arr = active()
    before = full_state(arr)
    with pytest.raises(ValueError, match="MAX_TRACE_POINTS"):
        arr.trace(range(0, 10 * (ErmArray.MAX_TRACE_POINTS + 1), 10))
    assert arr.trace([]) == [] and full_state(arr) == before


def test_c05_repeated_timestamps_policy():
    arr = active()
    snaps = arr.trace([10_000, 10_000, 20_000, 20_000])
    assert [s[0]["t_us"] for s in snaps] == [10_000, 10_000, 20_000, 20_000]
    assert snaps[0] == snaps[1] and snaps[2] == snaps[3]  # a repeated time is a zero-length step


def test_c05_valid_multistep_trace_matches_independent_values():
    params = ErmParams(tau_up_s=0.05 / LN2, tau_down_s=0.1 / LN2)
    arr = ErmArray(2, params)
    arr.channels[0].command(0, 1.0, CONTINUOUS)
    arr.channels[1].command(0, 0.5, CONTINUOUS)
    snaps = arr.trace([50_000, 100_000, 150_000])
    expected = [(W / 2, W / 4), (W * 3 / 4, W * 3 / 8), (W * 7 / 8, W * 7 / 16)]  # half-lives, by hand
    for snap, (w0, w1) in zip(snaps, expected):
        assert snap[0]["omega_rpm"] == pytest.approx(w0, rel=1e-9) and snap[1]["omega_rpm"] == pytest.approx(w1, rel=1e-9)
    assert arr.channels[0].t_us == 150_000  # a successful trace leaves the array at the final time


def test_c05_historical_snapshots_unchanged_after_later_advancement():
    arr = active()
    snaps = arr.trace([10_000, 30_000])
    frozen = json.dumps(snaps)
    arr.advance_to(500_000)
    arr.trace([600_000])
    assert json.dumps(snaps) == frozen


def _trace_bound(times, pattern=P60, n=2):
    arr = active(n, pattern)
    return arr, arr.work_bound(times[0]) + n * sum(
        __import__("medt_sim.tactile.erm", fromlist=["segments_bound"]).segments_bound(pattern, b - a)
        for a, b in zip(times, times[1:]))


def test_c05_total_work_budget_cannot_be_split():
    times = list(range(20_000, 2_000_001, 20_000))  # 100 small steps
    arr, total = _trace_bound(times)
    per_step = max(arr.work_bound(times[0]), 2 * 4)
    assert per_step < total  # every single step fits a small cap ...
    before = full_state(arr)
    with pytest.raises(ValueError, match="in total"):
        arr.trace(times, max_segments=per_step)  # ... but the whole trace does not: the budget is per operation
    assert full_state(arr) == before
    arr2, total2 = _trace_bound(times)
    with pytest.raises(ValueError):
        arr2.trace(times, max_segments=total2 - 1)  # one below the exact bound
    arr3, total3 = _trace_bound(times)
    used = sum(c.segments for c in arr3.channels)
    arr3.trace(times, max_segments=total3)  # exactly the bound: accepted
    assert sum(c.segments for c in arr3.channels) - used <= total3  # and it really is an upper bound


def test_c05_injected_failure_after_earlier_steps_rolls_back_and_preserves_future(monkeypatch):
    arr, control = active(3), active(3)
    arr.advance_to(15_000)
    control.advance_to(15_000)
    before = full_state(arr)
    calls = {"n": 0}
    real = ErmChannel._advance  # Phase 4A.4: the array runs the channels' private execution path

    def flaky(self, t):
        calls["n"] += 1
        if calls["n"] == 5:  # channels 0-2 at the first time, then channel 0 at the second: fail on channel 1
            raise RuntimeError("injected mid-trace failure")
        return real(self, t)

    monkeypatch.setattr(ErmChannel, "_advance", flaky)
    with pytest.raises(RuntimeError, match="injected"):
        arr.trace([40_000, 80_000, 120_000])
    monkeypatch.setattr(ErmChannel, "_advance", real)
    assert full_state(arr) == before  # every channel, including committed segments, restored
    for t in (90_000, 200_000, 333_333):  # future trajectory equals an untouched control array
        arr.advance_to(t)
        control.advance_to(t)
        assert full_state(arr) == full_state(control)


# ============================================================================================ diagnostics
def test_diagnostic_segments_are_committed_work_only(monkeypatch):
    arr, control = active(3, PatternSpec(kind="pulse", on_ms=10, off_ms=10)), active(3, PatternSpec(kind="pulse", on_ms=10, off_ms=10))
    with pytest.raises(ValueError):
        arr.advance_to(100_000, max_segments=1)  # preflight rejection
    assert [c.segments for c in arr.channels] == [0, 0, 0]
    real = arr.channels[2]._advance  # Phase 4A.4: the array runs the channels' private execution path
    monkeypatch.setattr(arr.channels[2], "_advance", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x")))
    with pytest.raises(RuntimeError):
        arr.advance_to(100_000)  # unexpected failure after channels 0 and 1 computed segments
    monkeypatch.setattr(arr.channels[2], "_advance", real)
    assert [c.segments for c in arr.channels] == [0, 0, 0]
    with pytest.raises(ValueError):
        arr.trace([50_000, 40_000])  # failed compound operation
    assert [c.segments for c in arr.channels] == [0, 0, 0]
    arr.advance_to(100_000)  # a committed transaction
    control.advance_to(100_000)
    assert [c.segments for c in arr.channels] == [c.segments for c in control.channels] and arr.channels[0].segments > 0


# ============================================================================================ provenance
def _frames():
    p = FeaturePipeline(SimulatorConfig.model_validate({"grid": {"mode": "4x4"}}), "sess")
    img = np.random.default_rng(3).integers(0, 256, (240, 320, 3), dtype=np.uint8)
    return [p.process(np.roll(img, 3 * i, axis=1), frame_id=i, source_kind="synthetic", source_index=i,
                      source_time_s=i / 30, capture_ns=i).features for i in range(2)]


def test_provenance_survives_round_trips():
    f0 = _frames()[0]
    r = classify_feature_frame(f0, NORM, P.EXAMPLE_EDGE_ONLY, FULL)  # first frame: no flow history
    back = TactileFrameResult.model_validate_json(r.model_dump_json())
    assert back == r and back.patches[0].motion_unavailable.startswith("no_flow_history")
    assert back.patches[0].unavailable_reasons[0].startswith("no_flow_history")
    nan = classify([float("nan")] + [0.1] * 15, [1.0] * 16, FULL)  # invalid (non-finite) measurement
    p0 = TactileFrameResult.model_validate_json(nan.model_dump_json()).patches[0]
    assert p0.edge_density is None and p0.edge_unavailable is None and "edge_non_finite" in p0.unavailable_reasons
    oob = classify([1.5] + [0.1] * 15, [1.0] * 16, FULL)  # out-of-domain measurement keeps its raw value
    assert "edge_out_of_domain" in TactileFrameResult.model_validate_json(oob.model_dump_json()).patches[0].unavailable_reasons


@pytest.mark.parametrize("tamper", ["erase", "reorder", "invent", "drop_source", "source_with_value", "blank_source"])
def test_provenance_tampering_rejected(tamper):
    r = classify([0.1] * 16, [None] + [1.0] * 15, FULL, legacy=P.EXAMPLE_LEGACY_TABLE)
    d = json.loads(r.model_dump_json())
    p = d["patches"][0]
    assert len(p["unavailable_reasons"]) >= 2
    if tamper == "erase":
        p["unavailable_reasons"] = []
    elif tamper == "reorder":
        p["unavailable_reasons"] = list(reversed(p["unavailable_reasons"]))
    elif tamper == "invent":
        p["unavailable_reasons"].append("edge_unavailable")
    elif tamper == "drop_source":
        p["motion_unavailable"] = None
    elif tamper == "source_with_value":
        d["patches"][1]["edge_unavailable"] = "edge_unavailable"
    else:
        p["motion_unavailable"] = "  "
    with pytest.raises(ValidationError):
        TactileFrameResult.model_validate(d)


# ============================================================================================ nested configuration
@pytest.mark.parametrize("name", ["mapping entry", "pattern", "unavailable entry", "legacy entry", "table",
                                  "thresholds", "normalization range"])
def test_nested_invalid_entries_rejected_in_copy_construction_and_deserialization(name):
    bad_entry = MappingEntry.model_construct(wire_state=99, off=False, intensity_level=0, pattern="steady")
    bad_pattern = PatternSpec.model_construct(kind="pulse", on_ms=0, off_ms=60)
    cases = {
        "mapping entry": (FULL, {"entries": {**FULL.entries, "e1_m1": bad_entry}}),
        "pattern": (FULL, {"patterns": {**FULL.patterns, "steady": bad_pattern}}),
        "unavailable entry": (FULL, {"unavailable": bad_entry}),
        "legacy entry": (P.EXAMPLE_LEGACY_TABLE, {"entries": {**P.EXAMPLE_LEGACY_TABLE.entries, "e0_m0": 15}}),
        "table": (P.EXAMPLE_COMBINED_TABLE, {"table": (("a", "b"),)}),
        "thresholds": (P.EXAMPLE_COMBINED_TABLE, {"edge_thresholds": (0.7, 0.3)}),
        "normalization range": (NORM, {"edge": FeatureRange.model_construct(lo=1.0, hi=0.0, clip=True)}),
    }
    cfg, upd = cases[name]
    with pytest.raises(ValidationError):
        cfg.model_copy(update=upd)  # validated copy
    with pytest.raises(ValidationError):
        type(cfg)(**{**dict(cfg), **upd})  # construction with a nested unvalidated instance
    d = json.loads(cfg.model_dump_json())
    d.update({k: (json.loads(json.dumps({"x": v}, default=lambda o: dict(o)))["x"]) for k, v in upd.items()})
    with pytest.raises(ValidationError):
        type(cfg).model_validate(d)  # deserialization


def test_nested_validation_preserves_identity_rules():
    assert FULL.model_copy().config_id() == FULL.config_id()
    reordered = ExperimentalMapping(name=FULL.name, intensity_duty=FULL.intensity_duty,
                                    patterns=dict(reversed(list(FULL.patterns.items()))),
                                    entries=dict(reversed(list(FULL.entries.items()))), unavailable=FULL.unavailable)
    assert reordered.config_id() == FULL.config_id()
    assert P.EXAMPLE_COMBINED_TABLE.model_copy(update={"revision": 3}).config_id() == P.EXAMPLE_COMBINED_TABLE.config_id()
    assert NormalizationConfig(edge=FeatureRange(lo=-0.0, hi=0.3)).config_id() == NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3)).config_id()
    assert type(FULL).model_validate_json(FULL.model_dump_json()) == FULL


# ============================================================================================ property table
def _ops():
    nonexport = classify([E1M1[0]] * 16, [E1M1[1]] * 16, partial())
    good = classify([E2M2[0]] * 16, [E2M2[1]] * 16, FULL)
    bad_cmd = TactileCommand.model_construct(category="b", wire_state=2, off=False, intensity_level=0, duty=1.0,
                                             pattern="s", pattern_spec=None)
    return {
        "advance_to earlier": (lambda a: a.advance_to(10_000), lambda a: a.advance_to(200_000)),
        "advance_to over budget": (lambda a: a.advance_to(10_000_000, max_segments=5), lambda a: a.advance_to(200_000)),
        "apply invalid last command": (lambda a: a.apply(200_000, [None] * 15 + [bad_cmd]),
                                       lambda a: a.apply(200_000, [None] * 16)),
        "apply_wire_states unmapped": (lambda a: a.apply_wire_states(200_000, [8] * 15 + [12], FULL),
                                       lambda a: a.apply_wire_states(200_000, [8] * 16, FULL)),
        "apply_result non-exportable": (lambda a: a.apply_result(200_000, nonexport), lambda a: a.apply_result(200_000, good)),
        "trace decreasing": (lambda a: a.trace([200_000, 150_000]), lambda a: a.trace([200_000, 250_000])),
    }


@pytest.mark.parametrize("name", list(_ops()))
def test_property_rejected_public_operations_leave_committed_state_and_future_unchanged(name):
    bad, ok = _ops()[name]
    arr, control = running_array(timeout=300_000), running_array(timeout=300_000)
    arr.advance_to(100_000)
    control.advance_to(100_000)
    before = full_state(arr)
    with pytest.raises((ValueError, TypeError, ValidationError)):
        bad(arr)
    assert full_state(arr) == before == full_state(control)
    ok(arr)  # the valid variant commits
    ok(control)
    assert full_state(arr) == full_state(control) != before

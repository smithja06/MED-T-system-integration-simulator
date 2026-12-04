"""Phase 4A.2 regressions: result/receiver command integrity (A), motor-array atomicity (B) and related contract
gaps (signed zero, stale identities, PatchInput copies, segment caps)."""
import json
import math

import numpy as np
import pytest
from pydantic import ValidationError

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ClassifierConfig, ExperimentalMapping, FeatureRange, MappingEntry,
                                        NormalizationConfig, PatchInput, PatternSpec, TactileCommand,
                                        TactileFrameResult, WireCommand)
from medt_sim.tactile.erm import CONTINUOUS, MAX_TIME_US, ErmArray, ErmChannel, ErmParams

NORM = P.EXAMPLE_NORMALIZATION
MAP = P.EXAMPLE_NINE_STATE_MAPPING
STEADY = PatternSpec(kind="continuous")
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
W = 9000.0
LN2 = 0.6931471805599453


def result(rows=4, seed=5, mapping=MAP, legacy=P.EXAMPLE_LEGACY_TABLE, clf=P.EXAMPLE_COMBINED_TABLE):
    rng = np.random.default_rng(seed)
    n = rows * 4
    src, inp = inputs_from_arrays(rows, 4, list(rng.uniform(0, 0.3, n)), list(rng.uniform(0, 20, n)),
                                  "motion_raw_px", "4a2")
    return classify_inputs(src, rows, 4, inp, NORM, clf, mapping, legacy if rows == 4 else None)


def dumped(r):
    return json.loads(r.model_dump_json())


def state(arr):
    return [c._snapshot() for c in arr.channels]


def active_patch(d):
    return next(i for i, x in enumerate(d["patches"]) if x["experimental"] and not x["experimental"]["off"])


# ============================================================================================ A: command integrity
@pytest.mark.parametrize("field,value", [("duty", 0.05), ("intensity_level", 0), ("off", True),
                                         ("pattern_spec", {"kind": "pulse", "on_ms": 7, "off_ms": 7})])
def test_a_contradictory_state_command_pair_rejected_on_deserialization(field, value):
    d = dumped(result())
    i = active_patch(d)
    cmd = d["patches"][i]["experimental"]
    cmd[field] = value
    if field == "off":
        cmd.update(duty=0.0, pattern=None, pattern_spec=None, intensity_level=None)
    with pytest.raises(ValidationError, match="canonical command|off command"):
        TactileFrameResult.model_validate(d)


def test_a_two_contradictory_commands_on_one_state_and_mapping_id():
    d = dumped(result(rows=6, seed=9))
    by_state = {}
    for i, p in enumerate(d["patches"]):
        if p["experimental"] and not p["experimental"]["off"]:
            by_state.setdefault(p["experimental"]["wire_state"], []).append(i)
    state_, idx = next((s, ix) for s, ix in by_state.items() if len(ix) >= 2)
    d["patches"][idx[1]]["experimental"]["duty"] = 0.123  # same state, same mapping id, different motor command
    with pytest.raises(ValidationError, match="canonical command"):
        TactileFrameResult.model_validate(d)


def test_a_wire_state_swapped_to_another_mapped_state_rejected():
    d = dumped(result())
    i = active_patch(d)
    cmd = d["patches"][i]["experimental"]
    other = next(s for s in range(1, 9) if s != cmd["wire_state"])  # active states 1..8 are mapped (0 is not)
    wc = MAP.command_for_wire_state(other)  # a self-consistent command, but for the wrong state of this category
    cmd.update(wire_state=other, duty=wc.duty, intensity_level=wc.intensity_level,
               pattern_spec=wc.pattern_spec.model_dump())
    with pytest.raises(ValidationError, match="canonical command"):
        TactileFrameResult.model_validate(d)


def test_a_mapping_identity_removal_and_substitution_rejected():
    r = result()
    other = MAP.model_copy(update={"intensity_duty": (0.1, 0.3, 0.5, 0.7, 0.9)})
    cases = {
        "id removed": lambda d: d.update(mapping_id=None),
        "snapshot removed": lambda d: d.update(mapping=None, mapping_id=None, mapping_name=None, mapping_label=None),
        "id substituted": lambda d: d.update(mapping_id=other.config_id()),
        "snapshot substituted": lambda d: d.update(mapping=json.loads(other.model_dump_json()),
                                                   mapping_id=other.config_id()),
        "classifier id stale": lambda d: d.update(classifier_id="0" * 16),
        "classifier revision stale": lambda d: d.update(classifier_revision=7),
        "legacy id substituted": lambda d: d.update(legacy_mapping_id="0" * 16),
        "legacy snapshot removed": lambda d: d.update(legacy_mapping=None),
        "name substituted": lambda d: d.update(mapping_name="impostor"),
    }
    for name, mutate in cases.items():
        d = dumped(r)
        mutate(d)
        with pytest.raises(ValidationError):
            TactileFrameResult.model_validate(d)


def test_a_result_without_mapping_is_not_actionable_or_exportable():
    r = result(mapping=None)
    assert all(p.experimental is None for p in r.patches)
    with pytest.raises(ValueError, match="mapping context"):
        r.experimental_wire_states()
    arr = ErmArray(16, ErmParams())
    before = state(arr)
    with pytest.raises(ValueError, match="mapping context"):
        arr.apply_result(0, r)
    assert state(arr) == before


@pytest.mark.parametrize("rows", [4, 6])
def test_a_direct_application_equals_receiver_decoding(rows):
    r = result(rows=rows, seed=13)
    n = rows * 4
    direct, receiver = ErmArray(n, ErmParams()), ErmArray(n, ErmParams())
    direct.apply_result(10_000, r)
    receiver.apply_wire_states(10_000, r.experimental_wire_states(), MAP)
    assert state(direct) == state(receiver)
    for t in (60_000, 250_000, 1_000_000):
        direct.advance_to(t)
        receiver.advance_to(t)
        assert state(direct) == state(receiver)
    assert len(r.patches) == n and [p.patch_id for p in r.patches] == list(range(n))


def test_a_valid_json_round_trip_and_identities():
    for rows in (4, 6):
        r = result(rows=rows)
        back = TactileFrameResult.model_validate_json(r.model_dump_json())
        assert back == r and back.mapping_id == MAP.config_id() and back.classifier.config_id() == r.classifier_id
        assert back.experimental_wire_states() == r.experimental_wire_states()
    assert result().legacy_wire_states() == TactileFrameResult.model_validate_json(result().model_dump_json()).legacy_wire_states()


def test_a_equivalent_aliases_remain_valid():
    m = ExperimentalMapping(name="alias", intensity_duty=(0.5, 1.0), patterns={"p": P60, "same": P60.model_copy()},
                            entries={**{f"e{e}_m{m_}": MappingEntry(wire_state=3, intensity_level=1, pattern="p")
                                        for e in range(3) for m_ in range(3) if (e + m_) % 2 == 0},
                                     **{f"e{e}_m{m_}": MappingEntry(wire_state=3, intensity_level=1, pattern="same")
                                        for e in range(3) for m_ in range(3) if (e + m_) % 2 == 1}})
    r = result(mapping=m)
    assert set(r.experimental_wire_states()) == {3}
    back = TactileFrameResult.model_validate_json(r.model_dump_json())
    direct, receiver = ErmArray(16, ErmParams()), ErmArray(16, ErmParams())
    direct.apply_result(0, back)
    receiver.apply_wire_states(0, back.experimental_wire_states(), m)
    assert state(direct) == state(receiver)


def test_a_legacy_export_restrictions():
    d = dumped(result())
    d["patches"][0]["legacy_state"] = next(s for s in (0, 1, 2, 4, 5, 6, 8, 9, 10) if s != d["patches"][0]["legacy_state"])
    with pytest.raises(ValidationError, match="legacy"):
        TactileFrameResult.model_validate(d)  # a VALID legacy state that the mapping does not derive
    with pytest.raises(ValueError, match="mapping context"):
        result(legacy=None).legacy_wire_states()
    with pytest.raises(ValueError, match="4x4"):
        result(rows=6).legacy_wire_states()
    states = result().legacy_wire_states()
    assert len(states) == 16 and set(states) <= {0, 1, 2, 4, 5, 6, 8, 9, 10}


def test_a_experimental_state_restrictions():
    d = dumped(result())
    i = active_patch(d)
    d["patches"][i]["experimental"]["wire_state"] = 12  # unmapped by MAP
    with pytest.raises(ValidationError):
        TactileFrameResult.model_validate(d)
    with pytest.raises(ValueError, match="not mapped"):
        ErmArray(16, ErmParams()).apply_wire_states(0, [12] * 16, MAP)


def test_a_rejection_happens_before_any_motor_mutation():
    good = result()
    i = next(k for k, p in enumerate(good.patches) if p.experimental and not p.experimental.off)
    bad_cmd = good.patches[i].experimental.model_construct(**{**dict(good.patches[i].experimental), "duty": 0.0123})
    bad_patch = good.patches[i].model_construct(**{**dict(good.patches[i]), "experimental": bad_cmd})
    patches = list(good.patches)
    patches[i] = bad_patch
    broken = TactileFrameResult.model_construct(**{**dict(good), "patches": tuple(patches)})
    arr = ErmArray(16, ErmParams())
    arr.apply(0, [None] * 16)
    arr.advance_to(5_000)
    before = state(arr)
    with pytest.raises(ValidationError):
        arr.apply_result(10_000, broken)
    assert state(arr) == before
    with pytest.raises(ValidationError):
        broken.experimental_wire_states()


# ============================================================================================ B: atomicity
def test_b_desynchronised_target_earlier_than_one_channel():
    arr = ErmArray(4, ErmParams())
    arr.channels[2].command(0, 1.0, P60)
    arr.channels[2].advance_to(100_000)
    before = state(arr)
    with pytest.raises(ValueError, match=r"channel\(s\) \[2\]"):
        arr.advance_to(50_000)
    assert state(arr) == before
    with pytest.raises(ValueError):
        arr.apply(50_000, [None] * 4)
    assert state(arr) == before


def test_b_desynchronised_valid_target_matches_independent_channels():
    params = ErmParams(tau_up_s=0.05 / LN2, tau_down_s=0.1 / LN2)
    arr = ErmArray(3, params)
    refs = [ErmChannel(params) for _ in range(3)]
    for c in (arr.channels[0], refs[0]):
        c.command(0, 1.0, CONTINUOUS)
    for c in (arr.channels[1], refs[1]):
        c.command(0, 0.5, P60)
        c.advance_to(30_000)
    arr.advance_to(100_000)
    for r in refs:
        r.advance_to(100_000)
    assert [c.t_us for c in arr.channels] == [100_000] * 3
    assert state(arr) == [r._snapshot() for r in refs]
    assert arr.channels[0].omega_rpm == pytest.approx(W * 0.75, rel=1e-9)  # two half-lives towards W


def test_b_exact_conservative_work_bound():
    def fresh():
        a = ErmArray(24, ErmParams())
        for i, c in enumerate(a.channels):
            c.command(0, 1.0, PatternSpec(kind="pulse", on_ms=1 + i % 3, off_ms=2))
        return a
    t = 123_457
    arr = fresh()
    bound = arr.work_bound(t)
    used0 = sum(c.segments for c in arr.channels)
    arr.advance_to(t, max_segments=bound)  # exactly the bound: accepted
    assert sum(c.segments for c in arr.channels) - used0 <= bound  # the bound really is conservative
    short = fresh()
    before = state(short)
    with pytest.raises(ValueError, match="pattern segments"):
        short.advance_to(t, max_segments=bound - 1)  # one below: rejected up front
    assert state(short) == before


@pytest.mark.parametrize("cap,exc", [(0, ValueError), (-1, ValueError), (True, TypeError), (2.5, TypeError),
                                     ("10", TypeError), (float("inf"), TypeError), (float("nan"), TypeError)])
def test_b_invalid_segment_caps(cap, exc):
    arr = ErmArray(2, ErmParams())
    before = state(arr)
    for op in (lambda: arr.advance_to(1000, max_segments=cap), lambda: arr.apply(1000, [None, None], max_segments=cap),
               lambda: arr.channels[0].advance_to(1000, max_segments=cap)):
        with pytest.raises(exc):
            op()
    assert state(arr) == before


def _bad_commands():
    good = TactileCommand(category="a", wire_state=1, off=False, intensity_level=0, duty=1.0, pattern="s",
                          pattern_spec=STEADY)
    return good, {
        "missing pattern": TactileCommand.model_construct(category="b", wire_state=2, off=False, intensity_level=0,
                                                          duty=1.0, pattern="s", pattern_spec=None),
        "missing pattern reference": TactileCommand.model_construct(category="b", wire_state=2, off=False,
                                                                    intensity_level=0, duty=1.0, pattern=None,
                                                                    pattern_spec=None),
        "non-finite duty": TactileCommand.model_construct(category="b", wire_state=2, off=False, intensity_level=0,
                                                          duty=float("nan"), pattern="s", pattern_spec=STEADY),
        "wire command without pattern": WireCommand.model_construct(mapping_id="x", wire_state=2, off=False,
                                                                    intensity_level=0, duty=1.0, pattern_spec=None,
                                                                    categories=("b",)),
        "not a command": {"duty": 1.0},
    }


@pytest.mark.parametrize("position", [0, 2, 4])
def test_b_invalid_command_on_first_middle_last_channel(position):
    good, bads = _bad_commands()
    for name, bad in bads.items():
        arr = ErmArray(5, ErmParams())
        arr.apply(0, [good] * 5)
        arr.advance_to(20_000)
        before = state(arr)
        cmds = [good] * 5
        cmds[position] = bad
        with pytest.raises((ValidationError, TypeError, ValueError)):
            arr.apply(30_000, cmds)
        assert state(arr) == before, name


def test_b_invalid_channel_mappings():
    arr = ErmArray(16, ErmParams())
    before = state(arr)
    for op in (lambda: arr.apply(0, [None] * 15), lambda: arr.apply(0, [None] * 17), lambda: arr.apply(0, "x" * 16),
               lambda: arr.apply_wire_states(0, [0] * 15, MAP), lambda: arr.apply_wire_states(0, [0] * 16, None),
               lambda: arr.apply_result(0, result(rows=6)),
               lambda: arr.apply_wire_states(0, [0] * 15 + [12], MAP)):  # unmapped state on the LAST channel
        with pytest.raises((ValueError, TypeError)):
            op()
        assert state(arr) == before


def test_b_time_range_validation():
    arr = ErmArray(2, ErmParams())
    for t in (-1, MAX_TIME_US + 1):
        with pytest.raises(ValueError):
            arr.advance_to(t)
    arr.advance_to(MAX_TIME_US)
    assert all(c.t_us == MAX_TIME_US and math.isfinite(c.omega_rpm) for c in arr.channels)


def test_b_unexpected_failure_mid_execution_rolls_back_every_channel(monkeypatch):
    good, _ = _bad_commands()
    arr = ErmArray(4, ErmParams())
    arr.apply(0, [good] * 4)
    arr.advance_to(40_000)
    before = state(arr)
    real = arr.channels[2]._command  # Phase 4A.4: the array runs the channels' private execution path

    def boom(*a, **k):
        raise RuntimeError("injected failure after channels 0 and 1 were applied")

    monkeypatch.setattr(arr.channels[2], "_command", boom)
    with pytest.raises(RuntimeError, match="injected"):
        arr.apply(90_000, [None] * 4)
    assert state(arr) == before  # channels 0 and 1 were restored
    monkeypatch.setattr(arr.channels[2], "_command", real)


def test_b_successful_operations_update_every_channel():
    arr = ErmArray(24, ErmParams(tau_up_s=0.05 / LN2))
    r = result(rows=6, seed=21)
    arr.apply_result(0, r)
    arr.advance_to(50_000)
    for p, c in zip(r.patches, arr.channels):
        wc = MAP.command_for_wire_state(p.experimental.wire_state)
        assert c.t_us == 50_000 and c.duty == wc.duty and c.off == wc.off
        if not wc.off and wc.pattern_spec.kind == "continuous":
            assert c.omega_rpm == pytest.approx(wc.duty * W / 2, rel=1e-9)  # one half-life, analytic


# ============================================================================================ related gaps
def test_signed_zero_configuration_identity():
    a = NormalizationConfig(edge=FeatureRange(lo=0.0, hi=0.3))
    b = NormalizationConfig(edge=FeatureRange(lo=-0.0, hi=0.3))
    assert a.config_id() == b.config_id()
    c1 = ClassifierConfig(strategy="edge_only", edge_thresholds=(0.0, 0.5), level_categories=("a", "b", "c"))
    c2 = ClassifierConfig(strategy="edge_only", edge_thresholds=(-0.0, 0.5), level_categories=("a", "b", "c"))
    assert c1.config_id() == c2.config_id()
    m1 = MAP.model_copy(update={"intensity_duty": (0.0, 0.4, 0.6, 0.8, 1.0)})
    m2 = MAP.model_copy(update={"intensity_duty": (-0.0, 0.4, 0.6, 0.8, 1.0)})
    assert m1.config_id() == m2.config_id()
    assert NormalizationConfig(edge=FeatureRange(lo=1e-300, hi=0.3)).config_id() != a.config_id()  # not too loose


def test_stale_identities_in_validated_copies_rejected():
    r = result()
    other_norm = NORM.model_copy(update={"motion": FeatureRange(lo=0.0, hi=40.0)})
    with pytest.raises(ValidationError, match="stale"):
        r.model_copy(update={"normalization": other_norm})
    with pytest.raises(ValidationError):
        r.model_copy(update={"normalization": other_norm, "normalization_id": other_norm.config_id()})  # values differ
    with pytest.raises(ValidationError):
        r.model_copy(update={"classifier": P.EXAMPLE_EDGE_ONLY})
    with pytest.raises(ValidationError):
        r.model_copy(update={"mapping": P.EXAMPLE_FIVE_LEVEL_OFF_INCLUDED})
    assert r.model_copy() == r  # a copy with no change stays valid and identical


def test_patchinput_copies_cannot_contradict_availability():
    p = PatchInput(grid_rows=4, grid_cols=4, patch_id=0, row=0, col=0, edge_density=0.1, motion=1.0,
                   motion_source="motion_raw_px")
    with pytest.raises(ValidationError, match="marked unavailable"):
        p.model_copy(update={"edge_unavailable": "edge_unavailable"})
    with pytest.raises(ValidationError, match="marked available"):
        p.model_copy(update={"motion": None})
    src, inp = inputs_from_arrays(4, 4, [0.1] * 16, [1.0] * 16, "motion_raw_px", "t")
    inp[3] = PatchInput.model_construct(**{**dict(inp[3]), "edge_unavailable": "forged"})  # unvalidated
    with pytest.raises(ValidationError, match="marked unavailable"):
        classify_inputs(src, 4, 4, inp, NORM, P.EXAMPLE_COMBINED_TABLE, MAP)


# ============================================================================================ independent ERM oracle
def _oracle_rpm(t_us: int) -> "Decimal":
    """Independent 50-digit solution of the pulse example (9000 rpm, tau_up 50 ms, tau_down 100 ms, 60/60 ms pulse,
    command at t=0): piecewise exponentials evaluated with decimal arithmetic, edges every 60 ms."""
    from decimal import Decimal, getcontext
    getcontext().prec = 50
    w, t, wmax = Decimal(0), 0, Decimal(9000)
    while t < t_us:
        edge = (t // 60_000 + 1) * 60_000
        end = min(edge, t_us)
        on = (t // 60_000) % 2 == 0
        target = wmax if on else Decimal(0)
        tau = Decimal("0.05") if target > w else Decimal("0.1")
        dt = Decimal(end - t) / Decimal(1_000_000)
        w = target + (w - target) * (-(dt / tau)).exp()
        t = end
    return w


def test_erm_matches_independent_50_digit_oracle_through_the_atomic_array():
    arr = ErmArray(2, ErmParams(omega_max_rpm=9000.0, tau_up_s=0.05, tau_down_s=0.1))
    arr.apply(0, [TactileCommand(category="x", wire_state=1, off=False, intensity_level=0, duty=1.0, pattern="p",
                                 pattern_spec=P60), None])
    worst = 0.0
    for k in range(1, 103):  # 102 timestamps, deliberately not aligned with the 60 ms edges
        t = k * 9_973
        arr.advance_to(t)
        worst = max(worst, abs(arr.channels[0].omega_rpm - float(_oracle_rpm(t))))
        assert arr.channels[1].omega_rpm == 0.0
    assert worst < 1e-8

"""Phase 4A.5: strict boolean admission. Every behaviour-affecting flag (command/mapping ``off``, mapping
``off_is_intensity_level``, normalisation ``clip``, patch ``valid``) admits only True/False; nothing is coerced, and a
malformed flag can never reach a motor through any application route."""
import json
import warnings

import pytest
from pydantic import ValidationError

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import (ExperimentalMapping, FeatureRange, MappingEntry, PatchResult, PatternSpec,
                                        TactileCommand, TactileFrameResult, WireCommand)
from medt_sim.tactile.erm import CONTINUOUS, ErmArray, ErmChannel, ErmParams

FULL = P.EXAMPLE_NINE_STATE_MAPPING
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
BAD = [1, 0, 1.0, 0.0, "yes", "no", "true", "false", "1", "0", "", None, [], {}, b"1", 2]
IDS = [repr(v) for v in BAD]

pytestmark = pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")


def off_cmd(off=True):
    return dict(category="c", wire_state=15, off=off, intensity_level=None, duty=0.0, pattern=None, pattern_spec=None)


def wire_off(off=True):
    return dict(mapping_id="m", wire_state=15, off=off, intensity_level=None, duty=0.0, pattern_spec=None,
                categories=("c",))


def snap(x):
    return [c._snapshot() for c in x.channels] if isinstance(x, ErmArray) else x._snapshot()


def running_channel():
    c = ErmChannel(ErmParams(command_timeout_us=300_000))
    c.command(0, 1.0, P60)
    c.advance_to(70_000)
    return c


def running_array(n=16):
    a = ErmArray(n, ErmParams(command_timeout_us=300_000))
    a.apply(0, [FULL.command_for_wire_state(8)] * n)
    a.advance_to(70_000)
    return a


def future_equal(x, control, ops):
    for op in ops:
        op(x)
        op(control)
        assert snap(x) == snap(control)


# ============================================================================================ A: model validation
@pytest.mark.parametrize("v", BAD, ids=IDS)
def test_a_models_refuse_non_boolean_flags(v):
    for build in (lambda: TactileCommand(**off_cmd(v)), lambda: WireCommand(**wire_off(v)),
                  lambda: MappingEntry(wire_state=15, off=v),
                  lambda: FULL.model_copy(update={"off_is_intensity_level": v}),
                  lambda: FeatureRange(lo=0.0, hi=1.0, clip=v)):
        with pytest.raises(ValidationError, match="valid boolean"):
            build()


@pytest.mark.parametrize("v", BAD, ids=IDS)
def test_a_constructed_copied_and_deserialized_instances_refused(v):
    for cls, data in ((TactileCommand, off_cmd(v)), (WireCommand, wire_off(v))):
        constructed = cls.model_construct(**data)
        with pytest.raises(ValidationError):
            constructed.revalidated()
        with pytest.raises(ValidationError):
            constructed.model_copy()
        with pytest.raises(ValidationError):
            cls.model_validate(data)
        try:
            text = json.dumps(data)
        except TypeError:
            continue
        with pytest.raises(ValidationError):
            cls.model_validate_json(text)
    good = TactileCommand(**off_cmd())
    with pytest.raises(ValidationError):
        good.model_copy(update={"off": v})


def test_a_true_and_false_round_trip():
    for v in (True, False):
        fr = FeatureRange(lo=0.0, hi=1.0, clip=v)
        assert type(fr).model_validate_json(fr.model_dump_json()) == fr and fr.clip is v
    for cmd in (TactileCommand(**off_cmd(True)),
                TactileCommand(category="c", wire_state=1, off=False, intensity_level=0, duty=0.5, pattern="p",
                               pattern_spec=CONTINUOUS)):
        assert TactileCommand.model_validate_json(cmd.model_dump_json()) == cmd and cmd.model_copy() == cmd


# ============================================================================================ B: standalone channel
@pytest.mark.parametrize("v", BAD, ids=IDS)
def test_b_channel_command_and_apply_refuse_before_mutation(v):
    c, control = running_channel(), running_channel()
    before = snap(c)
    with pytest.raises(TypeError, match="off must be a bool"):
        c.command(100_000, 0.0, CONTINUOUS, off=v)
    for cmd in (TactileCommand.model_construct(**off_cmd(v)), WireCommand.model_construct(**wire_off(v))):
        with pytest.raises(ValidationError):
            c.apply(100_000, cmd)
    assert snap(c) == before
    future_equal(c, control, [lambda x: x.advance_to(120_000), lambda x: x.apply(150_000, None),
                              lambda x: x.command(200_000, 1.0, P60), lambda x: x.advance_to(400_000)])


# ============================================================================================ C: motor array
@pytest.mark.parametrize("pos", [0, 7, 15])
@pytest.mark.parametrize("v", ["yes", 1, 0.0, None], ids=repr)
def test_c_array_apply_refuses_any_malformed_channel_atomically(pos, v):
    a, control = running_array(), running_array()
    before = snap(a)
    cmds = [FULL.command_for_wire_state(4)] * 16
    cmds[pos] = TactileCommand.model_construct(**off_cmd(v))
    with pytest.raises(ValidationError):
        a.apply(100_000, cmds)
    assert snap(a) == before  # no channel applied, no channel advanced
    future_equal(a, control, [lambda x: x.apply(100_000, [FULL.command_for_wire_state(4)] * 16),
                              lambda x: x.advance_to(250_000)])


# ============================================================================================ D: classification result
def _off_result():
    src, inp = inputs_from_arrays(4, 4, [0.0] * 16, [0.0] * 16, "motion_raw_px", "4a5")  # every patch -> e0_m0 (off)
    return classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, FULL)


@pytest.mark.parametrize("v", ["yes", 1, 1.0, "true", None], ids=repr)
@pytest.mark.parametrize("which", ["first", "all"])
def test_d_result_with_malformed_nested_flag_refused(v, which):
    r = _off_result()
    assert all(p.experimental.off is True for p in r.patches)
    patches = list(r.patches)
    idx = [0] if which == "first" else range(16)
    for i in idx:
        p = patches[i]
        patches[i] = PatchResult.model_construct(**{**vars(p), "experimental": TactileCommand.model_construct(
            **{**vars(p.experimental), "off": v})})
    bad = TactileFrameResult.model_construct(**{**vars(r), "patches": tuple(patches)})
    with pytest.raises(ValidationError):
        bad.revalidated()
    with pytest.raises(ValidationError):
        TactileFrameResult.model_validate(bad.model_dump())
    with pytest.raises(ValidationError):
        bad.experimental_wire_states()
    a, control = running_array(), running_array()
    before = snap(a)
    with pytest.raises(ValidationError):
        a.apply_result(100_000, bad)
    assert snap(a) == before
    future_equal(a, control, [lambda x: x.apply_result(100_000, r), lambda x: x.advance_to(300_000)])


def test_d_patch_valid_flag_is_strict():
    r = _off_result()
    p = r.patches[0]
    bad = PatchResult.model_construct(**{**vars(p), "valid": 1})
    with pytest.raises(ValidationError, match="valid boolean"):
        bad.revalidated()


# ============================================================================================ E: receiver side
@pytest.mark.parametrize("v", ["yes", 1, 0, "false", None], ids=repr)
def test_e_mapping_with_malformed_flag_refused_on_receiver_side(v):
    entries = dict(FULL.entries)
    entries["e0_m0"] = MappingEntry.model_construct(wire_state=15, off=v, intensity_level=None, pattern=None)
    bad = ExperimentalMapping.model_construct(**{**vars(FULL), "entries": entries})
    with pytest.raises(ValidationError):
        bad.revalidated()
    with pytest.raises(ValidationError):
        ExperimentalMapping.model_validate({**FULL.model_dump(), "entries": {
            **{k: e.model_dump() for k, e in FULL.entries.items()}, "e0_m0": {"wire_state": 15, "off": v}}})
    flag = ExperimentalMapping.model_construct(**{**vars(FULL), "off_is_intensity_level": v})
    for m in (bad, flag):
        a, control = running_array(), running_array()
        before = snap(a)
        with pytest.raises(ValidationError):
            a.apply_wire_states(100_000, [15] * 16, m)
        assert snap(a) == before
        future_equal(a, control, [lambda x: x.apply_wire_states(100_000, [15] * 16, FULL),
                                  lambda x: x.advance_to(300_000)])


# ============================================================================================ F: valid semantics kept
def test_f_valid_true_and_false_commands_keep_their_semantics():
    """Explicit off, zero-duty active, pulse refresh (phase kept), pattern change, expiry and re-arm, applied through
    a standalone channel, an array and the receiver path, all identical."""
    tc = lambda off, duty=0.0, spec=None: TactileCommand(  # noqa: E731
        category="c", wire_state=1, off=off, intensity_level=None if off else 0, duty=duty,
        pattern=None if off else "p", pattern_spec=spec)
    seq = [(0, tc(False, 1.0, P60)), (50_000, tc(False, 1.0, P60)), (100_000, tc(False, 0.0, P60)),
           (150_000, tc(True)), (200_000, tc(False, 1.0, P60)), (600_000, tc(False, 1.0, CONTINUOUS))]
    ch, arr = ErmChannel(ErmParams(command_timeout_us=250_000)), ErmArray(1, ErmParams(command_timeout_us=250_000))
    phases = []
    for t, cmd in seq:
        if t == 600_000:  # before the re-arm: the previous command (t = 200 ms) has expired 250 ms later
            for x in (ch, arr):
                x.advance_to(450_000)
            assert not ch.active(450_000) and ch.target_rpm(450_000) == 0.0 and ch.off is False
        ch.apply(t, cmd)
        arr.apply(t, [cmd])
        assert ch._snapshot() == arr.channels[0]._snapshot()
        phases.append((ch.off, ch.duty, ch.pattern_t0_us, ch.command_t_us))
    assert phases[1][2] == 0  # refresh of the unchanged pulse keeps its phase
    assert phases[2][:2] == (False, 0.0)  # zero-duty active command stays active
    assert phases[3][:2] == (True, 0.0)  # explicit off
    assert phases[4][2] == 200_000  # re-activation after off starts a new cycle
    assert phases[5][2] == 600_000  # re-arm after expiry starts a new cycle
    off, on = FULL.command_for_wire_state(15), FULL.command_for_wire_state(8)
    assert off.off is True and on.off is False


RECORDED_IDS = {  # config_id() of every preset, recorded at 771a115 (before strict booleans)
    "EXAMPLE_COMBINED_TABLE": "d22c95adf24ec88a", "EXAMPLE_COMBINED_WEIGHTED": "130fb8f00d91794b",
    "EXAMPLE_EDGE_ONLY": "57e9f89139c56185", "EXAMPLE_FIVE_LEVEL_OFF_INCLUDED": "17f7c27b313d116b",
    "EXAMPLE_LEGACY_TABLE": "77d6c30f6a2d3bd3", "EXAMPLE_MOTION_ONLY": "7b684b7c8fee0f94",
    "EXAMPLE_NINE_STATE_MAPPING": "9e7696afe006f717", "EXAMPLE_NORMALIZATION": "144f47bfb138076a",
}


@pytest.mark.parametrize("name", sorted(RECORDED_IDS))
def test_f_preset_identities_unchanged(name):
    obj = getattr(P, name)
    assert obj.config_id() == RECORDED_IDS[name]
    assert type(obj).model_validate_json(obj.model_dump_json()).config_id() == RECORDED_IDS[name]


# ============================================================================================ expiry boundary (documented)
def test_expiry_beyond_the_supported_timeline_is_never_reached():
    """Expiry is the exact Python-int sum command_t + timeout. If it exceeds MAX_TIME_US the command never expires
    within the supported timeline (no wrap-around, no clamping, no error)."""
    from medt_sim.tactile.erm import MAX_TIME_US
    c = ErmChannel(ErmParams(command_timeout_us=MAX_TIME_US))
    c.command(10, 1.0, CONTINUOUS)  # expiry would be at MAX_TIME_US + 10
    assert c.command_t_us + c.p.command_timeout_us > MAX_TIME_US
    c.advance_to(MAX_TIME_US)
    assert c.active(MAX_TIME_US) and c.target_rpm(MAX_TIME_US) == 9000.0
    with pytest.raises(ValueError):
        c.advance_to(MAX_TIME_US + 1)  # the timeline itself ends at MAX_TIME_US

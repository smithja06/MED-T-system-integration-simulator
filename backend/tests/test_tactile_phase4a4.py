"""Phase 4A.4: motor configuration admission, shared command admission, finite state, standalone transactions,
trace-range bounds and complete missing-command diagnostics. Deterministic, bounded, table-driven."""
import math
import random
import re
from decimal import Decimal, getcontext

import pytest
from pydantic import ValidationError

from medt_sim.tactile import erm as E
from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import PatternSpec, TactileCommand, WireCommand
from medt_sim.tactile.erm import CONTINUOUS, MAX_TIME_US, ErmArray, ErmChannel, ErmParams, segments_bound

FULL = P.EXAMPLE_NINE_STATE_MAPPING
P60 = PatternSpec(kind="pulse", on_ms=60, off_ms=60)
P10 = PatternSpec(kind="pulse", on_ms=10, off_ms=10)
REJECT = (ValueError, TypeError)  # pydantic's ValidationError is a ValueError


def snap(x):
    return [c._snapshot() for c in x.channels] if isinstance(x, ErmArray) else x._snapshot()


def finite_sample(s, omega_max):
    for k in ("duty_command", "target_rpm", "omega_rpm", "amplitude_proxy"):
        assert isinstance(s[k], float) and math.isfinite(s[k]), (k, s[k])
    assert 0.0 <= s["omega_rpm"] <= omega_max and 0.0 <= s["target_rpm"] <= omega_max
    assert 0.0 <= s["amplitude_proxy"] <= 1.0


# ============================================================================================ A: original reproduction
@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
@pytest.mark.parametrize("ctor", ["array", "channel"])
def test_a_constructed_non_finite_params_never_become_actionable(value, ctor):
    bad = ErmParams.model_construct(omega_max_rpm=value)
    with pytest.raises(ValidationError, match="omega_max_rpm"):
        ErmArray(16, bad) if ctor == "array" else ErmChannel(bad)


def test_a_codex_exact_sequence_rejected_before_motor_state_exists():
    bad = ErmParams.model_construct(omega_max_rpm=float("inf"))
    with pytest.raises(ValidationError):
        arr = ErmArray(16, bad)
        arr.apply_wire_states(0, [4] * 16, FULL)  # never reached
        arr.advance_to(25_000)


# ============================================================================================ B: parameter matrix
BAD_PARAMS = {
    "omega_max_rpm": [float("inf"), float("-inf"), float("nan"), 0, 0.0, -1.0, -9000, 10**400, True, False, "9000",
                      None, [9000], Decimal("9000")],
    "tau_up_s": [float("inf"), float("nan"), 0, -0.05, 60.000001, 1e300, 10**400, True, "0.05", None],
    "tau_down_s": [float("inf"), float("nan"), 0, -0.1, 61, 10**400, False, "0.1", None],
    "command_timeout_us": [0, -1, MAX_TIME_US + 1, 10**400, True, 1.0, 1.5, float("inf"), float("nan"), "1000"],
}
BAD_CASES = [(f, v) for f, vs in BAD_PARAMS.items() for v in vs]


@pytest.mark.parametrize("field,value", BAD_CASES, ids=[f"{f}={v!r}"[:40] for f, v in BAD_CASES])
@pytest.mark.parametrize("route", ["validate", "construct->channel", "construct->array", "mapping->channel"])
def test_b_parameter_matrix_rejected_at_every_route(field, value, route):
    with pytest.raises(REJECT):
        if route == "validate":
            ErmParams(**{field: value})
        elif route == "construct->channel":
            ErmChannel(ErmParams.model_construct(**{field: value}))
        elif route == "construct->array":
            ErmArray(4, ErmParams.model_construct(**{field: value}))
        else:
            ErmChannel({field: value})


@pytest.mark.parametrize("bad", [None, 9000.0, "ErmParams", object(), [("omega_max_rpm", 1.0)]])
def test_b_wrong_parameter_container_types_rejected(bad):
    with pytest.raises(TypeError, match="ErmParams"):
        ErmChannel(bad)
    with pytest.raises(TypeError, match="ErmParams"):
        ErmArray(2, bad)


def test_b_extra_or_unknown_fields_rejected():
    with pytest.raises(ValidationError):
        ErmChannel({"omega_max_rpm": 9000.0, "omega_min_rpm": 0.0})
    constructed = ErmParams.model_construct()
    object.__setattr__(constructed, "__dict__", {**vars(constructed), "gain": 2.0})
    with pytest.raises(ValidationError):
        ErmChannel(constructed)


VALID_PARAMS = [
    {},
    {"omega_max_rpm": 12000, "tau_up_s": 0.01, "tau_down_s": 0.2, "command_timeout_us": 100_000},
    {"omega_max_rpm": 1e308, "tau_up_s": 60, "tau_down_s": 60, "command_timeout_us": MAX_TIME_US},
    {"omega_max_rpm": 5e-324, "tau_up_s": 5e-324, "tau_down_s": 5e-324, "command_timeout_us": 1},
    {"omega_max_rpm": 10**300},  # a large but finite integer is a valid real
]


@pytest.mark.parametrize("kw", VALID_PARAMS)
def test_b_valid_configurations_accepted_through_every_route(kw):
    ref = ErmParams(**kw)
    for p in (ref, ErmParams.model_construct(**ErmParams(**kw).model_dump()), dict(kw)):
        assert ErmChannel(p).p == ref
        assert all(c.p == ref for c in ErmArray(3, p).channels)


# ============================================================================================ ownership / immutability
def test_parameters_are_owned_frozen_and_read_only():
    src = ErmParams(omega_max_rpm=9000.0)
    ch, arr = ErmChannel(src), ErmArray(2, src)
    assert ch.p is not src and ch.p == src
    with pytest.raises(ValidationError):
        ch.p.omega_max_rpm = 1.0  # frozen
    with pytest.raises(AttributeError):
        ch.p = ErmParams(omega_max_rpm=1.0)  # no public replacement
    # even deliberate mutation of the caller's object (outside the public contract) cannot reach existing motors
    object.__setattr__(src, "omega_max_rpm", float("inf"))
    assert ch.p.omega_max_rpm == 9000.0 and arr.channels[0].p.omega_max_rpm == 9000.0
    ch.command(0, 1.0, CONTINUOUS)
    ch.advance_to(25_000)
    finite_sample(ch.sample(), 9000.0)


def test_shared_configuration_object_cannot_alter_history():
    shared = ErmParams.model_construct(omega_max_rpm=9000.0)
    a, b = ErmChannel(shared), ErmChannel(shared)
    a.command(0, 1.0, CONTINUOUS)
    a.advance_to(50_000)
    object.__setattr__(shared, "omega_max_rpm", 1.0)  # does not reach motors built earlier
    b.command(0, 1.0, CONTINUOUS)
    b.advance_to(50_000)
    assert a.omega_rpm == b.omega_rpm


def test_model_copy_of_params_is_validated():
    with pytest.raises(ValidationError):
        ErmParams().model_copy(update={"tau_up_s": 0.0})
    assert ErmParams().model_copy(update={"tau_up_s": 0.02}).tau_up_s == 0.02


# ============================================================================================ C: zero-period pulse
def _running(p=P60):
    ch = ErmChannel(ErmParams(command_timeout_us=300_000))
    ch.command(0, 0.5, p)
    ch.advance_to(10_000)
    return ch


def test_c_codex_zero_period_pulse_rejected_without_any_mutation():
    ch, control = _running(), _running()
    before = snap(ch)
    bad = PatternSpec.model_construct(kind="pulse", on_ms=0, off_ms=0)
    with pytest.raises(ValidationError, match="pulse needs"):
        ch.command(20_000, 1.0, bad)
    assert snap(ch) == before  # no time advance, drive, pattern, phase, expiry or diagnostic change
    for c in (ch, control):
        c.advance_to(30_000)
        c.command(40_000, 1.0, P10)
        c.advance_to(400_000)
    assert snap(ch) == snap(control)


# ============================================================================================ D: nested command admission
BAD_PATTERNS = {
    "constructed zero period": lambda: PatternSpec.model_construct(kind="pulse", on_ms=0, off_ms=0),
    "constructed zero off": lambda: PatternSpec.model_construct(kind="pulse", on_ms=60, off_ms=0),
    "constructed negative": lambda: PatternSpec.model_construct(kind="pulse", on_ms=-60, off_ms=60),
    "constructed bool timing": lambda: PatternSpec.model_construct(kind="pulse", on_ms=True, off_ms=True),
    "constructed float timing": lambda: PatternSpec.model_construct(kind="pulse", on_ms=60.5, off_ms=60),
    "constructed huge timing": lambda: PatternSpec.model_construct(kind="pulse", on_ms=10**400, off_ms=60),
    "constructed unknown kind": lambda: PatternSpec.model_construct(kind="sawtooth"),
    "constructed missing kind": lambda: PatternSpec.model_construct(on_ms=60, off_ms=60),
    "constructed continuous with timing": lambda: PatternSpec.model_construct(kind="continuous", on_ms=60, off_ms=60),
    "None": lambda: None,
}


def test_d_plain_mapping_is_not_a_pattern_for_direct_entry_points():
    with pytest.raises(TypeError, match="PatternSpec"):
        _running().command(20_000, 1.0, {"kind": "continuous"})
    with pytest.raises(TypeError, match="PatternSpec"):
        segments_bound({"kind": "pulse", "on_ms": 0, "off_ms": 0}, 1000)


@pytest.mark.parametrize("name", list(BAD_PATTERNS))
def test_d_bad_patterns_rejected_identically_by_channel_and_array(name):
    pat = BAD_PATTERNS[name]()
    ch, arr = _running(), ErmArray(2, ErmParams())
    arr.apply(0, [None, None])
    before_ch, before_arr = snap(ch), snap(arr)
    with pytest.raises(REJECT):
        ch.command(20_000, 1.0, pat)
    tc = TactileCommand.model_construct(category="c", wire_state=1, off=False, intensity_level=0, duty=1.0,
                                        pattern="p", pattern_spec=pat)
    wc = WireCommand.model_construct(mapping_id="m", wire_state=1, off=False, intensity_level=0, duty=1.0,
                                     pattern_spec=pat, categories=("c",))
    for cmd in (tc, wc):
        with pytest.raises(REJECT):
            ch.apply(20_000, cmd)
        with pytest.raises(REJECT):
            arr.apply(20_000, [None, cmd])
    with pytest.raises(REJECT):
        segments_bound(pat, 1000)
    assert snap(ch) == before_ch and snap(arr) == before_arr


BAD_DUTIES = [float("nan"), float("inf"), -0.0001, 1.0001, 10**400, -(10**400), True, "0.5", None, Decimal("0.5")]


@pytest.mark.parametrize("duty", BAD_DUTIES, ids=repr)
def test_d_bad_duty_rejected_identically(duty):
    ch, arr = _running(), ErmArray(1, ErmParams())
    before_ch, before_arr = snap(ch), snap(arr)
    with pytest.raises(REJECT, match="duty"):
        ch.command(20_000, duty, CONTINUOUS)
    tc = TactileCommand.model_construct(category="c", wire_state=1, off=False, intensity_level=0, duty=duty,
                                        pattern="p", pattern_spec=CONTINUOUS)
    for op in (lambda: ch.apply(20_000, tc), lambda: arr.apply(20_000, [tc])):
        with pytest.raises(REJECT):
            op()
    assert snap(ch) == before_ch and snap(arr) == before_arr


@pytest.mark.parametrize("duty", [True, False, "0.5", Decimal("0.5"), None])
def test_d_command_models_refuse_non_real_duty_like_the_channel(duty):
    with pytest.raises(ValidationError, match="duty"):
        TactileCommand(category="c", wire_state=1, off=False, intensity_level=0, duty=duty, pattern="p",
                       pattern_spec=CONTINUOUS)
    with pytest.raises(ValidationError, match="duty"):
        WireCommand(mapping_id="m", wire_state=1, off=False, intensity_level=0, duty=duty, pattern_spec=CONTINUOUS,
                    categories=("c",))


@pytest.mark.parametrize("off", [1, 0, None, "yes", 1.0])
def test_d_off_flag_must_be_a_bool(off):
    ch = _running()
    before = snap(ch)
    with pytest.raises(TypeError, match="off must be a bool"):
        ch.command(20_000, 0.0, CONTINUOUS, off=off)
    assert snap(ch) == before


def test_d_valid_commands_admitted_identically_and_semantics_preserved():
    """Explicit off, zero-duty active, refresh (same pattern keeps phase), pattern change and re-arm: a standalone
    channel and an array channel given the same commands follow the same trajectory."""
    tc = lambda duty, spec: TactileCommand(category="c", wire_state=1, off=False, intensity_level=0, duty=duty,  # noqa: E731
                                           pattern="p", pattern_spec=spec)
    seq = [(0, tc(1.0, P60)), (50_000, tc(0.5, P60)), (90_000, tc(0.0, P60)), (130_000, None),
           (170_000, tc(1.0, P10)), (500_000, tc(1.0, P10)), (520_000, tc(1.0, CONTINUOUS))]
    ch, arr = ErmChannel(ErmParams(command_timeout_us=200_000)), ErmArray(1, ErmParams(command_timeout_us=200_000))
    for t, cmd in seq:
        ch.apply(t, cmd)
        arr.apply(t, [cmd])
        assert ch._snapshot() == arr.channels[0]._snapshot()
    assert ch.pattern_t0_us == 520_000 and ch.segments > 0


# ============================================================================================ E: finite outputs
@pytest.mark.parametrize("kw", VALID_PARAMS)
def test_e_successful_operations_always_finite(kw):
    rng = random.Random(7)
    p = ErmParams(**kw)
    arr = ErmArray(4, p)
    t = 0
    for _ in range(40):
        t += rng.choice((1, 999, 10_000, 60_000, 250_000))
        cmds = [rng.choice([None, TactileCommand(category="c", wire_state=1, off=False, intensity_level=0,
                                                 duty=rng.choice((0.0, 0.3, 1.0)), pattern="p",
                                                 pattern_spec=rng.choice((CONTINUOUS, P10, P60)))]) for _ in range(4)]
        arr.apply(t, cmds)
        t += rng.choice((0, 5, 40_000))
        arr.advance_to(t)
        for s in arr.snapshot():
            finite_sample(s, p.omega_max_rpm)
    for row in arr.trace(range(t, t + 50_000, 7_000)):
        for s in row:
            finite_sample(s, p.omega_max_rpm)


def test_e_non_finite_intermediate_is_an_error_not_a_clamped_value(monkeypatch):
    ch, control = _running(), _running()
    before = snap(ch)
    monkeypatch.setattr(E.math, "exp", lambda x: float("nan"))
    with pytest.raises(FloatingPointError):
        ch.advance_to(50_000)
    monkeypatch.undo()
    assert snap(ch) == before
    ch.advance_to(50_000)
    control.advance_to(50_000)
    assert snap(ch) == snap(control)


# ============================================================================================ analytic regression
def test_analytic_pulse_example_unchanged():
    c = ErmChannel(ErmParams())
    c.command(0, 1.0, P60)
    for t, w in {25_000: 3541.224, 50_000: 5689.085, 100_000: 4215.812, 200_000: 6000.362, 400_000: 6805.690}.items():
        c.advance_to(t)
        assert c.omega_rpm == pytest.approx(w, abs=1e-3), t


def test_analytic_response_matches_independent_high_precision_oracle():
    """Piecewise first-order response for the 60/60 pulse, recomputed with 50-digit decimals (not the model's code)."""
    getcontext().prec = 50
    W, up, down = Decimal(9000), Decimal("0.05"), Decimal("0.10")
    c = ErmChannel(ErmParams())
    c.command(0, 1.0, P60)
    w, t_prev = Decimal(0), 0
    edges = [e for e in range(0, 1_000_001, 60_000)]
    checks = sorted(set(edges[1:] + [25_000, 333_333, 777_777, 1_000_000]))
    for t in checks:
        seg_t = t_prev
        while seg_t < t:
            nxt = min(t, (seg_t // 60_000 + 1) * 60_000)
            on = (seg_t // 60_000) % 2 == 0
            target = W if on else Decimal(0)
            tau = up if target > w else down
            dt = Decimal(nxt - seg_t) / Decimal(1_000_000)
            w = target + (w - target) * (-(dt / tau)).exp()
            seg_t = nxt
        t_prev = t
        c.advance_to(t)
        assert abs(Decimal(c.omega_rpm) - w) < Decimal("1e-9"), t


# ============================================================================================ F / G: standalone rollback
class Boom(RuntimeError):
    pass


def _fail_second_segment(monkeypatch, ch):
    real, n = ch._step, {"k": 0}

    def step(dt, target):
        n["k"] += 1
        if n["k"] == 2:
            raise Boom("injected after the first committed segment")
        return real(dt, target)
    monkeypatch.setattr(ch, "_step", step)


def _pulsed_pair(timeout=None):
    a, b = ErmChannel(ErmParams(command_timeout_us=timeout)), ErmChannel(ErmParams(command_timeout_us=timeout))
    for c in (a, b):
        c.command(0, 1.0, P10)
        c.advance_to(5_000)
    return a, b


@pytest.mark.parametrize("timeout", [None, 25_000])
def test_f_standalone_advance_rolls_back_completely(monkeypatch, timeout):
    ch, control = _pulsed_pair(timeout)
    before = snap(ch)
    _fail_second_segment(monkeypatch, ch)
    with pytest.raises(Boom):
        ch.advance_to(60_000)
    monkeypatch.undo()
    assert snap(ch) == before  # time, speed, drive, off, pattern, phase, expiry and committed segments
    for t in (60_000, 61_234, 200_000):
        ch.advance_to(t)
        control.advance_to(t)
        assert snap(ch) == snap(control)


@pytest.mark.parametrize("op", ["command", "apply", "off"])
def test_g_standalone_command_rolls_back_completely(monkeypatch, op):
    ch, control = _pulsed_pair(timeout=200_000)
    before = snap(ch)
    _fail_second_segment(monkeypatch, ch)
    with pytest.raises(Boom):
        if op == "command":
            ch.command(60_000, 0.25, CONTINUOUS)
        elif op == "apply":
            ch.apply(60_000, FULL.command_for_wire_state(4))
        else:
            ch.command(60_000, 0.0, off=True)
    monkeypatch.undo()
    assert snap(ch) == before
    for c in (ch, control):
        c.command(70_000, 0.25, CONTINUOUS)
        c.advance_to(300_000)
    assert snap(ch) == snap(control)


def test_array_operations_never_call_public_channel_operations(monkeypatch):
    """The array runs only the channels' private paths after its own complete preflight (no double transactions and
    no unchecked public bypass); a public channel entry point is never needed by an array operation."""
    def forbidden(*a, **k):
        raise AssertionError("array called a public channel operation")
    for name in ("advance_to", "command", "apply"):
        monkeypatch.setattr(ErmChannel, name, forbidden)
    arr = ErmArray(16, ErmParams())
    arr.apply_wire_states(0, [4] * 16, FULL)
    arr.apply(10_000, [None] * 16)
    arr.advance_to(20_000)
    assert len(arr.trace([30_000, 40_000])) == 2


# ============================================================================================ H: trace ranges
@pytest.mark.parametrize("r", [range(0, ErmArray.MAX_TRACE_POINTS + 1), range(0, 2**70), range(2**80, -1, -1),
                               range(0, 2**64, 3), range(-(2**70), 2**70)])
def test_h_oversized_ranges_rejected_without_materialisation_or_mutation(r):
    arr = ErmArray(4, ErmParams())
    arr.apply(0, [None] * 4)
    before = snap(arr)
    with pytest.raises(ValueError, match="exceeds MAX_TRACE_POINTS"):
        arr.trace(r)
    assert snap(arr) == before


def test_h_range_length_is_exact():
    rng = random.Random(3)
    for _ in range(3000):
        start, stop = rng.randrange(-50, 50), rng.randrange(-50, 50)
        step = rng.choice([s for s in range(-7, 8) if s])
        r = range(start, stop, step)
        assert E._sequence_len(r) == len(r)
    assert E._sequence_len(range(0, 2**70)) == 2**70
    assert E._sequence_len(range(0, ErmArray.MAX_TRACE_POINTS)) == ErmArray.MAX_TRACE_POINTS


def test_h_valid_ranges_still_supported():
    arr = ErmArray(2, ErmParams())
    out = arr.trace(range(0, ErmArray.MAX_TRACE_POINTS * 10, 10))  # exactly the limit
    assert len(out) == ErmArray.MAX_TRACE_POINTS
    with pytest.raises(ValueError, match="non-decreasing"):
        ErmArray(1, ErmParams()).trace(range(10, 0, -1))
    assert ErmArray(1, ErmParams()).trace(range(0)) == []


# ============================================================================================ I: diagnostics
@pytest.mark.parametrize("rows,n_missing", [(4, 7), (4, 16), (6, 24), (6, 13)])
def test_i_missing_command_diagnostic_names_every_patch(rows, n_missing):
    n = rows * 4
    edge, motion = [0.0] * n, [0.0] * n
    missing_ids = sorted(random.Random(n_missing).sample(range(n), n_missing))
    for i in missing_ids:
        edge[i] = float("nan")
    src, inp = inputs_from_arrays(rows, 4, edge, motion, "motion_raw_px", "4a4")
    r = classify_inputs(src, rows, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE,
                        FULL.model_copy(update={"unavailable": None}))
    with pytest.raises(ValueError) as ei:
        r.experimental_wire_states()
    msg = str(ei.value)
    assert f"{n_missing} of {n} patch(es) without a command" in msg and "..." not in msg
    named = {int(x) for x in re.findall(r"patch (\d+): ", msg)}
    assert named == {r.patches[i].patch_id for i in missing_ids}
    arr = ErmArray(n, ErmParams())
    with pytest.raises(ValueError, match="not exportable"):
        arr.apply_result(0, r)  # still non-actionable; no implicit off
    assert all(c.command_t_us is None for c in arr.channels)


# ============================================================================================ invariant table
def _array_ops():
    tc_bad = TactileCommand.model_construct(category="c", wire_state=1, off=False, intensity_level=0, duty=1.0,
                                            pattern="p", pattern_spec=PatternSpec.model_construct(kind="pulse"))
    return {
        "apply constructed zero-period": (lambda a: a.apply(200_000, [None] * 3 + [tc_bad]),
                                          lambda a: a.apply(200_000, [None] * 4)),
        "apply bad duty": (lambda a: a.apply(200_000, [TactileCommand.model_construct(
            category="c", wire_state=1, off=False, intensity_level=0, duty=float("nan"), pattern="p",
            pattern_spec=CONTINUOUS)] + [None] * 3), lambda a: a.apply(200_000, [None] * 4)),
        "trace huge range": (lambda a: a.trace(range(200_000, 2**70)), lambda a: a.trace(range(200_000, 300_000, 50_000))),
        "advance_to past int64": (lambda a: a.advance_to(MAX_TIME_US + 1), lambda a: a.advance_to(250_000)),
    }


def _channel_ops():
    return {
        "command constructed pulse": (lambda c: c.command(200_000, 1.0, BAD_PATTERNS["constructed zero period"]()),
                                      lambda c: c.command(200_000, 1.0, P10)),
        "command bad off": (lambda c: c.command(200_000, 0.0, CONTINUOUS, off=1),
                            lambda c: c.command(200_000, 0.0, CONTINUOUS, off=True)),
        "command decreasing time": (lambda c: c.command(50_000, 1.0, P10), lambda c: c.command(200_000, 1.0, P10)),
        "advance over budget": (lambda c: c.advance_to(10_000_000, max_segments=3), lambda c: c.advance_to(200_000)),
        "apply constructed command": (lambda c: c.apply(200_000, TactileCommand.model_construct(
            category="c", wire_state=1, off=False, intensity_level=0, duty=2.0, pattern="p", pattern_spec=CONTINUOUS)),
            lambda c: c.apply(200_000, None)),
    }


def _make(kind):
    if kind == "array":
        a = ErmArray(4, ErmParams(command_timeout_us=300_000))
        a.apply(0, [FULL.command_for_wire_state(s) for s in (4, 5, 7, 8)])
    else:
        a = ErmChannel(ErmParams(command_timeout_us=300_000))
        a.command(0, 1.0, P60)
    a.advance_to(100_000)
    return a


OPS = [("array", k) for k in _array_ops()] + [("channel", k) for k in _channel_ops()]


@pytest.mark.parametrize("kind,name", OPS)
def test_invariant_rejection_atomicity_and_future_trajectory(kind, name):
    bad, ok = (_array_ops() if kind == "array" else _channel_ops())[name]
    x, control = _make(kind), _make(kind)
    before = snap(x)
    with pytest.raises(REJECT):
        bad(x)
    assert snap(x) == before == snap(control)
    ok(x)
    ok(control)
    assert snap(x) == snap(control) != before
    samples = x.snapshot() if kind == "array" else [x.sample()]
    for s in samples:
        finite_sample(s, 9000.0)


def test_actionability_equivalence_direct_and_receiver_side():
    src, inp = inputs_from_arrays(4, 4, [0.29] * 8 + [0.15] * 8, [19.0] * 8 + [9.0] * 8, "motion_raw_px", "eq")
    r = classify_inputs(src, 4, 4, inp, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE, FULL)
    direct, receiver = ErmArray(16, ErmParams()), ErmArray(16, ErmParams())
    direct.apply_result(0, r)
    receiver.apply_wire_states(0, r.experimental_wire_states(), FULL)
    for t in (25_000, 120_000):
        direct.advance_to(t)
        receiver.advance_to(t)
    assert snap(direct) == snap(receiver)

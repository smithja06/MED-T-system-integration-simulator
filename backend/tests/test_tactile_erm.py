"""Phase 4A ERM model. Expected values are analytic and written out by hand (independent of the implementation):

    e^-1 = 0.36787944117   1 - e^-1 = 0.63212055883   e^-3 = 0.04978706837
    with tau = T / ln 2 the value halves (towards the target) every T: 1/2, 1/4, 1/8, ...
"""
import math

import pytest
from pydantic import ValidationError

from medt_sim.tactile import presets as P
from medt_sim.tactile.classify import classify_inputs, inputs_from_arrays
from medt_sim.tactile.contracts import PatternSpec
from medt_sim.tactile.erm import CONTINUOUS, ErmArray, ErmChannel, ErmParams

LN2 = 0.6931471805599453
W = 9000.0


def ch(tau_up=0.1, tau_down=0.1, **kw):
    return ErmChannel(ErmParams(omega_max_rpm=W, tau_up_s=tau_up, tau_down_s=tau_down, **kw))


def half_life(T_s):
    return T_s / LN2  # tau whose half-life is exactly T_s


def test_spin_up_matches_analytic_points():
    c = ch(tau_up=0.1)
    c.command(0, 1.0)
    c.advance_to(100_000)  # t = tau
    assert c.omega_rpm == pytest.approx(W * 0.63212055883, rel=1e-9)
    c.advance_to(300_000)  # t = 3 tau
    assert c.omega_rpm == pytest.approx(W * (1 - 0.04978706837), rel=1e-9)


def test_spin_down_matches_analytic_points():
    c = ch(tau_up=0.01, tau_down=half_life(0.05))
    c.command(0, 1.0)
    c.advance_to(2_000_000)  # 200 tau_up: fully at speed
    assert c.omega_rpm == pytest.approx(W, rel=1e-12)
    c.command(2_000_000, 0.0, off=True)
    c.advance_to(2_050_000)
    assert c.omega_rpm == pytest.approx(W / 2, rel=1e-9)
    c.advance_to(2_150_000)  # 150 ms after the off command = three 50 ms half-lives
    assert c.omega_rpm == pytest.approx(W / 8, rel=1e-9)


def test_separate_time_constants():
    c = ch(tau_up=half_life(0.02), tau_down=half_life(0.08))
    c.command(0, 0.5)  # target 4500
    c.advance_to(20_000)
    assert c.omega_rpm == pytest.approx(2250, rel=1e-9)  # one up half-life
    c.command(20_000, 0.0)
    c.advance_to(100_000)
    assert c.omega_rpm == pytest.approx(1125, rel=1e-9)  # one DOWN half-life (80 ms), not four up half-lives


def test_zero_elapsed_time_and_time_validation():
    c = ch()
    c.command(1000, 1.0)
    before = c.omega_rpm
    c.advance_to(1000)
    assert c.omega_rpm == before == 0.0
    with pytest.raises(ValueError, match="must not decrease"):
        c.advance_to(999)
    with pytest.raises(ValueError, match="must not decrease"):
        c.command(500, 0.5)


def test_long_elapsed_time_is_stable():
    c = ch(tau_up=0.001)
    c.command(0, 0.75)
    c.advance_to(10**12)  # ~11.6 days of virtual time in one step
    assert c.omega_rpm == 0.75 * W and math.isfinite(c.omega_rpm)
    c.command(10**12, 0.0, off=True)
    c.advance_to(2 * 10**12)
    assert c.omega_rpm == 0.0


def test_step_size_independence():
    a, b = ch(tau_up=0.037, tau_down=0.11), ch(tau_up=0.037, tau_down=0.11)
    for c in (a, b):
        c.command(0, 0.8, PatternSpec(kind="pulse", on_ms=30, off_ms=45))
    a.advance_to(1_000_000)
    for t in range(1, 1_000_001, 997):
        b.advance_to(t)
    b.advance_to(1_000_000)
    assert a.omega_rpm == pytest.approx(b.omega_rpm, rel=1e-9)


def test_pulse_pattern_transitions_exact():
    # half-life 100 ms both ways; pulse 100 ms on / 100 ms off; target 9000
    c = ch(tau_up=half_life(0.1), tau_down=half_life(0.1))
    c.command(0, 1.0, PatternSpec(kind="pulse", on_ms=100, off_ms=100))
    expected = {100_000: 0.5, 200_000: 0.25, 300_000: 0.625, 400_000: 0.3125}
    for t, frac in expected.items():
        c.advance_to(t)
        assert c.omega_rpm == pytest.approx(frac * W, rel=1e-9), t
    c.advance_to(400_000)
    assert c.sample()["gate_on"] is True  # a new on-phase begins exactly at 400 ms
    c.advance_to(450_000)  # mid on-phase: 0.3125 -> 1 - 0.6875/sqrt(2)
    assert c.omega_rpm == pytest.approx((1 - 0.6875 / math.sqrt(2)) * W, rel=1e-9)


def test_pattern_change_restarts_the_cycle_at_the_command_time():
    c = ch()
    c.command(0, 1.0, PatternSpec(kind="pulse", on_ms=100, off_ms=100))
    c.advance_to(150_000)
    assert c.gate_on(150_000) is False
    c.command(150_000, 1.0, PatternSpec(kind="pulse", on_ms=40, off_ms=40))
    assert c.gate_on(150_000) is True and c.gate_on(190_000) is False and c.gate_on(230_000) is True


def test_command_change_mid_rise():
    c = ch(tau_up=half_life(0.05), tau_down=half_life(0.1))
    c.command(0, 1.0)
    c.advance_to(50_000)
    assert c.omega_rpm == pytest.approx(4500, rel=1e-9)
    c.command(50_000, 0.25)  # new target 2250 < 4500: spin DOWN with tau_down
    c.advance_to(150_000)
    assert c.omega_rpm == pytest.approx(2250 + 2250 / 2, rel=1e-9)


def test_explicit_zero_and_off():
    c = ch()
    assert c.sample()["target_rpm"] == 0.0 and c.off  # zero command until commanded
    c.command(0, 0.6)
    s = c.sample()
    assert (s["duty_command"], s["target_rpm"], s["omega_rpm"]) == (0.6, 0.6 * W, 0.0)  # distinct quantities
    c.command(10_000, 0.9, off=True)
    assert c.duty == 0.0 and c.target_rpm(10_000) == 0.0


def test_experimental_command_timeout():
    c = ch(tau_up=half_life(0.05), tau_down=half_life(0.05), command_timeout_us=50_000)
    c.command(0, 1.0)
    c.advance_to(100_000)  # 50 ms up (-> 1/2), then expired: 50 ms down (-> 1/4)
    assert c.omega_rpm == pytest.approx(W / 4, rel=1e-9) and c.target_rpm(100_000) == 0.0
    c.command(100_000, 1.0)  # a fresh command re-arms
    assert c.target_rpm(100_000) == W


def test_numerical_stability_and_bounds():
    c = ch(tau_up=1e-6, tau_down=60.0)
    for i in range(10_000):
        c.command(i * 7, (i * 37 % 101) / 100.0, PatternSpec(kind="pulse", on_ms=1, off_ms=2) if i % 3 else CONTINUOUS)
        assert 0.0 <= c.omega_rpm <= W and math.isfinite(c.omega_rpm)
    with pytest.raises(ValueError):
        c.command(10**6, 1.5)
    with pytest.raises(ValueError):
        c.command(10**6, float("nan"))
    with pytest.raises(ValidationError):
        ErmParams(tau_up_s=0)


def test_multiple_independent_channels():
    arr = ErmArray(3, ErmParams(tau_up_s=half_life(0.1), tau_down_s=half_life(0.1)))
    arr.channels[0].command(0, 1.0)
    arr.channels[2].command(0, 0.5)
    arr.advance_to(100_000)
    w = [c.omega_rpm for c in arr.channels]
    assert w == pytest.approx([W / 2, 0.0, W / 4], rel=1e-9)
    with pytest.raises(ValueError):
        arr.apply(100_000, [None, None])


def test_amplitude_proxy_is_labelled_and_quadratic():
    c = ch(tau_up=half_life(0.1))
    c.command(0, 1.0)
    c.advance_to(100_000)
    assert c.sample()["amplitude_proxy"] == pytest.approx(0.25, rel=1e-9)  # (1/2)^2: a proxy, not a measurement


def test_feature_to_motor_provenance_end_to_end():
    src, inputs = inputs_from_arrays(4, 4, [0.29] * 8 + [0.0] * 8, [19.0] * 8 + [0.0] * 8, "motion_raw_px", "e2e")
    res = classify_inputs(src, 4, 4, inputs, P.EXAMPLE_NORMALIZATION, P.EXAMPLE_COMBINED_TABLE,
                          P.EXAMPLE_NINE_STATE_MAPPING)
    arr = ErmArray(16, ErmParams(tau_up_s=half_life(0.05)))
    arr.apply_result(0, res)
    arr.advance_to(50_000)
    hi, off = res.patches[0], res.patches[15]
    assert hi.category == "e2_m2" and hi.experimental.duty == 1.0 and hi.experimental.pattern == "pulse_fast"
    assert off.category == "e0_m0" and off.experimental.off
    snap = arr.snapshot()
    # e2_m2: pulse 60 ms on / 60 ms off, so at 50 ms it is still in the first on-phase: one half-life -> W/2
    assert snap[0]["omega_rpm"] == pytest.approx(W / 2, rel=1e-9) and snap[15]["omega_rpm"] == 0.0
    assert res.source.kind == "synthetic" and res.source.frame_id is None

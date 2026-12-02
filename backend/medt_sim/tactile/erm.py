"""Phase 4A ERM motor-response MODEL (SIMULATOR-SPECIFIC, EXPERIMENTAL, ILLUSTRATIVE).

Per channel, a first-order lag between the commanded drive and the modeled rotor speed. Over any interval in which
the target speed is constant, the exact solution is

    omega(t0 + dt) = omega_target + (omega(t0) - omega_target) * exp(-dt / tau)

with tau = tau_up while spinning up (omega < target) and tau = tau_down while spinning down (omega > target). The
sign of (omega - target) cannot change inside such an interval, so the choice of tau is exact. Time is virtual and
in integer microseconds: ``advance_to`` splits every interval at pattern edges and command expiry, so the result is
the exact piecewise solution, independent of how often it is sampled (no dependence on rendering frequency).

Three quantities are kept distinct:
  duty_command  commanded normalised drive (PWM fraction, 0..1) from the tactile command
  target_rpm    modeled steady-state speed for the current drive: duty * omega_max while the pattern is "on"
  omega_rpm     current modeled rotor speed
``amplitude_proxy`` = (omega / omega_max)^2 is an ILLUSTRATIVE, unitless relative centripetal-force proxy (force on a
fixed eccentric mass scales with omega^2). It is not measured vibration amplitude, acceleration or tactile intensity.

Default parameters are illustrative only: omega_max 9000 rpm is the nominal rating of the intended 5 V ERM class; the
time constants are placeholders. Nothing here is measured or calibrated; no electrical current is modeled.
Experimental command expiry (``command_timeout_us``) is a standalone model option; it does not describe the
unchanged legacy firmware.

Command semantics (Phase 4A.1; PROVISIONAL simulator behaviour, not an approved team requirement):
  explicit off          drive 0, inactive; the pattern state is discarded.
  active, duty 0        an active command whose target is 0 rpm; it keeps / starts a pattern cycle and arms expiry.
  refresh               a command at time t while ACTIVE (not off, not expired) with the SAME pattern: the pattern
                        phase is preserved (repeated 20 Hz commands never restart a 60 ms on-period); duty may change;
                        expiry is extended to t + timeout.
  new activation        a command after explicit off, after expiry (a command exactly at the expiry instant counts as
                        expired), or with a DIFFERENT pattern: a new pattern cycle starts at t.
  expired               after command_t + timeout the target is 0 (inactive) until a new command arrives.
Timestamps are integers (microseconds); fractional or non-integer values are rejected, never rounded.
"""
from __future__ import annotations

import math
import numbers
from typing import Optional, Sequence

from pydantic import Field

from .contracts import PatternSpec, TactileCommand, _M, check_layout

CONTINUOUS = PatternSpec(kind="continuous")


class ErmParams(_M):
    omega_max_rpm: float = Field(9000.0, gt=0, description="Illustrative nominal speed at duty 1 (5 V, 9000 rpm class)")
    tau_up_s: float = Field(0.05, gt=0, le=60, description="Illustrative spin-up time constant (s); not measured")
    tau_down_s: float = Field(0.10, gt=0, le=60, description="Illustrative spin-down time constant (s); not measured")
    command_timeout_us: Optional[int] = Field(None, ge=1, description="Experimental: drive stops this long after the "
                                              "last command (standalone model option only)")


def _time(t_us) -> int:
    if isinstance(t_us, bool) or not isinstance(t_us, numbers.Integral):
        raise TypeError(f"virtual time must be an integer number of microseconds, got {t_us!r}")
    return int(t_us)


def segments_bound(pattern: PatternSpec, dt_us: int) -> int:
    """Upper bound on the analytic segments needed to advance a pulsed channel by dt_us (2 edges per period)."""
    if pattern.kind != "pulse":
        return 2
    period = (pattern.on_ms + pattern.off_ms) * 1000
    return 2 * (dt_us // period) + 4


class ErmChannel:
    """One motor. Times are integer microseconds of virtual time; they must never decrease."""

    def __init__(self, params: ErmParams, t_us: int = 0):
        self.p = params
        self.t_us = _time(t_us)
        self.omega_rpm = 0.0
        self.duty = 0.0
        self.off = True  # explicit zero command until the first command
        self.pattern: PatternSpec = CONTINUOUS
        self.pattern_t0_us = self.t_us
        self.command_t_us: Optional[int] = None

    # ---------------------------------------------------------------- commands
    def active(self, t_us: int) -> bool:
        return not self.off and not self._expired(t_us)

    def command(self, t_us: int, duty: float, pattern: PatternSpec = CONTINUOUS, off: bool = False) -> None:
        """Apply a command at an explicit event time (the motor is first advanced exactly to that time).
        See the module docstring for refresh / re-arm / off semantics."""
        t_us = _time(t_us)
        if isinstance(duty, bool) or not (isinstance(duty, (int, float)) and math.isfinite(duty) and 0.0 <= duty <= 1.0):
            raise ValueError("duty must be a finite value in 0..1")
        if not isinstance(pattern, PatternSpec):
            raise TypeError("pattern must be an explicit, validated PatternSpec (no implicit continuous drive)")
        self.advance_to(t_us)
        if off:
            self.off, self.duty = True, 0.0
            self.command_t_us = self.t_us
            return
        if not self.active(self.t_us) or pattern != self.pattern:
            self.pattern_t0_us = self.t_us  # new activation (after off / expiry) or a changed pattern: new cycle
        self.off, self.duty, self.pattern = False, float(duty), pattern
        self.command_t_us = self.t_us  # refresh extends expiry; an unchanged active pattern keeps its phase

    def apply(self, t_us: int, cmd: Optional[TactileCommand]) -> None:
        """Apply a tactile command (None = explicit zero drive)."""
        if cmd is None or cmd.off:
            self.command(t_us, 0.0, off=True)
        else:
            self.command(t_us, cmd.duty, cmd.pattern_spec)  # validated: an active command always has a pattern_spec

    # ---------------------------------------------------------------- model
    def _expired(self, t_us: int) -> bool:
        to = self.p.command_timeout_us
        return to is not None and self.command_t_us is not None and t_us >= self.command_t_us + to

    def gate_on(self, t_us: int) -> bool:
        if not self.active(t_us):
            return False
        if self.pattern.kind == "continuous":
            return True
        period = (self.pattern.on_ms + self.pattern.off_ms) * 1000
        return (t_us - self.pattern_t0_us) % period < self.pattern.on_ms * 1000

    def target_rpm(self, t_us: int) -> float:
        return self.duty * self.p.omega_max_rpm if self.gate_on(t_us) else 0.0

    def _next_boundary(self, t_us: int) -> Optional[int]:
        """Next time > t_us at which the target can change (pattern edge or expiry), or None."""
        cands = []
        if not self.off:
            to = self.p.command_timeout_us
            if to is not None and self.command_t_us is not None and t_us < self.command_t_us + to:
                cands.append(self.command_t_us + to)
            if self.pattern.kind == "pulse" and not self._expired(t_us):
                on, period = self.pattern.on_ms * 1000, (self.pattern.on_ms + self.pattern.off_ms) * 1000
                phase = (t_us - self.pattern_t0_us) % period
                cands.append(t_us + (on - phase if phase < on else period - phase))
        return min(cands) if cands else None

    def advance_to(self, t_us: int, max_segments: Optional[int] = None) -> None:
        """Exact advance. ``max_segments`` (optional) refuses, before doing any work, an advance whose pulse edges
        would exceed the bound (cost grows with the number of pattern edges in the interval)."""
        t_us = _time(t_us)
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
        if max_segments is not None and segments_bound(self.pattern, t_us - self.t_us) > max_segments:
            raise ValueError(f"advance of {t_us - self.t_us} us needs more than {max_segments} pattern segments")
        while self.t_us < t_us:
            nb = self._next_boundary(self.t_us)
            end = t_us if nb is None else min(t_us, nb)
            self._step(end - self.t_us, self.target_rpm(self.t_us))
            self.t_us = end

    def _step(self, dt_us: int, target: float) -> None:
        w0 = self.omega_rpm
        if dt_us <= 0 or w0 == target:
            return
        tau = self.p.tau_up_s if target > w0 else self.p.tau_down_s
        w = target + (w0 - target) * math.exp(-(dt_us / 1e6) / tau)
        lo, hi = (w0, target) if target > w0 else (target, w0)
        self.omega_rpm = min(max(w, lo), hi)  # monotonic toward target: never overshoots, never negative

    def sample(self) -> dict:
        return {"t_us": self.t_us, "duty_command": self.duty, "off": self.off,
                "pattern": self.pattern.kind, "gate_on": self.gate_on(self.t_us),
                "target_rpm": self.target_rpm(self.t_us), "omega_rpm": self.omega_rpm,
                "amplitude_proxy": (self.omega_rpm / self.p.omega_max_rpm) ** 2}


class ErmArray:
    """Independent motor state per patch (canonical patch order)."""

    def __init__(self, n: int, params: ErmParams, t_us: int = 0):
        if n <= 0:
            raise ValueError("need at least one channel")
        self.channels = [ErmChannel(params, t_us) for _ in range(n)]

    @property
    def t_us(self) -> int:
        return self.channels[0].t_us

    def advance_to(self, t_us: int, max_segments: Optional[int] = None) -> None:
        t_us = _time(t_us)
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
        if max_segments is not None:
            total = sum(segments_bound(c.pattern, t_us - c.t_us) for c in self.channels)
            if total > max_segments:
                raise ValueError(f"advance needs more than {max_segments} pattern segments across channels")
        for c in self.channels:
            c.advance_to(t_us)

    def apply(self, t_us: int, commands: Sequence[Optional[TactileCommand]]) -> None:
        if len(commands) != len(self.channels):
            raise ValueError(f"{len(commands)} commands for {len(self.channels)} channels")
        for c, cmd in zip(self.channels, commands):
            c.apply(t_us, cmd)

    def apply_result(self, t_us: int, result) -> None:
        """Apply a TactileFrameResult by CANONICAL PATCH ID (never by unchecked list position). The layout is
        re-validated first; a patch without a command gets explicit zero drive (off)."""
        check_layout(result.grid_rows, result.grid_cols, result.patches, "motor application")
        if result.grid_rows * result.grid_cols != len(self.channels):
            raise ValueError(f"a {result.grid_rows}x{result.grid_cols} result does not match {len(self.channels)} motors")
        by_id = {p.patch_id: p.experimental for p in result.patches}
        self.apply(t_us, [by_id[i] for i in range(len(self.channels))])

    def snapshot(self) -> list[dict]:
        return [c.sample() for c in self.channels]

    def trace(self, times_us: Sequence[int]) -> list[list[dict]]:
        out = []
        for t in times_us:
            self.advance_to(t)
            out.append(self.snapshot())
        return out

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
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from pydantic import Field

from .contracts import PatternSpec, TactileCommand, _M

CONTINUOUS = PatternSpec(kind="continuous")


class ErmParams(_M):
    omega_max_rpm: float = Field(9000.0, gt=0, description="Illustrative nominal speed at duty 1 (5 V, 9000 rpm class)")
    tau_up_s: float = Field(0.05, gt=0, le=60, description="Illustrative spin-up time constant (s); not measured")
    tau_down_s: float = Field(0.10, gt=0, le=60, description="Illustrative spin-down time constant (s); not measured")
    command_timeout_us: Optional[int] = Field(None, ge=1, description="Experimental: drive stops this long after the "
                                              "last command (standalone model option only)")


class ErmChannel:
    """One motor. Times are integer microseconds of virtual time; they must never decrease."""

    def __init__(self, params: ErmParams, t_us: int = 0):
        self.p = params
        self.t_us = int(t_us)
        self.omega_rpm = 0.0
        self.duty = 0.0
        self.off = True  # explicit zero command until the first command
        self.pattern: PatternSpec = CONTINUOUS
        self.pattern_t0_us = self.t_us
        self.command_t_us: Optional[int] = None

    # ---------------------------------------------------------------- commands
    def command(self, t_us: int, duty: float, pattern: Optional[PatternSpec] = None, off: bool = False) -> None:
        """Apply a command at an explicit event time (the motor is first advanced exactly to that time)."""
        if not (isinstance(duty, (int, float)) and math.isfinite(duty) and 0.0 <= duty <= 1.0):
            raise ValueError("duty must be a finite value in 0..1")
        self.advance_to(t_us)
        new_pattern = pattern or CONTINUOUS
        if off or duty == 0.0:
            self.off, self.duty = True, 0.0
        else:
            if self.off or new_pattern != self.pattern:
                self.pattern_t0_us = self.t_us  # a new or changed pattern starts its cycle at the command time
            self.off, self.duty = False, float(duty)
        self.pattern = new_pattern
        self.command_t_us = self.t_us

    def apply(self, t_us: int, cmd: Optional[TactileCommand]) -> None:
        """Apply a tactile command (None = explicit zero drive)."""
        if cmd is None:
            self.command(t_us, 0.0, off=True)
        else:
            self.command(t_us, cmd.duty, cmd.pattern_spec, off=cmd.off)

    # ---------------------------------------------------------------- model
    def _expired(self, t_us: int) -> bool:
        to = self.p.command_timeout_us
        return to is not None and self.command_t_us is not None and t_us >= self.command_t_us + to

    def gate_on(self, t_us: int) -> bool:
        if self.off or self._expired(t_us):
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

    def advance_to(self, t_us: int) -> None:
        t_us = int(t_us)
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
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

    def advance_to(self, t_us: int) -> None:
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
        for c in self.channels:
            c.advance_to(t_us)

    def apply(self, t_us: int, commands: Sequence[Optional[TactileCommand]]) -> None:
        if len(commands) != len(self.channels):
            raise ValueError(f"{len(commands)} commands for {len(self.channels)} channels")
        for c, cmd in zip(self.channels, commands):
            c.apply(t_us, cmd)

    def apply_result(self, t_us: int, result) -> None:
        """Apply the experimental commands of a TactileFrameResult (a patch without a command -> zero drive)."""
        if len(result.patches) != len(self.channels):
            raise ValueError("result grid does not match the motor array")
        self.apply(t_us, [p.experimental for p in result.patches])

    def snapshot(self) -> list[dict]:
        return [c.sample() for c in self.channels]

    def trace(self, times_us: Sequence[int]) -> list[list[dict]]:
        out = []
        for t in times_us:
            self.advance_to(t)
            out.append(self.snapshot())
        return out

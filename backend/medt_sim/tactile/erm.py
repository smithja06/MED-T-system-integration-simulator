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

Atomicity (Phase 4A.2): every public ErmArray operation validates EVERYTHING first (time type and range, every
channel's time against the target, the work bound, every command), then executes under a snapshot of all channels;
if anything still fails, every channel is restored. A rejected operation leaves no channel with any change.
Work bound: ``work_bound`` is a conservative upper bound on analytic segments, computed only for non-negative deltas
(a channel ahead of the target is a rejection, never a negative contribution); ``max_segments`` must be an int >= 1.
``max_segments`` is a budget for the WHOLE public operation (for ``trace``: every step of every channel), so it can
never be bypassed by splitting work across the steps of a compound operation.

Phase 4A.3:
  * ``apply_result`` has no command interpretation of its own: it re-validates the result, takes its canonical
    experimental batch from ``experimental_wire_states()`` (which refuses a batch with ANY patch lacking a command)
    and delegates to ``apply_wire_states`` under the embedded mapping. Direct and receiver-side application share
    eligibility, errors and execution; a missing command is never turned into an implicit off.
  * ``trace`` validates the entire finite timestamp sequence and its total work budget first, then runs as ONE
    transaction: a failure at any step restores every channel.
  * ``segments`` counts COMMITTED analytic segments; it is part of the transactional state and is restored with it.

Phase 4A.4 (entry-point integrity):
  * motor parameters are admitted only through ``_admit_params``: every constructor (ErmChannel, ErmArray) re-validates
    the parameters as an exact ErmParams (an instance built with ``model_construct`` is never trusted) and keeps its
    own frozen, validated copy, so neither the caller's object nor a shared configuration can change a motor later.
  * every direct command (``ErmChannel.command``/``apply``, ``ErmArray.apply``/``apply_wire_states``/``apply_result``)
    goes through ONE admission function, ``_admit_drive``: the off flag is a bool, the duty a finite real in 0..1, and
    the pattern is re-validated as an exact PatternSpec (a constructed zero-period pulse is refused).
  * standalone channel operations are transactions too: ``advance_to`` and ``command`` restore the complete channel
    state (time, speed, drive, off, pattern, phase, expiry, committed segments) if anything fails. ErmArray runs the
    channels' PRIVATE execution paths (``_advance``/``_command``) inside its own single array-wide transaction, after
    its own complete preflight; no public bypass skips validation.
  * every successful operation leaves finite modeled state: a non-finite intermediate is an error (rolled back), never
    clamped into an apparently valid value.
"""
from __future__ import annotations

import math
import numbers
from collections.abc import Mapping
from typing import Optional, Sequence

from pydantic import Field, field_validator

from .contracts import ExperimentalMapping, PatternSpec, TactileCommand, WireCommand, _M, check_layout

CONTINUOUS = PatternSpec(kind="continuous")
MAX_TIME_US = 2**63 - 1  # virtual time is a non-negative int64 (future runtime / trace interchange)


class ErmParams(_M):
    """Supported domains (Phase 4A.4): omega_max_rpm a finite real > 0 (any finite float: every derived quantity is
    bounded by it, so no upper limit is needed for finite results); tau_up_s / tau_down_s finite reals in (0, 60];
    command_timeout_us None or an integer in 1..2^63-1. Booleans, strings and other types are refused, never coerced.
    Every field has a default (no field is required)."""
    omega_max_rpm: float = Field(9000.0, gt=0, description="Illustrative nominal speed at duty 1 (5 V, 9000 rpm class)")
    tau_up_s: float = Field(0.05, gt=0, le=60, description="Illustrative spin-up time constant (s); not measured")
    tau_down_s: float = Field(0.10, gt=0, le=60, description="Illustrative spin-down time constant (s); not measured")
    command_timeout_us: Optional[int] = Field(None, ge=1, le=MAX_TIME_US,
                                              description="Experimental: drive stops this long after the last command "
                                              "(standalone model option only)")

    @field_validator("omega_max_rpm", "tau_up_s", "tau_down_s", mode="before")
    @classmethod
    def _real(cls, v):
        if isinstance(v, bool) or not isinstance(v, numbers.Real):
            raise ValueError(f"must be a real number, got {type(v).__name__}")
        return v

    @field_validator("command_timeout_us", mode="before")
    @classmethod
    def _integer(cls, v):
        if v is not None and (isinstance(v, bool) or not isinstance(v, numbers.Integral)):
            raise ValueError(f"must be an integer number of microseconds or None, got {type(v).__name__}")
        return v


def _admit_params(params) -> ErmParams:
    """THE motor-parameter admission boundary: a fresh, fully validated, exact ErmParams (frozen, owned by the caller).
    An ErmParams instance is never trusted as-is (it may come from ``model_construct``); a mapping is validated."""
    if isinstance(params, ErmParams):
        data = dict(vars(params))  # the raw field values, exactly as stored (no serializer coercion)
    elif isinstance(params, Mapping):
        data = dict(params)
    else:
        raise TypeError(f"motor parameters must be ErmParams (or a mapping of its fields), got {type(params).__name__}")
    return ErmParams.model_validate(data)


def _admit_pattern(pattern) -> PatternSpec:
    if not isinstance(pattern, PatternSpec):
        raise TypeError("pattern must be an explicit PatternSpec (no implicit continuous drive)")
    return PatternSpec.model_validate(dict(vars(pattern)))  # a constructed instance is re-validated, never trusted


def _admit_drive(duty, pattern, off) -> tuple[bool, float, Optional[PatternSpec]]:
    """THE command admission function shared by standalone channels and arrays: (off, duty, pattern), fully
    validated, or an exception before anything is mutated."""
    if not isinstance(off, bool):
        raise TypeError(f"off must be a bool, got {type(off).__name__}")
    if isinstance(duty, bool) or not isinstance(duty, numbers.Real):
        raise ValueError("duty must be a finite value in 0..1")
    try:
        d = float(duty)
    except (OverflowError, ValueError, TypeError):
        raise ValueError("duty must be a finite value in 0..1") from None
    if not (math.isfinite(d) and 0.0 <= d <= 1.0):
        raise ValueError("duty must be a finite value in 0..1")
    spec = _admit_pattern(pattern)
    return (True, 0.0, None) if off else (False, d, spec)


def _time(t_us) -> int:
    if isinstance(t_us, bool) or not isinstance(t_us, numbers.Integral):
        raise TypeError(f"virtual time must be an integer number of microseconds, got {t_us!r}")
    t = int(t_us)
    if not 0 <= t <= MAX_TIME_US:
        raise ValueError(f"virtual time {t} us is outside 0..{MAX_TIME_US}")
    return t


def _cap(max_segments) -> Optional[int]:
    if max_segments is None:
        return None
    if isinstance(max_segments, bool) or not isinstance(max_segments, numbers.Integral):
        raise TypeError(f"max_segments must be an integer, got {max_segments!r}")
    if max_segments < 1:
        raise ValueError(f"max_segments must be >= 1, got {max_segments}")
    return int(max_segments)


def segments_bound(pattern: PatternSpec, dt_us: int) -> int:
    """Upper bound on the analytic segments needed to advance a channel by dt_us >= 0 (pulse: 2 edges per period,
    plus partial periods and a possible expiry boundary). Public: the pattern and dt are validated (Phase 4A.4)."""
    if isinstance(dt_us, bool) or not isinstance(dt_us, numbers.Integral):
        raise TypeError(f"dt_us must be an integer, got {dt_us!r}")
    if dt_us < 0:
        raise ValueError("work bounds are defined only for non-negative advances")
    return _segments_bound(_admit_pattern(pattern), int(dt_us))


def _segments_bound(pattern: PatternSpec, dt_us: int) -> int:  # admitted pattern, dt_us >= 0
    if pattern.kind != "pulse":
        return 2
    period = (pattern.on_ms + pattern.off_ms) * 1000
    return 2 * (dt_us // period) + 4


def _plan_command(cmd) -> tuple[bool, float, Optional[PatternSpec]]:
    """Validate a command completely (re-validating models built with model_construct) and reduce it to
    (off, duty, pattern_spec). Raises before anything is mutated."""
    if cmd is None:
        return True, 0.0, None
    cls = TactileCommand if isinstance(cmd, TactileCommand) else WireCommand if isinstance(cmd, WireCommand) else None
    if cls is None:
        raise TypeError(f"commands must be TactileCommand, WireCommand or None, got {type(cmd).__name__}")
    cmd = cls.model_validate(dict(vars(cmd)))  # exact class; nested instances re-validated (revalidate_instances)
    if cmd.off:
        return True, 0.0, None
    if not isinstance(cmd.pattern_spec, PatternSpec):
        raise TypeError("an active command needs an explicit PatternSpec")
    return _admit_drive(cmd.duty, cmd.pattern_spec, False)  # the same admission as a standalone channel command


def _sequence_len(seq) -> int:
    """len() for a list/tuple/range; for a range computed arithmetically, because len() raises OverflowError when the
    length does not fit in a C ssize_t (e.g. range(0, 2**70))."""
    if isinstance(seq, range):
        start, stop, step = seq.start, seq.stop, seq.step
        n = (stop - start + step - (1 if step > 0 else -1)) // step
        return max(0, n)
    return len(seq)


class ErmChannel:
    """One motor. Times are integer microseconds of virtual time; they must never decrease."""
    _STATE = ("t_us", "omega_rpm", "duty", "off", "pattern", "pattern_t0_us", "command_t_us", "segments")

    def __init__(self, params: ErmParams, t_us: int = 0):
        self._p = _admit_params(params)  # validated, frozen and owned: no caller object can change it later
        self.t_us = _time(t_us)
        self.omega_rpm = 0.0
        self.duty = 0.0
        self.off = True  # explicit zero command until the first command
        self.pattern: PatternSpec = CONTINUOUS
        self.pattern_t0_us = self.t_us
        self.command_t_us: Optional[int] = None
        self.segments = 0  # COMMITTED analytic segments (diagnostic; transactional: restored on rollback)

    @property
    def p(self) -> ErmParams:
        """The channel's validated parameters (read-only; frozen)."""
        return self._p

    params = p

    def _snapshot(self) -> tuple:
        return tuple(getattr(self, k) for k in self._STATE)

    def _restore(self, snap: tuple) -> None:
        for k, v in zip(self._STATE, snap):
            setattr(self, k, v)

    def _transaction(self, fn) -> None:
        """Phase 4A.4: a standalone public operation is all-or-nothing, exactly like an ErmArray operation."""
        snap = self._snapshot()
        try:
            fn()
        except BaseException:
            self._restore(snap)
            raise

    def work_bound(self, t_us: int) -> int:
        t_us = _time(t_us)
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
        return 1 if self.off else _segments_bound(self.pattern, t_us - self.t_us)

    # ---------------------------------------------------------------- commands
    def active(self, t_us: int) -> bool:
        return not self.off and not self._expired(t_us)

    def command(self, t_us: int, duty: float, pattern: PatternSpec = CONTINUOUS, off: bool = False) -> None:
        """Apply a command at an explicit event time (the motor is first advanced exactly to that time).
        See the module docstring for refresh / re-arm / off semantics. Everything is validated before any change, and
        the command is one transaction (a failure during the command-time advance restores the channel)."""
        t_us = _time(t_us)
        off, duty, pattern = _admit_drive(duty, pattern, off)
        if t_us < self.t_us:
            raise ValueError(f"time must not decrease ({t_us} < {self.t_us} us)")
        self._transaction(lambda: self._command(t_us, off, duty, pattern))

    def _command(self, t_us: int, off: bool, duty: float, pattern: Optional[PatternSpec]) -> None:
        """PRIVATE execution path: arguments already admitted, t_us >= self.t_us; the caller owns the transaction."""
        self._advance(t_us)
        if off:
            self.off, self.duty = True, 0.0
            self.command_t_us = self.t_us
            return
        if not self.active(self.t_us) or pattern != self.pattern:
            self.pattern_t0_us = self.t_us  # new activation (after off / expiry) or a changed pattern: new cycle
        self.off, self.duty, self.pattern = False, duty, pattern
        self.command_t_us = self.t_us  # refresh extends expiry; an unchanged active pattern keeps its phase

    def apply(self, t_us: int, cmd) -> None:
        """Apply a TactileCommand / WireCommand (None = explicit zero drive), fully validated first."""
        off, duty, spec = _plan_command(cmd)
        if off:
            self.command(t_us, 0.0, off=True)
        else:
            self.command(t_us, duty, spec)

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
        cap = _cap(max_segments)
        bound = self.work_bound(t_us)  # also rejects a decreasing time
        if cap is not None and bound > cap:
            raise ValueError(f"advance of {t_us - self.t_us} us needs up to {bound} pattern segments (> max_segments {cap})")
        self._transaction(lambda: self._advance(t_us))

    def _advance(self, t_us: int) -> None:
        """PRIVATE execution path: t_us already validated (>= self.t_us); the caller owns the transaction."""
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
        if not (math.isfinite(w) and math.isfinite(target)):  # never clamp a non-finite value into a "valid" one
            raise FloatingPointError(f"non-finite modeled speed (target {target}, result {w})")
        self.segments += 1
        lo, hi = (w0, target) if target > w0 else (target, w0)
        self.omega_rpm = min(max(w, lo), hi)  # monotonic toward target: never overshoots, never negative

    def sample(self) -> dict:
        return {"t_us": self.t_us, "duty_command": self.duty, "off": self.off,
                "pattern": self.pattern.kind, "gate_on": self.gate_on(self.t_us),
                "target_rpm": self.target_rpm(self.t_us), "omega_rpm": self.omega_rpm,
                "amplitude_proxy": (self.omega_rpm / self.p.omega_max_rpm) ** 2}


class ErmArray:
    """Independent motor state per patch (canonical patch order). Every public operation is atomic."""

    def __init__(self, n: int, params: ErmParams, t_us: int = 0):
        if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
            raise ValueError("need a positive integer number of channels")
        params = _admit_params(params)  # validated once before any channel exists; each channel keeps it (frozen)
        self.channels = [ErmChannel(params, t_us) for _ in range(n)]

    @property
    def t_us(self) -> int:
        """The latest channel time (channels may differ if they were driven individually)."""
        return max(c.t_us for c in self.channels)

    # ---------------------------------------------------------------- validation (no mutation)
    def work_bound(self, t_us: int) -> int:
        """Conservative total segments to advance every channel to t_us. Raises if any channel is ahead of t_us."""
        t_us = _time(t_us)
        ahead = [i for i, c in enumerate(self.channels) if c.t_us > t_us]
        if ahead:
            raise ValueError(f"channel(s) {ahead} are already past {t_us} us; time must not decrease")
        return sum(c.work_bound(t_us) for c in self.channels)

    def _check(self, t_us: int, max_segments) -> int:
        t_us = _time(t_us)
        cap = _cap(max_segments)
        bound = self.work_bound(t_us)
        if cap is not None and bound > cap:
            raise ValueError(f"advance needs up to {bound} pattern segments across channels (> max_segments {cap})")
        return t_us

    def _atomic(self, fn) -> None:
        snaps = [c._snapshot() for c in self.channels]
        try:
            fn()
        except BaseException:
            for c, snap in zip(self.channels, snaps):
                c._restore(snap)
            raise

    # ---------------------------------------------------------------- operations
    def advance_to(self, t_us: int, max_segments: Optional[int] = None) -> None:
        t_us = self._check(t_us, max_segments)

        def run():
            for c in self.channels:
                c._advance(t_us)  # private path: validated above; this array transaction covers every channel
        self._atomic(run)

    def apply(self, t_us: int, commands: Sequence, max_segments: Optional[int] = None) -> None:
        """Apply one command per channel (TactileCommand, WireCommand or None) at t_us: all or nothing."""
        if isinstance(commands, (str, bytes)) or len(commands) != len(self.channels):
            raise ValueError(f"need exactly one command per channel ({len(self.channels)})")
        plan = [_plan_command(c) for c in commands]  # every command validated before any mutation
        t_us = self._check(t_us, max_segments)

        def run():
            for c, (off, duty, spec) in zip(self.channels, plan):
                c._command(t_us, off, duty, spec)  # admitted by _plan_command; time checked by _check
        self._atomic(run)

    def apply_wire_states(self, t_us: int, states: Sequence[int], mapping: ExperimentalMapping,
                          max_segments: Optional[int] = None) -> None:
        """Receiver-side application: decode every wire state under ``mapping`` first, then apply (all or nothing)."""
        if not isinstance(mapping, ExperimentalMapping):
            raise TypeError("an ExperimentalMapping is required to decode wire states")
        mapping = mapping.revalidated()
        if isinstance(states, (str, bytes)) or len(states) != len(self.channels):
            raise ValueError(f"need exactly one wire state per channel ({len(self.channels)})")
        self.apply(t_us, [mapping.command_for_wire_state(s) for s in states], max_segments)

    def apply_result(self, t_us: int, result, max_segments: Optional[int] = None) -> None:
        """Direct application of a TactileFrameResult through the SAME path as the receiver: the result is fully
        re-validated, its canonical experimental batch is exported (refused if any patch has no command, or there
        is no mapping) and applied with apply_wire_states under the embedded mapping. All or nothing."""
        r = result.revalidated()
        if r.grid_rows * r.grid_cols != len(self.channels):
            raise ValueError(f"a {r.grid_rows}x{r.grid_cols} result does not match {len(self.channels)} motors")
        check_layout(r.grid_rows, r.grid_cols, r.patches, "motor application")
        states = r.experimental_wire_states()  # the authoritative actionability check (canonical patch order)
        self.apply_wire_states(t_us, states, r.mapping, max_segments)

    def snapshot(self) -> list[dict]:
        return [c.sample() for c in self.channels]

    MAX_TRACE_POINTS = 100_000

    def trace(self, times_us: Sequence[int], max_segments: Optional[int] = None) -> list[list[dict]]:
        """Advance through ``times_us`` and return a snapshot at each time. On success the array is left at the final
        time (the established behaviour); snapshots are independent dicts that keep their historical values.

        Contract: a finite list/tuple/range of at most MAX_TRACE_POINTS integer times in 0..2^63-1, non-decreasing
        (a repeated time is a zero-length step and repeats the snapshot), the first not earlier than any channel.
        ``max_segments`` bounds the WHOLE trace. Everything is validated before any change, and the trace runs as one
        transaction: any failure restores every channel and returns nothing."""
        if not isinstance(times_us, (list, tuple, range)):
            raise TypeError("trace takes a finite list, tuple or range of integer times")
        n = _sequence_len(times_us)  # exact even when len() itself would overflow (huge range); nothing materialised
        if n > self.MAX_TRACE_POINTS:
            raise ValueError(f"trace of {n} points exceeds MAX_TRACE_POINTS ({self.MAX_TRACE_POINTS})")
        times = [_time(t) for t in times_us]
        cap = _cap(max_segments)
        if not times:
            return []
        if any(b < a for a, b in zip(times, times[1:])):
            raise ValueError("trace times must be non-decreasing")
        total = self.work_bound(times[0])  # also rejects a first time earlier than any channel
        for c in self.channels:  # pattern/off do not change during a trace: per-step bounds are exact to compute
            for a, b in zip(times, times[1:]):
                total += 1 if c.off else _segments_bound(c.pattern, b - a)
        if cap is not None and total > cap:
            raise ValueError(f"trace needs up to {total} pattern segments in total (> max_segments {cap})")
        out: list[list[dict]] = []

        def run():
            for t in times:
                for c in self.channels:
                    c._advance(t)  # private path: the whole sequence was validated above
                out.append(self.snapshot())
        self._atomic(run)
        return out

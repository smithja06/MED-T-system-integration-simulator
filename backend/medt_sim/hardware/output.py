"""Phase 6A dual-PCA9685 output stage (MODELED hardware layer between receiver-applied commands and the ERM model).

Chain (one integrated session, experimental24, output ``dual_pca9685``)::

    receiver-applied WireCommand (duty, pattern, off)        -> the EXISTING ErmArray ("command model", unchanged)
    requested drive(t) = duty if gate_on(t) else 0            (the existing pattern/expiry/off semantics, read only)
    modeled ESP32 driver writes changed channels over I2C     -> DualPca9685 registers (12-bit, prescaler carrier)
    effective PWM output (after quantization, OE, sleep)      -> a SECOND ErmArray driven by that output
                                                                 (the same ERM model; no second implementation)

The PWM carrier (one per controller) is not the tactile pattern: pattern edges change the requested duty, which is
written to the controller; the carrier only sets the PWM period. The driven motors see the effective duty as an
averaged continuous drive held until the next register change (the chip holds its registers; ERM command expiry is
applied by the command model, whose expiry edge becomes a write of 0). Driver polarity is ASSUMED active-high (the
real MOSFET module polarity is unknown). Effective duty is not vibration intensity; nothing here is calibrated.
"""
from __future__ import annotations

from typing import Optional

from ..tactile.contracts import PatternSpec
from ..tactile.erm import ErmArray, ErmParams
from .pca9685 import DualPca9685, patch_location

CONTINUOUS = PatternSpec(kind="continuous")


class PcaOutputStage:
    def __init__(self, settings, motor: ErmParams, present: tuple[bool, bool] = (True, True), t_us: int = 0):
        self.hw = DualPca9685(settings, present)
        # the PCA holds its output: the driven motors have no command expiry of their own
        self.driven = ErmArray(24, ErmParams(**{**motor.model_dump(), "command_timeout_us": None}), t_us=t_us)
        self.t_us = t_us
        self.init_done_us = self.hw.init(t_us)
        self.pending: list[tuple[int, int]] = []  # (effect time, patch) not yet pushed into the driven motors
        self.writes = 0
        self.undefined_outputs = 0

    # --------------------------------------------------------------- requested drive from the command model
    @staticmethod
    def requested(ch, t_us: int) -> float:
        return ch.duty if ch.gate_on(t_us) else 0.0

    def _write(self, intent: ErmArray, t_us: int) -> None:
        duties = {p: self.requested(ch, t_us) for p, ch in enumerate(intent.channels)}
        _, out = self.hw.set_duties(max(t_us, self.init_done_us), duties)
        self.writes += 1
        for p, t_eff, ok in out:
            if ok:
                self.pending.append((t_eff, p))

    def sync(self, intent: ErmArray, t_us: int) -> None:
        """Process every requested-drive edge in (self.t_us, t_us] with the command model's CURRENT state (call before
        a new command is applied at t_us, and at sampling times)."""
        while self.t_us < t_us:
            nbs = [nb for ch in intent.channels if (nb := ch._next_boundary(self.t_us)) is not None]
            nb = min(nbs) if nbs else None
            if nb is None or nb > t_us:
                self.t_us = t_us
                break
            self.t_us = nb
            self._write(intent, nb)
        self._drive(t_us)

    def after_command(self, intent: ErmArray, t_us: int) -> None:
        self.t_us = max(self.t_us, t_us)
        self._write(intent, t_us)
        self._drive(t_us)

    def _drive(self, t_us: int) -> None:
        """Push register changes whose effect time has passed into the driven motors, in time order."""
        due = sorted(x for x in self.pending if x[0] <= t_us)
        self.pending = [x for x in self.pending if x[0] > t_us]
        for t_eff, p in due:
            ch = self.driven.channels[p]
            eff = self.hw.effective(p)
            if eff is None:  # high impedance: the drive is undefined -> reported; the model does not guess a value
                self.undefined_outputs += 1
                continue
            ch.command(max(t_eff, ch.t_us), eff, CONTINUOUS)  # the same ERM model, driven by the effective output
        if t_us >= self.driven.t_us:
            self.driven.advance_to(t_us)

    def refresh_outputs(self, t_us: int) -> None:
        """Re-evaluate every channel's effective output (after OE / presence / recovery changes)."""
        for p in range(24):
            self.pending.append((max(t_us, self.driven.t_us), p))
        self._drive(max(t_us, self.driven.t_us))

    # --------------------------------------------------------------- views
    def channel(self, p: int, omega_max: float) -> dict:
        ch = self.driven.channels[p]
        return {**self.hw.channel_view(p), "speed_norm": round(ch.omega_rpm / omega_max, 4),
                "omega_rpm": round(ch.omega_rpm, 1)}

    def snapshot(self, omega_max: float) -> dict:
        return {**self.hw.snapshot(), "channels": [self.channel(p, omega_max) for p in range(24)],
                "writes": self.writes, "undefined_outputs": self.undefined_outputs,
                "t_us": self.driven.t_us,
                "assumptions": ["driver input active-high (unverified)",
                                "effective duty drives the existing ERM model as an averaged drive",
                                "I2C durations are modeled from the transaction structure, not measured"]}


def location(patch: int) -> tuple[int, int]:
    return patch_location(patch)

"""Phase 6A virtual PCA9685 (focused register-level subset) and a transaction-level I2C bus model.

Reference: NXP PCA9685 product data sheet (https://www.nxp.com/docs/en/data-sheet/PCA9685.pdf). Modeled subset:

  * registers MODE1 (0x00), MODE2 (0x01), LEDn_ON_L/H, LEDn_OFF_L/H (0x06 + 4n), ALL_LED_ON/OFF (0xFA-0xFD), PRE_SCALE
    (0xFE); power-on defaults MODE1 = 0x11 (SLEEP, ALLCALL), MODE2 = 0x04 (OUTDRV totem pole), PRE_SCALE = 0x1E;
  * MODE1.AI auto-increment for burst writes; PRE_SCALE writes are ignored unless MODE1.SLEEP = 1 (data sheet: the
    prescaler can only be set in sleep mode);
  * prescale = round(osc / (4096 * f)) - 1, legal range 3..255; effective carrier = osc / (4096 * (prescale + 1));
  * 12-bit ON/OFF counters (0..4095; 4096 is NOT a counter value: full on / full off are bit 4 of LEDn_ON_H / OFF_H,
    and full off has precedence over full on); duty = ((OFF - ON) mod 4096) / 4096; ON == OFF is modeled as off;
  * output enable (OE pin, active LOW) with MODE2.OUTNE: 00 -> outputs 0 (default), 01 -> 1 with OUTDRV totem pole
    (high impedance with open drain), 1x -> high impedance; MODE2.INVRT inverts the output;
  * while MODE1.SLEEP = 1 the oscillator is off: no PWM is produced (modeled output 0);
  * channel state persists until written; a software reset (general call SWRST) restores the defaults.

Not modeled (documented, unsupported): RESTART sequencing and the 500 us oscillator start-up delay (reported, not
enforced), EXTCLK, sub-addresses / ALLCALL addressing, OCH = 1 (output change on ACK; every write here takes effect
at the transaction's STOP, the OCH = 0 default), the phase offset's effect on simultaneous switching, electrical
output levels, current, rise times and oscillator tolerance.

I2C timing (MODELED, never measured): a write of n data bytes after the address and register bytes costs
9 * (2 + n) bit times plus 2 for START/STOP at the configured bus speed; an address NACK costs 9 + 2 bit times.
Transactions are serialised on one bus. No clock stretching, bus capacitance or ESP32 driver overhead is modeled.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Callable, Optional

MODE1, MODE2, LED0, ALL_LED, PRE_SCALE = 0x00, 0x01, 0x06, 0xFA, 0xFE
M1_RESTART, M1_AI, M1_SLEEP, M1_ALLCALL = 0x80, 0x20, 0x10, 0x01
M2_INVRT, M2_OCH, M2_OUTDRV = 0x10, 0x08, 0x04
FULL = 0x10  # bit 4 of LEDn_ON_H / LEDn_OFF_H
COUNTS = 4096
PRESCALE_MIN, PRESCALE_MAX = 3, 255
CHANNELS = 16
RESERVED_ADDRESSES = frozenset({0x70})  # default ALLCALL address (sub-addresses are disabled by default)
OSC_STARTUP_US = 500  # data sheet: oscillator start-up after leaving sleep (reported only)


def prescale_for(carrier_hz: float, osc_hz: float = 25_000_000.0) -> int:
    """Data sheet equation (round to nearest). Raises if the request needs a prescaler outside 3..255."""
    if not carrier_hz > 0:
        raise ValueError("carrier frequency must be positive")
    pre = round(osc_hz / (COUNTS * carrier_hz)) - 1
    if not PRESCALE_MIN <= pre <= PRESCALE_MAX:
        lo, hi = effective_carrier_hz(PRESCALE_MAX, osc_hz), effective_carrier_hz(PRESCALE_MIN, osc_hz)
        raise ValueError(f"carrier {carrier_hz:g} Hz needs prescale {pre}, outside {PRESCALE_MIN}..{PRESCALE_MAX} "
                         f"(about {lo:.1f}-{hi:.1f} Hz at {osc_hz / 1e6:g} MHz)")
    return pre


def effective_carrier_hz(prescale: int, osc_hz: float = 25_000_000.0) -> float:
    return osc_hz / (COUNTS * (prescale + 1))


def duty_to_registers(duty: float) -> bytes:
    """Requested duty (0..1) -> the four LEDn bytes (ON_L, ON_H, OFF_L, OFF_H). 0 -> full off, 1 -> full on,
    otherwise ON = 0 and OFF = round(duty * 4096) clamped to 1..4095 (never 4096)."""
    if not 0.0 <= duty <= 1.0:
        raise ValueError(f"duty must be within 0..1, got {duty!r}")
    if duty == 0.0:
        return bytes((0, 0, 0, FULL))
    if duty == 1.0:
        return bytes((0, FULL, 0, 0))
    off = min(max(round(duty * COUNTS), 1), COUNTS - 1)
    return bytes((0, 0, off & 0xFF, off >> 8))


def registers_duty(on_l: int, on_h: int, off_l: int, off_h: int) -> float:
    """PWM fraction of one channel from its four registers (before OE / INVRT / sleep)."""
    if off_h & FULL:
        return 0.0  # full off has precedence
    if on_h & FULL:
        return 1.0
    on = ((on_h & 0x0F) << 8) | on_l
    off = ((off_h & 0x0F) << 8) | off_l
    if on == off:
        return 0.0
    return ((off - on) % COUNTS) / COUNTS


class Pca9685:
    """One controller's register file (the modeled subset)."""

    def __init__(self, address: int, osc_hz: float = 25_000_000.0):
        self.address = address
        self.osc_hz = osc_hz
        self.oe_high = False  # OE pin, active low: False = outputs enabled
        self.reset()

    def reset(self) -> None:
        self.regs = bytearray(256)
        self.regs[MODE1], self.regs[MODE2], self.regs[PRE_SCALE] = 0x11, 0x04, 0x1E
        for ch in range(CHANNELS):
            self.regs[LED0 + 4 * ch + 3] = FULL  # power-on: LEDn_OFF_H bit 4 set (full off)
        self.ignored_prescale_writes = 0

    def write(self, reg: int, data: bytes) -> None:
        """Register write (register auto-increment when MODE1.AI is set; otherwise every byte hits ``reg``)."""
        ai = bool(self.regs[MODE1] & M1_AI)
        for i, b in enumerate(data):
            r = (reg + i) & 0xFF if ai else reg
            if r == PRE_SCALE and not self.regs[MODE1] & M1_SLEEP:
                self.ignored_prescale_writes += 1  # data sheet: writes to PRE_SCALE are blocked when SLEEP = 0
                continue
            if ALL_LED <= r <= ALL_LED + 3:
                for ch in range(CHANNELS):
                    self.regs[LED0 + 4 * ch + (r - ALL_LED)] = b
                continue
            if r == PRE_SCALE and b < PRESCALE_MIN:
                b = PRESCALE_MIN  # data sheet: the hardware forces a minimum value of 3
            self.regs[r] = b

    @property
    def prescale(self) -> int:
        return self.regs[PRE_SCALE]

    @property
    def carrier_hz(self) -> float:
        return effective_carrier_hz(self.prescale, self.osc_hz)

    @property
    def sleeping(self) -> bool:
        return bool(self.regs[MODE1] & M1_SLEEP)

    def pwm_duty(self, ch: int) -> float:
        b = LED0 + 4 * ch
        return registers_duty(*self.regs[b:b + 4])

    def output(self, ch: int) -> Optional[float]:
        """Fraction of time the pin is driven HIGH; None = high impedance (undefined drive)."""
        m2 = self.regs[MODE2]
        if self.oe_high:
            outne = m2 & 0x03
            if outne == 0:
                return 0.0
            if outne == 1 and m2 & M2_OUTDRV:
                return 1.0
            return None
        if self.sleeping:
            return 0.0
        d = self.pwm_duty(ch)
        return 1.0 - d if m2 & M2_INVRT else d

    def counts(self, ch: int) -> dict:
        b = LED0 + 4 * ch
        on_l, on_h, off_l, off_h = self.regs[b:b + 4]
        return {"on": ((on_h & 0x0F) << 8) | on_l, "off": ((off_h & 0x0F) << 8) | off_l,
                "full_on": bool(on_h & FULL), "full_off": bool(off_h & FULL)}


@dataclass
class Transaction:
    seq: int
    address: int
    register: int
    n_data: int
    start_us: int
    end_us: int
    ok: bool
    error: Optional[str] = None


@dataclass
class I2cBus:
    """Serialised, addressed writes with modeled durations and bounded, configurable failure injection."""
    hz: int = 400_000
    devices: dict = field(default_factory=dict)  # address -> Pca9685 (absent = no ACK)
    fail_transactions: set = field(default_factory=set)  # transaction sequence numbers to fail (injection)
    fail_addresses: set = field(default_factory=set)  # addresses that NACK (non-responding controller)
    busy_until_us: int = 0
    seq: int = 0
    stats: dict = field(default_factory=lambda: {"transactions": 0, "ok": 0, "nack": 0, "data_bytes": 0,
                                                 "busy_us": 0})
    log: list = field(default_factory=list)
    log_max: int = 64
    # Phase 6A.1: when set, an acknowledged write is NOT applied to the device at call time but handed to this
    # callback with its STOP time (``defer(end_us, address, device, register, data)``); the owner applies it then.
    defer: Optional[Callable] = None

    def bit_us(self, bits: int) -> int:
        return max(1, -(-bits * 1_000_000 // self.hz))  # ceil to integer microseconds

    def write(self, t_us: int, address: int, register: int, data: bytes) -> Transaction:
        start = max(t_us, self.busy_until_us)
        self.seq += 1
        dev = self.devices.get(address)
        failed = dev is None or address in self.fail_addresses or self.seq in self.fail_transactions
        if failed:
            end = start + self.bit_us(9 + 2)
            why = "no device acknowledged the address" if dev is None else \
                "controller not responding (injected NACK)" if address in self.fail_addresses else \
                "transaction failure (injected)"
            tx = Transaction(self.seq, address, register, len(data), start, end, False, why)
            self.stats["nack"] += 1
        else:
            end = start + self.bit_us(9 * (2 + len(data)) + 2)
            if self.defer is not None:
                self.defer(end, address, dev, register, bytes(data))  # applied at the STOP by the owner
            else:
                dev.write(register, data)  # takes effect at the STOP (OCH = 0)
            tx = Transaction(self.seq, address, register, len(data), start, end, True)
            self.stats["ok"] += 1
            self.stats["data_bytes"] += len(data)
        self.stats["transactions"] += 1
        self.stats["busy_us"] += end - start
        self.busy_until_us = end
        self.log.append(tx)
        if len(self.log) > self.log_max:
            del self.log[0]
        return tx


def patch_location(patch: int) -> tuple[int, int]:
    """Canonical patch index (4*r + c) -> (controller index, channel). Patches 0-15 -> A 0-15, 16-23 -> B 0-7."""
    if not 0 <= patch < 24:
        raise ValueError(f"patch index {patch} outside 0..23")
    return patch // CHANNELS, patch % CHANNELS


class DualPca9685:
    """The modeled ESP32-side output driver for 2x PCA9685 (24 used channels, controller B channels 8-15 spare).

    ``set_duties`` writes only changed channels, as auto-increment bursts of contiguous channels per controller. A
    failed write changes nothing on the chip: the requested value is recorded as NOT applied and the channel keeps its
    previously applied PWM ('hold', what the chip itself does). ``failure_policy = 'disable_outputs'`` is an explicit
    CONTROLLER policy that de-asserts that controller's OE after a failure; it is not PCA9685 behaviour, and nothing
    here guarantees that physical motors stop on a communication failure.

    Phase 6A.1, timing: register writes and OE changes are EVENTS applied to the chips at their effective times
    (an I2C write at its STOP, a GPIO OE change at its time), in time order, by ``advance(t)``. Every applied event
    appends the resulting effective output of each channel whose output changed to ``transitions`` (time, patch,
    effective duty or None for high impedance): that stream, not the chips' latest state, is what drives the motor
    model. Chip state and diagnostics always describe the time last advanced to.
    """

    def __init__(self, settings, present: tuple[bool, bool] = (True, True)):
        self.s = settings
        self.addresses = (settings.address_a, settings.address_b)
        self.chips = tuple(Pca9685(a, settings.oscillator_hz) for a in self.addresses)
        self.events: list = []  # heap of (t_us, seq, kind, payload)
        self._evseq = 0
        self.transitions: list[tuple[int, int, Optional[float]]] = []
        self.t_us = 0  # time the chips' state describes
        self.bus = I2cBus(hz=settings.i2c_hz, defer=self._defer_write)
        self.present = list(present)
        self._attach()
        self.prescale = prescale_for(settings.carrier_hz, settings.oscillator_hz)
        self.requested = [0.0] * 24
        self.applied_ok = [True] * 24
        self.initialised = [False, False]
        self.status = ["uninitialised", "uninitialised"]
        self.last_error: list[Optional[str]] = [None, None]
        self.failed_writes = 0

    # --------------------------------------------------------------- event stream (Phase 6A.1)
    def _push(self, t_us: int, kind: str, payload) -> None:
        self._evseq += 1
        heapq.heappush(self.events, (t_us, self._evseq, kind, payload))

    def _defer_write(self, end_us: int, address: int, dev, register: int, data: bytes) -> None:
        self._push(end_us, "write", (self.addresses.index(address), dev, register, data))

    def advance(self, t_us: int) -> None:
        """Apply every event with effective time <= t_us in order, recording output transitions."""
        while self.events and self.events[0][0] <= t_us:
            te, _, kind, pl = heapq.heappop(self.events)
            ctl = pl[0]
            before = [self.effective(p) for p in self._patches(ctl)]
            if kind == "write":
                _, dev, register, data = pl
                dev.write(register, data)
            elif kind == "oe":
                self.chips[ctl].oe_high = pl[1]
            elif kind == "reset":
                self.chips[ctl].reset()
            for p, b in zip(self._patches(ctl), before):
                e = self.effective(p)
                if e != b:
                    self.transitions.append((te, p, e))
        self.t_us = max(self.t_us, t_us)

    def drain_transitions(self) -> list[tuple[int, int, Optional[float]]]:
        out, self.transitions = self.transitions, []
        return out

    @staticmethod
    def _patches(ctl: int) -> range:
        return range(ctl * CHANNELS, min(24, (ctl + 1) * CHANNELS))

    def _attach(self) -> None:
        self.bus.devices = {a: c for a, c, p in zip(self.addresses, self.chips, self.present) if p}

    def set_present(self, idx: int, present: bool) -> None:
        self.present[idx] = present
        self._attach()

    def init(self, t_us: int) -> int:
        """Initialisation per controller: sleep + AI, prescaler, wake (totem pole), all channels full off."""
        t = t_us
        for i, a in enumerate(self.addresses):
            steps = [(MODE1, bytes((M1_SLEEP | M1_AI,))), (PRE_SCALE, bytes((self.prescale,))),
                     (MODE1, bytes((M1_AI,))), (MODE2, bytes((M2_OUTDRV,))), (ALL_LED, bytes((0, 0, 0, FULL)))]
            ok = True
            for reg, data in steps:
                tx = self.bus.write(t, a, reg, data)
                t = tx.end_us
                if not tx.ok:
                    ok, self.last_error[i] = False, tx.error
                    break
            self.initialised[i] = ok
            self.status[i] = "ready" if ok else "init_failed"
            if ok:
                self.last_error[i] = None
        for p in range(24):
            if self.initialised[p // CHANNELS]:
                self.requested[p], self.applied_ok[p] = 0.0, True
        return t

    def recover(self, t_us: int) -> int:
        """Reinitialisation after a fault: software reset of every responding chip, then ``init``; OE re-enabled.
        All of it takes effect at its modeled time (events), never retroactively: OE (a GPIO) at t_us; the software
        reset (an I2C transaction) after any write already queued on the bus, so it cannot overtake one."""
        t_reset = max(t_us, self.bus.busy_until_us)
        for i, p in enumerate(self.present):
            if p:
                self._push(t_reset, "reset", (i,))
            self._push(t_us, "oe", (i, False))
        return self.init(t_reset)

    def set_oe(self, enabled: bool, idx: Optional[int] = None, t_us: Optional[int] = None) -> None:
        """OE (GPIO, active low) for one or both controllers at ``t_us`` (default: the time last advanced to)."""
        t = self.t_us if t_us is None else t_us
        for i in range(2):
            if idx is None or i == idx:
                self._push(t, "oe", (i, not enabled))
        if t_us is None:
            self.advance(t)

    def set_duties(self, t_us: int, duties: dict[int, float]) -> tuple[int, list[tuple[int, int, bool]]]:
        """Write the changed channels. Returns (bus time after the writes, [(patch, effect time, ok)])."""
        changes: dict[int, list[int]] = {0: [], 1: []}
        for p, d in sorted(duties.items()):
            if d != self.requested[p] or not self.applied_ok[p]:
                self.requested[p] = d
                changes[p // CHANNELS].append(p)
        t, out = t_us, []
        for ctl, ps in changes.items():
            runs: list[list[int]] = []
            for p in ps:
                if runs and p == runs[-1][-1] + 1:
                    runs[-1].append(p)
                else:
                    runs.append([p])
            for run in runs:
                ch0 = run[0] % CHANNELS
                data = b"".join(duty_to_registers(self.requested[p]) for p in run)
                tx = self.bus.write(t, self.addresses[ctl], LED0 + 4 * ch0, data)
                t = tx.end_us
                for p in run:
                    self.applied_ok[p] = tx.ok
                    out.append((p, tx.end_us, tx.ok))
                if not tx.ok:
                    self.failed_writes += 1
                    self.status[ctl], self.last_error[ctl] = "write_failed", tx.error
                    if self.s.failure_policy == "disable_outputs":
                        # explicit controller policy (OE GPIO, not over I2C), effective when the failure is detected
                        self._push(tx.end_us, "oe", (ctl, True))
                elif self.status[ctl] == "write_failed":
                    self.status[ctl] = "ready"
        return t, out

    def effective(self, patch: int) -> Optional[float]:
        ctl, ch = patch_location(patch)
        return self.chips[ctl].output(ch)

    def channel_view(self, patch: int) -> dict:
        ctl, ch = patch_location(patch)
        chip = self.chips[ctl]
        return {"patch": patch, "controller": "AB"[ctl], "address": f"0x{self.addresses[ctl]:02X}", "channel": ch,
                "requested_duty": self.requested[patch], "applied": self.applied_ok[patch],
                "effective_duty": chip.output(ch), **chip.counts(ch)}

    def snapshot(self) -> dict:
        ctls = []
        for i, c in enumerate(self.chips):
            ctls.append({"name": "AB"[i], "address": f"0x{self.addresses[i]:02X}", "present": self.present[i],
                         "status": self.status[i], "initialised": self.initialised[i], "error": self.last_error[i],
                         "output_enabled": not c.oe_high, "sleeping": c.sleeping, "prescale": c.prescale,
                         "effective_carrier_hz": round(c.carrier_hz, 3),
                         "spare_channels": list(range(8, 16)) if i == 1 else []})
        return {"controllers": ctls, "requested_carrier_hz": self.s.carrier_hz, "prescale": self.prescale,
                "effective_carrier_hz": round(effective_carrier_hz(self.prescale, self.s.oscillator_hz), 3),
                "i2c": {"hz": self.bus.hz, **self.bus.stats, "failed_writes": self.failed_writes,
                        "last": [vars(t) for t in self.bus.log[-8:]]},
                "failure_policy": self.s.failure_policy,
                "model_t_us": self.t_us, "pending_events": len(self.events),
                "note": "Modeled register/transaction behaviour; bus times are modeled, not measured. A failed write "
                        "is never shown as an applied output."}

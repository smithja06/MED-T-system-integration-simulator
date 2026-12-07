"""Receivers for the comms runtime.

* ``NativeLegacyReceiver``: PRODUCTION FIRMWARE (native build). The unchanged 16-patch ESP32 LED sketch runs in a
  session-owned subprocess (native_host.py). What is observable comes from the firmware itself: its decoded
  ``depthGrid``/``brightnessGrid`` and its GPIO/PCA9685 writes. The sketch rejects silently, so any rejection
  REASON shown for this receiver is HOST-INFERRED by v1.decode_frame and labelled that way.

* ``Experimental24Receiver``: "Experimental 24-patch compatibility receiver — not production ESP32-S3 firmware".
  It is a SIMULATOR-SPECIFIC Python receiver for the intended 6x4 system. It applies the same V1 framing checks as the
  sketch (buffer bound, COBS, version, length, patch count 24, CRC, nibble validity), keeps the last valid state
  on rejection, and exposes decoded canonical row-major 6x4 states. It produces no motor/GPIO output: ERM modelling
  is Phase 4. Its rejection reasons are its own (exact for this receiver).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import v1
from .native_host import NativeFirmwareHost
from .uart import Arrival

RXV_CHUNK = 512  # bytes per RXV request (keeps each IPC line far below the host's 16 KiB limit)

EXPERIMENTAL_LABEL = "Experimental 24-patch compatibility receiver — not production ESP32-S3 firmware"
NATIVE_LABEL = "Production ESP32 LED firmware (unchanged sketch, native build, mock HAL) — 16 patches only"
INTENSITY = {0: 25, 1: 60, 2: 100}


@dataclass
class FrameVerdict:
    accepted: bool
    reason: Optional[str]
    reason_basis: str  # "receiver" (exact) | "host_inferred" (native: sketch exposes no reason)
    decoded: Optional[v1.Decoded]
    complete_at_us: float


class Experimental24Receiver:
    kind = "experimental24"
    label = EXPERIMENTAL_LABEL
    patches = 24
    rows, cols = 6, 4

    def __init__(self, valid_nibbles=v1.FIRMWARE_ACCEPTED_NIBBLES):
        raw_size = 5 + self.patches // 2  # 17
        self.deframer = v1.StreamDeframer(max_encoded=raw_size + 1)
        self.states: list[int] = [0] * self.patches  # last valid (initial 0 like the sketch)
        self.applied_frames = 0
        # Phase 4B: the nibble set this receiver accepts. Default: the nine legacy nibbles (Phase 3 behaviour). An
        # integrated session pins it to the wire states of its experimental mapping (the receiver-side contract).
        self.valid_nibbles = tuple(valid_nibbles)

    def feed(self, arrivals: list[Arrival], baud: int) -> list[tuple[Arrival, FrameVerdict]]:
        """Phase 3.1: byte-level delivery. Called only with bytes that have ARRIVED (VirtualUart.advance). A frame is
        decoded and applied at the exact arrival time of its delimiter byte; the verdict belongs to that byte's
        packet."""
        out = []
        for a in arrivals:
            for enc, overflow in self.deframer.feed(bytes([a.value])):
                t = a.at_q / baud
                if overflow:
                    out.append((a, FrameVerdict(False, overflow, "receiver", None, t)))
                    continue
                d = v1.decode_frame(enc, expected_patches=self.patches, valid=self.valid_nibbles)
                if d.accepted:
                    self.states = list(d.states)
                    self.applied_frames += 1
                out.append((a, FrameVerdict(d.accepted, d.reason, "receiver", d, t)))
        return out

    def deliver(self, data: bytes, complete_at_us: float) -> list[FrameVerdict]:
        """Whole-chunk delivery (unit tests only; the runtime uses ``feed``)."""
        out = []
        for enc, overflow in self.deframer.feed(data):
            if overflow:
                out.append(FrameVerdict(False, overflow, "receiver", None, complete_at_us))
                continue
            d = v1.decode_frame(enc, expected_patches=self.patches, valid=self.valid_nibbles)
            if d.accepted:
                self.states = list(d.states)
                self.applied_frames += 1
            out.append(FrameVerdict(d.accepted, d.reason, "receiver", d, complete_at_us))
        return out

    def snapshot(self) -> dict:
        legacy = set(v1.LEGACY_VALID_STATES)  # legacy LED semantics exist only for the nine legacy nibbles (Phase 4B:
        # a pinned experimental nibble set may contain others, whose meaning comes from the mapping, not from here)
        return {"states": list(self.states), "rows": self.rows, "cols": self.cols, "applied_frames": self.applied_frames,
                "intensity_percent": [INTENSITY[s & 3] if s in legacy else None for s in self.states],
                "blink_level": [s >> 2 if s in legacy else None for s in self.states],
                "output_note": "No motor model in this workspace (see the Integrated pipeline)."}


class NativeLegacyReceiver:
    kind = "legacy16"
    label = NATIVE_LABEL
    patches = 16
    rows, cols = 4, 4

    def __init__(self, host: NativeFirmwareHost):
        self.host = host
        self.diag = v1.StreamDeframer(max_encoded=5 + 8 + 1)  # mirrors encodedPacketSize = 14 (host-side diagnosis)
        self.last: Optional[dict] = None
        self.fed = 0  # bytes handed to the firmware so far (the firmware has consumed fed - rx_pending)

    def feed(self, arrivals: list[Arrival], baud: int) -> list[tuple[int, Arrival, FrameVerdict]]:
        """Phase 3.1: queue ARRIVED bytes in the firmware with their exact integer arrival times, plus host-side
        diagnosis. Returns (global byte index of the delimiter, delimiter arrival, host-inferred verdict). The
        verdict is NOT a firmware decode: the caller resolves it only once the firmware has consumed that byte."""
        for i in range(0, len(arrivals), RXV_CHUNK):
            chunk = arrivals[i:i + RXV_CHUNK]
            self.host.rx_at(bytes(a.value for a in chunk), [a.at_us for a in chunk])
        out = []
        for i, a in enumerate(arrivals):
            for enc, overflow in self.diag.feed(bytes([a.value])):
                t = a.at_q / baud
                if overflow:
                    out.append((self.fed + i, a, FrameVerdict(False, overflow, "host_inferred", None, t)))
                    continue
                d = v1.decode_frame(enc, expected_patches=self.patches)
                out.append((self.fed + i, a, FrameVerdict(d.accepted, d.reason, "host_inferred", d, t)))
        self.fed += len(arrivals)
        return out

    @property
    def consumed(self) -> int:
        """Bytes the firmware has actually read (observable from its RX queue after a RUN)."""
        return self.fed - (self.last["rx_pending"] if self.last is not None else 0)

    def deliver(self, data: bytes, t0_us: float, byte_us: float, complete_at_us: float) -> list[FrameVerdict]:
        """Queue the bytes in the firmware with their virtual arrival times, plus host-side diagnosis."""
        self.host.rx(int(t0_us), byte_us, data)
        out = []
        for enc, overflow in self.diag.feed(data):
            if overflow:
                out.append(FrameVerdict(False, overflow, "host_inferred", None, complete_at_us))
                continue
            d = v1.decode_frame(enc, expected_patches=self.patches)
            out.append(FrameVerdict(d.accepted, d.reason, "host_inferred", d, complete_at_us))
        return out

    def run_until(self, until_us: int) -> dict:
        self.last = self.host.run(until_us)
        return self.last

    def snapshot(self) -> Optional[dict]:
        if self.last is None:
            return None
        r = self.last
        return {"depth": r["depth"], "blink": r["blink"], "led_on": r["led_on"], "now_us": r["now_us"],
                "window_us": r["window_us"], "loops": r["loops"], "events": r["events"], "tail": r["tail"][-16:],
                "rx_pending": r["rx_pending"], "input_index": r["input_index"], "discarding": r["discarding"],
                "mapping_note": "Wire index p is shown on physical LED (row r, col c) with p = r + 4*c (sketch line 161)."}

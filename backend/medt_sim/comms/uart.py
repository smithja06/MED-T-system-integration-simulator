"""Virtual UART (SIMULATOR-SPECIFIC, deterministic).

Time is a VIRTUAL microsecond timeline owned by the comms session. Nothing here sleeps. Each frame is scheduled
byte by byte at ``bits_per_byte * 1e6 / baud`` microseconds per byte (8N1: 10 bits; 115200 baud: 86.806 us/byte,
so 15 B = 1302.1 us and 19 B = 1649.3 us). These are modelled wire durations, not measured ESP32 or physical UART
timings.

Faults (seeded, reproducible; applied per frame at enqueue):
  drop      the whole frame never reaches the wire
  corrupt   one random bit of one random byte is flipped (may hit the 0x00 delimiter)
  truncate  the frame is cut at a random point (delimiter lost: a real "stuck mid-frame" case)
Bounded FIFO: frames waiting for the wire may occupy at most ``fifo_bytes``. A frame that does not fit is rejected
whole ("overflow"), and the queue is unchanged (explicit drop-newest policy).
"""
from __future__ import annotations

import random
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class UartConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)
    baud: int = Field(115200, ge=1200, le=2_000_000)
    data_bits: int = Field(8, ge=5, le=9)
    parity: bool = False
    stop_bits: int = Field(1, ge=1, le=2)
    fifo_bytes: int = Field(256, ge=19, le=65536)
    delivery_delay_us: int = Field(0, ge=0, le=1_000_000, description="Extra latency before the first bit")
    drop_probability: float = Field(0.0, ge=0, le=1)
    corrupt_probability: float = Field(0.0, ge=0, le=1)
    truncate_probability: float = Field(0.0, ge=0, le=1)
    seed: int = Field(1, ge=0)

    @property
    def bits_per_byte(self) -> int:
        return 1 + self.data_bits + (1 if self.parity else 0) + self.stop_bits

    @property
    def byte_us(self) -> float:
        return self.bits_per_byte * 1e6 / self.baud


@dataclass
class TxRecord:
    packet_seq: int
    enqueued_us: int
    wire: bytes  # bytes as transmitted (after faults)
    fault: Optional[str]
    fault_detail: Optional[str]
    start_us: Optional[float] = None  # first bit on the wire
    end_us: Optional[float] = None  # last byte received
    dropped: bool = False
    overflow: bool = False


@dataclass
class VirtualUart:
    cfg: UartConfig
    _rng: random.Random = field(init=False)
    _fifo: deque = field(default_factory=deque)  # TxRecords not yet fully on the wire
    _wire_free_us: float = 0.0
    bytes_sent: int = 0
    frames_sent: int = 0
    counts: dict = field(default_factory=lambda: {"dropped": 0, "corrupted": 0, "truncated": 0, "overflow": 0})

    def __post_init__(self):
        self._rng = random.Random(self.cfg.seed)

    def fifo_occupancy(self, now_us: float) -> int:
        return sum(len(r.wire) - self._sent_bytes(r, now_us) for r in self._fifo)

    def _sent_bytes(self, r: TxRecord, now_us: float) -> int:
        if r.start_us is None or now_us <= r.start_us:
            return 0
        return min(len(r.wire), int((now_us - r.start_us) / self.cfg.byte_us))

    def enqueue(self, packet_seq: int, wire: bytes, now_us: int) -> TxRecord:
        """Schedule a frame. Returns its record (with fault metadata and virtual wire times)."""
        self._fifo = deque(r for r in self._fifo if r.end_us is None or r.end_us > now_us)
        rec = TxRecord(packet_seq, now_us, wire, None, None)
        rng = self._rng
        if rng.random() < self.cfg.drop_probability:
            rec.fault, rec.fault_detail, rec.dropped = "drop", "frame dropped before the wire", True
            self.counts["dropped"] += 1
            return rec
        data = bytearray(wire)
        if rng.random() < self.cfg.corrupt_probability:
            i, bit = rng.randrange(len(data)), rng.randrange(8)
            data[i] ^= 1 << bit
            rec.fault, rec.fault_detail = "corrupt", f"bit {bit} of byte {i} flipped"
            self.counts["corrupted"] += 1
        if rng.random() < self.cfg.truncate_probability and len(data) > 1:
            k = rng.randrange(1, len(data))
            data = data[:k]
            rec.fault = (rec.fault + "+truncate") if rec.fault else "truncate"
            rec.fault_detail = ((rec.fault_detail + "; ") if rec.fault_detail else "") + f"cut to {k} of {len(wire)} bytes"
            self.counts["truncated"] += 1
        rec.wire = bytes(data)
        if self.fifo_occupancy(now_us) + len(rec.wire) > self.cfg.fifo_bytes:
            rec.overflow, rec.dropped, rec.fault = True, True, (rec.fault or "") + ("+" if rec.fault else "") + "overflow"
            rec.fault_detail = f"FIFO full ({self.cfg.fifo_bytes} B): frame rejected"
            self.counts["overflow"] += 1
            return rec
        start = max(float(now_us + self.cfg.delivery_delay_us), self._wire_free_us)
        rec.start_us = start
        rec.end_us = start + len(rec.wire) * self.cfg.byte_us
        self._wire_free_us = rec.end_us
        self._fifo.append(rec)
        self.bytes_sent += len(rec.wire)
        self.frames_sent += 1
        return rec

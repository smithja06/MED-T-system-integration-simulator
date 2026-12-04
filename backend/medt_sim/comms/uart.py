"""Virtual UART (SIMULATOR-SPECIFIC, deterministic).

Time is a VIRTUAL microsecond timeline owned by the comms session. Nothing here sleeps. Each frame is scheduled
byte by byte at ``bits_per_byte * 1e6 / baud`` microseconds per byte (8N1: 10 bits; 115200 baud: 86.806 us/byte,
so 15 B = 1302.1 us and 19 B = 1649.3 us). These are modelled wire durations, not measured ESP32 or physical UART
timings.

Exact arithmetic (Phase 3.1, B-01): all wire times are kept as INTEGERS in "quanta" of 1/baud microseconds
(1 us = ``baud`` quanta). One byte lasts exactly ``bits_per_byte * 1_000_000`` quanta, so byte boundaries at any
supported baud rate are exact integer comparisons: no floating-point progress, no epsilon. Byte i (0-based) of a
frame that starts at quantum S has fully arrived at S + (i+1)*byte_q. Float microsecond values are derived for
display only.

Faults (seeded, reproducible; applied per frame at enqueue):
  drop      the whole frame never reaches the wire
  corrupt   one random bit of one random byte is flipped (may hit the 0x00 delimiter)
  truncate  the frame is cut at a random point (delimiter lost: a real "stuck mid-frame" case)
Bounded FIFO: frames waiting for or on the wire may occupy at most ``fifo_bytes`` (bytes not yet fully
transmitted). A frame that does not fit is rejected whole ("overflow"), and the queue is unchanged (drop-newest).
Delivery delay: extra latency before a frame's first bit; the frame waits in the FIFO meanwhile.

Delivery (Phase 3.1, B-02): ``enqueue`` only SCHEDULES a frame. Bytes reach a receiver exclusively through
``advance(horizon_us)``, which returns, in wire order, the bytes whose arrival time is <= the horizon and that have
not been returned before. A receiver can therefore never see a byte before its scheduled arrival.

Delivery-event ownership (Phase 3.9): every delivered byte is a delivery EVENT with a stable identity ``seq`` (0, 1,
2, ... per UART, i.e. per comms session; independent of the 16-bit wire frame id). ``advance`` also retains each
event in an unacknowledged JOURNAL; the event stays owned there until the consumer calls ``acknowledge(upto)`` after
committing it to its own accounting. A consumer failure between ``advance`` and its accounting therefore cannot lose
a delivery: ``unacknowledged()`` still returns it. The journal holds at most the bytes delivered since the last
acknowledgement (bounded by the FIFO capacity per advance). The timing arithmetic is unchanged.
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
        """Display value only. Exact arithmetic uses ``byte_q`` quanta."""
        return self.bits_per_byte * 1e6 / self.baud

    @property
    def byte_q(self) -> int:
        """Exact byte duration in quanta of 1/baud microseconds."""
        return self.bits_per_byte * 1_000_000


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)


@dataclass
class TxRecord:
    packet_seq: int
    enqueued_us: int
    wire: bytes  # bytes as transmitted (after faults)
    fault: Optional[str]
    fault_detail: Optional[str]
    baud: int = 1
    start_q: Optional[int] = None  # first bit on the wire (quanta)
    end_q: Optional[int] = None  # last byte fully arrived (quanta)
    dropped: bool = False
    overflow: bool = False
    delivered: int = 0  # bytes already handed to the receiver by advance()

    @property
    def start_us(self) -> Optional[float]:
        return None if self.start_q is None else self.start_q / self.baud

    @property
    def end_us(self) -> Optional[float]:
        return None if self.end_q is None else self.end_q / self.baud

    @property
    def end_us_ceil(self) -> Optional[int]:
        """First integer microsecond at which the whole frame has arrived."""
        return None if self.end_q is None else ceil_div(self.end_q, self.baud)


@dataclass(frozen=True)
class Arrival:
    """One byte that has fully arrived at the receiver."""
    packet_seq: int
    index: int  # byte index within its frame
    last: bool  # last byte of its (possibly truncated) frame
    value: int
    at_q: int  # exact arrival (quanta)
    at_us: int  # first integer microsecond at which the byte is readable (ceil)
    seq: int = -1  # Phase 3.9: stable delivery-event identity (per UART); -1 only for hand-built test arrivals


@dataclass
class VirtualUart:
    cfg: UartConfig
    _rng: random.Random = field(init=False)
    _fifo: deque = field(default_factory=deque)  # TxRecords not yet fully delivered
    _wire_free_q: int = 0
    bytes_sent: int = 0  # bytes scheduled on the wire (accepted into the FIFO)
    frames_sent: int = 0
    bytes_delivered: int = 0
    frames_delivered: int = 0
    counts: dict = field(default_factory=lambda: {"dropped": 0, "corrupted": 0, "truncated": 0, "overflow": 0})
    events_issued: int = 0  # Phase 3.9: delivery events created so far (the next event's seq)
    _journal: deque = field(default_factory=deque)  # delivered, not yet acknowledged by the consumer

    def __post_init__(self):
        self._rng = random.Random(self.cfg.seed)

    # ----------------------------------------------------------------- exact progress
    def _sent_bytes(self, r: TxRecord, now_us: int) -> int:
        """Bytes of ``r`` fully on the wire at integer time ``now_us`` (exact)."""
        if r.start_q is None:
            return 0
        now_q = int(now_us) * self.cfg.baud
        if now_q <= r.start_q:
            return 0
        return min(len(r.wire), (now_q - r.start_q) // self.cfg.byte_q)

    def fifo_occupancy(self, now_us: int) -> int:
        """Bytes accepted into the FIFO and not yet fully transmitted at ``now_us``."""
        return sum(len(r.wire) - self._sent_bytes(r, now_us) for r in self._fifo)

    def pending(self) -> list[TxRecord]:
        return list(self._fifo)

    # ----------------------------------------------------------------- schedule
    def enqueue(self, packet_seq: int, wire: bytes, now_us: int) -> TxRecord:
        """Schedule a frame. Returns its record (fault metadata and exact virtual wire times). Delivers nothing."""
        now_us = int(now_us)
        rec = TxRecord(packet_seq, now_us, wire, None, None, baud=self.cfg.baud)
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
        start = max((now_us + self.cfg.delivery_delay_us) * self.cfg.baud, self._wire_free_q)
        rec.start_q = start
        rec.end_q = start + len(rec.wire) * self.cfg.byte_q
        self._wire_free_q = rec.end_q
        self._fifo.append(rec)
        self.bytes_sent += len(rec.wire)
        self.frames_sent += 1
        return rec

    # ----------------------------------------------------------------- enqueue transaction (Phase 3.10)
    def checkpoint(self) -> tuple:
        """Everything ``enqueue`` can change. Valid only until the next ``advance`` (the runtime takes and uses it
        inside one session-lock section, with the tick lock held, so no advance can intervene)."""
        return (self._rng.getstate(), self._wire_free_q, len(self._fifo), self.bytes_sent, self.frames_sent,
                dict(self.counts))

    def rollback(self, cp: tuple) -> None:
        """Undo the enqueues made since ``checkpoint`` (nothing was delivered in between)."""
        rng, wire_free_q, n_fifo, bytes_sent, frames_sent, counts = cp
        while len(self._fifo) > n_fifo:
            self._fifo.pop()
        self._rng.setstate(rng)
        self._wire_free_q, self.bytes_sent, self.frames_sent, self.counts = wire_free_q, bytes_sent, frames_sent, counts

    # ----------------------------------------------------------------- deliver
    def advance(self, horizon_us: int) -> list[Arrival]:
        """Return (once) every byte whose exact arrival time is <= ``horizon_us``, in wire order."""
        out: list[Arrival] = []
        bq, baud = self.cfg.byte_q, self.cfg.baud
        while self._fifo:
            r = self._fifo[0]
            upto = self._sent_bytes(r, horizon_us)
            n = len(r.wire)
            for i in range(r.delivered, upto):
                at_q = r.start_q + (i + 1) * bq
                out.append(Arrival(r.packet_seq, i, i == n - 1, r.wire[i], at_q, ceil_div(at_q, baud),
                                   self.events_issued))
                self.events_issued += 1
            self.bytes_delivered += upto - r.delivered
            r.delivered = upto
            if upto < n:
                break  # later frames start after this one ends (back-to-back ordering)
            self._fifo.popleft()
            self.frames_delivered += 1
        self._journal.extend(out)  # owned until acknowledged (Phase 3.9)
        return out

    # ----------------------------------------------------------------- delivery-event journal (Phase 3.9)
    def unacknowledged(self) -> tuple:
        """Delivery events not yet acknowledged by the consumer, in event order (immutable copy)."""
        return tuple(self._journal)

    def acknowledge(self, upto_seq: int) -> int:
        """Release every journaled event with seq < ``upto_seq`` (the consumer has committed them). Idempotent."""
        n = 0
        while self._journal and self._journal[0].seq < upto_seq:
            self._journal.popleft()
            n += 1
        return n

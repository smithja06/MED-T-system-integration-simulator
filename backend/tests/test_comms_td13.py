"""TD-13 (Phase 5B): bounded open-frame provenance under sustained truncation.

With every frame truncated (delimiter lost) the receiver's open frame spans every packet sent. The retained
provenance must stay bounded (first/last FRAME_SOURCE_KEEP identities + exact total + truncation flag) while
packet outcomes, mixed-frame semantics, accounting and recovery stay as accepted in Phase 3.10.
"""
import sys

import pytest

from medt_sim.comms.runtime import FRAME_SOURCE_KEEP, CommsEngine, FrameSources
from test_comms_phase310 import eng, invariants, need  # noqa: F401  (eng is the shared fixture)


def ledger_invariants(s):
    """The transport/accounting part of the Phase 3.10 invariants. (The shared helper also matches counters against
    the 200-entry packet history, which only holds for runs of at most 200 packets.)"""
    led, uart = s.ledger, s.uart
    outstanding = [a for a in uart.unacknowledged() if a.seq >= led.accounted]
    assert led.accounted + len(outstanding) == uart.events_issued
    assert led.bytes_delivered == led.accounted and uart.bytes_delivered == uart.events_issued
    assert led.packets_delivered == uart.frames_delivered - sum(1 for a in outstanding if a.last)
    assert s.counts["generated"] == s.packet_seq


def test_frame_sources_unit_bounded_exact_total_and_order():
    f = FrameSources()
    for q in range(10_000):
        f.add(q)
        f.add(q)  # a packet's further bytes: not a new source
    assert len(f) == 10_000 and f.truncated and f.omitted == 10_000 - 2 * FRAME_SOURCE_KEEP
    assert f.ids() == list(range(FRAME_SOURCE_KEEP)) + list(range(10_000 - FRAME_SOURCE_KEEP, 10_000))
    assert "more" in f.describe() and "(10000 packets)" in f.describe()
    small = FrameSources()
    for q in (4, 5):
        small.add(q)
    assert not small.truncated and small.ids() == [4, 5] and small == [4, 5] and small.describe() == "[4, 5]"
    c = small.copy()
    c.add(6)
    assert len(small) == 2 and len(c) == 3  # copies are independent (the pure transport step relies on it)


def _retained_bytes(fs: FrameSources) -> int:
    return sys.getsizeof(fs.head) + sys.getsizeof(fs.tail) + sum(sys.getsizeof(x) for x in fs.ids())


@pytest.mark.parametrize("profile,n", [("experimental24", 1500), ("legacy16", 400)])
def test_sustained_truncation_provenance_is_bounded_and_recovers(eng, profile, n):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10, uart={"truncate_probability": 1.0, "seed": 3})
    s = e.start()
    sizes = {}
    for i in range(n):
        e.send_once()
        if i + 1 in (50, n):
            sizes[i + 1] = (len(s.rx_frame_sources.ids()), _retained_bytes(s.rx_frame_sources))
    # bounded: the retained identities and their memory do not grow with the number of packets
    assert sizes[50][0] == sizes[n][0] == 2 * FRAME_SOURCE_KEEP
    assert sizes[n][1] <= sizes[50][1] + 64
    assert len(s.rx_frame_sources) == n and s.rx_frame_sources.truncated  # exact count kept
    assert s.counts["incomplete"] == n and s.counts["accepted"] == 0  # no fabricated decode
    # the fault clears: the next delimiter closes the giant frame; then a clean frame decodes normally
    s.uart.cfg = s.uart.cfg.model_copy(update={"truncate_probability": 0.0})
    e.send_once()
    e.send_once()
    closing, alone = s.history[-2], s.history[-1]
    ev = closing["receiver_events"][-1]
    assert ev["mixed"] is True and ev["sources_total"] == n + 1 and ev["sources_truncated"] is True
    assert len(ev["sources"]) == 2 * FRAME_SOURCE_KEEP and ev["sources"][-1] == closing["packet_seq"]
    assert closing["frame_provenance"] == "mixed" and closing["frame_sources_total"] == n + 1
    assert closing["frame_sources_truncated"] is True and len(closing["frame_sources"]) == 2 * FRAME_SOURCE_KEEP
    assert "not an independent decode of this packet" in closing["reason"] and "more" in closing["reason"]
    assert closing["result"] != "accepted" or closing["frame_provenance"] == "mixed"  # never authoritative-single
    assert alone["result"] == "accepted" and alone["frame_provenance"] == "single"
    assert alone["receiver_events"][0]["sources"] == [alone["packet_seq"]] and alone["receiver_events"][0]["mixed"] is False
    assert "sources_truncated" not in alone["receiver_events"][0]
    assert len(s.rx_frame_sources) == 0
    total = s.counts["accepted"] + s.counts["rejected"] + s.counts["incomplete"]
    assert total == n + 2  # one terminal outcome per packet
    ledger_invariants(s)
    e.stop()


def test_ordinary_attribution_unchanged(eng):
    e = eng(profile="experimental24", pattern="fill", state=10)
    s = e.start()
    for _ in range(5):
        e.send_once()
    for rec in s.history:
        ev = rec["receiver_events"][0]
        assert rec["result"] == "accepted" and rec["frame_provenance"] == "single"
        assert ev["sources"] == [rec["packet_seq"]] and "sources_total" not in ev
        assert "frame_sources_total" not in rec
    invariants(s)
    e.stop()

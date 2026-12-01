"""Phase 3 unit tests: V1 codec vs golden fixtures, state sources, virtual UART, experimental 24-patch receiver."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from medt_sim.comms import v1
from medt_sim.comms.receivers import EXPERIMENTAL_LABEL, Experimental24Receiver
from medt_sim.comms.states import StateSource, generate, patch_count, validate_states
from medt_sim.comms.uart import UartConfig, VirtualUart

ROOT = Path(__file__).resolve().parents[2]
FIX = json.loads((ROOT / "backend/medt_sim/comms/fixtures/v1_golden.json").read_text())
VALID = [c for c in FIX["cases"] if c["kind"] == "valid"]
BAD = {c["name"]: c for c in FIX["cases"] if c["kind"] == "malformed"}


# ------------------------------------------------------------------------------------------- codec
@pytest.mark.parametrize("c", VALID, ids=lambda c: c["name"])
def test_encoder_reproduces_reference_golden_bytes(c):
    allowed = (0, 4, 8) if c["encoder"] == "brightness" else v1.LEGACY_VALID_STATES
    assert v1.raw_frame(c["frame_id"], c["states"], allowed).hex() == c["raw_hex"]
    assert v1.build_packet(c["frame_id"], c["states"], allowed).hex() == c["wire_hex"]


def test_fixture_provenance_and_coverage():
    assert FIX["reference"]["commit"] == "27a34f643021676ee48dc3649eaa1326e70ffb02"
    n = {c["patch_count"] for c in VALID}
    assert n == {16, 24}
    assert any(c["raw_contains_zero"] for c in VALID) and {0, 255, 256, 65535} <= {c["frame_id"] for c in VALID}
    assert len(BAD) >= 7


def test_fixtures_match_reference_encoder_when_checkout_available():
    ref = os.environ.get("MEDT_REFERENCE_ROOT")
    if not ref:
        pytest.skip("MEDT_REFERENCE_ROOT not set (fixtures are self-contained; this re-derives them from the reference)")
    r = subprocess.run([sys.executable, "-I", str(ROOT / "scripts/generate_v1_fixtures.py"), ref, "--check"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_crc8_smbus_check_value_and_known_vectors():
    assert v1.crc8(b"123456789") == 0xF4  # catalogue check value (independent of the codec)
    assert v1.crc8(b"") == 0 and v1.crc8(b"\x00") == 0 and v1.crc8(b"\x01") == 0x07


def test_cobs_against_independent_vectors():
    # standard COBS examples (Cheshire & Baker), plus our delimiter
    assert v1.cobs_frame(b"\x00") == bytes.fromhex("010100")
    assert v1.cobs_frame(b"\x00\x00") == bytes.fromhex("01010100")
    assert v1.cobs_frame(b"\x11\x22\x00\x33") == bytes.fromhex("0311220233" + "00")
    assert v1.cobs_frame(b"\x11\x22\x33\x44") == bytes.fromhex("051122334400")
    for raw in (b"\x00", b"\x11\x22\x00\x33", bytes(range(1, 20)) + b"\x00"):
        assert v1.cobs_decode(v1.cobs_frame(raw)[:-1]) == raw


def test_state_packing_order_high_nibble_first():
    assert v1.pack_states([1, 2, 4, 5]) == bytes([0x12, 0x45])
    assert v1.unpack_states(bytes([0x12, 0x45])) == [1, 2, 4, 5]


def test_lengths_and_serialization_time():
    assert len(v1.build_packet(0, [0] * 16)) == 15 and len(v1.build_packet(0, [0] * 24)) == 19
    assert abs(v1.serialization_us(15, 115200) - 1302.08) < 0.01
    assert abs(v1.serialization_us(19, 115200) - 1649.31) < 0.01


def test_encoder_strictness():
    with pytest.raises(v1.EncodeError):
        v1.build_packet(0, [3] * 16)  # state 3 is not a legacy state
    with pytest.raises(v1.EncodeError):
        v1.build_packet(0, [0] * 15)  # odd count
    with pytest.raises(v1.EncodeError):
        v1.build_packet(65536, [0] * 16)  # wire id must be wrapped explicitly


@pytest.mark.parametrize("name,reason", [("bad_crc_bitflip", "crc"), ("bad_version_2", "version"),
                                         ("bad_patch_count_14", "length"), ("bad_nibble_3", "state"),
                                         ("bad_cobs_code", "cobs")])
def test_host_decoder_rejections(name, reason):
    wire = bytes.fromhex(BAD[name]["wire_hex"])
    d = v1.decode_frame(wire[:-1], expected_patches=16)
    assert not d.accepted and d.reason.startswith(reason)


def test_streaming_deframer_partial_backtoback_and_overflow():
    f = v1.StreamDeframer(max_encoded=14)
    a, b = v1.build_packet(1, [0] * 16), v1.build_packet(2, [10] * 16)
    assert f.feed(a[:5]) == []
    frames = f.feed(a[5:] + b)
    assert [v1.decode_frame(e, 16).frame_id for e, _ in frames] == [1, 2]
    out = f.feed(bytes([0x11] * 20) + b"\x00" + a)
    assert out[0][1].startswith("overflow") and v1.decode_frame(out[1][0], 16).accepted


def test_frame_id_wrap_is_explicit():
    ids = [(65534 + k) & 0xFFFF for k in range(4)]
    assert ids == [65534, 65535, 0, 1]
    for i in ids:
        assert v1.decode_frame(v1.build_packet(i, [0] * 16)[:-1], 16).frame_id == i


# ------------------------------------------------------------------------------------------- states
@pytest.mark.parametrize("profile,n", [("legacy16", 16), ("experimental24", 24)])
@pytest.mark.parametrize("pattern", ["fill", "sequential", "checkerboard", "single", "moving", "random"])
def test_patterns_have_exact_count_and_valid_states(profile, n, pattern):
    for step in range(5):
        s = generate(pattern, profile, step, state=10, patch=3, seed=7)
        assert len(s) == n and set(s) <= set(v1.LEGACY_VALID_STATES)


def test_patterns_are_deterministic_and_correct():
    assert generate("random", "experimental24", 3, seed=5) == generate("random", "experimental24", 3, seed=5)
    assert generate("random", "experimental24", 3, seed=5) != generate("random", "experimental24", 3, seed=6)
    assert generate("moving", "legacy16", 17, state=9) == [9 if i == 1 else 0 for i in range(16)]
    cb = generate("checkerboard", "experimental24", 0, state=10)
    assert cb[0] == 0 and cb[1] == 10 and cb[4] == 10  # row-major 6x4: (0,1) and (1,0) are on
    with pytest.raises(ValueError):
        validate_states([0] * 16, "experimental24")  # never truncated/padded silently
    with pytest.raises(ValueError):
        generate("single", "legacy16", 0, patch=16)


def test_state_source_ids_and_no_camera_origin():
    src = StateSource("legacy16", "sequential")
    cmds = [src.next() for _ in range(3)]
    assert [c.command_id for c in cmds] == [0, 1, 2] and all(c.source_frame is None for c in cmds)
    assert cmds[0].source_type == "pattern:sequential" and "classifier" not in cmds[0].source_type


# --------------------------------------------------------------------------------------------- UART
def test_uart_timing_and_back_to_back():
    u = VirtualUart(UartConfig())
    a = u.enqueue(0, v1.build_packet(0, [0] * 16), now_us=1000)
    b = u.enqueue(1, v1.build_packet(1, [0] * 24), now_us=1000)
    assert a.start_us == 1000 and abs(a.end_us - a.start_us - 1302.083) < 0.01
    assert b.start_us == a.end_us and abs(b.end_us - b.start_us - 1649.306) < 0.01  # queued behind a


def test_uart_baud_and_framing_config():
    u = VirtualUart(UartConfig(baud=9600, stop_bits=2))
    r = u.enqueue(0, bytes(10), now_us=0)
    assert r.end_us == pytest.approx(10 * 11 * 1e6 / 9600)


def test_uart_delivery_delay():
    r = VirtualUart(UartConfig(delivery_delay_us=5000)).enqueue(0, bytes(15), now_us=100)
    assert r.start_us == 5100


def test_uart_fifo_bound_and_overflow_policy():
    u = VirtualUart(UartConfig(fifo_bytes=40))
    recs = [u.enqueue(i, bytes(15), now_us=0) for i in range(4)]
    assert [r.overflow for r in recs] == [False, False, True, True]  # 30 B queued; the 3rd would exceed 40
    assert u.counts["overflow"] == 2
    later = u.enqueue(9, bytes(15), now_us=10_000)  # wire drained: recovers
    assert not later.overflow


def test_uart_faults_are_seeded_and_reproducible():
    cfg = UartConfig(drop_probability=0.3, corrupt_probability=0.3, truncate_probability=0.2, seed=42)
    runs = []
    for _ in range(2):
        u = VirtualUart(cfg)
        runs.append([(r.fault, r.wire) for r in (u.enqueue(i, v1.build_packet(i, [0] * 16), i * 50_000) for i in range(40))])
    assert runs[0] == runs[1]
    faults = [f for f, _ in runs[0]]
    assert "drop" in faults and any(f and "corrupt" in f for f in faults) and any(f and "truncate" in f for f in faults)


def test_uart_corruption_changes_exactly_one_bit():
    u = VirtualUart(UartConfig(corrupt_probability=1.0, seed=3))
    w = v1.build_packet(0, [0] * 16)
    r = u.enqueue(0, w, 0)
    diff = sum(bin(a ^ b).count("1") for a, b in zip(w, r.wire))
    assert diff == 1 and r.fault == "corrupt"


# ---------------------------------------------------------------------------- experimental receiver
def test_experimental_receiver_accepts_24_and_preserves_row_major():
    rx = Experimental24Receiver()
    states = generate("sequential", "experimental24", 0)
    v = rx.deliver(v1.build_packet(5, states), 1000.0)
    assert len(v) == 1 and v[0].accepted and v[0].decoded.frame_id == 5
    assert rx.snapshot()["states"] == states and rx.label == EXPERIMENTAL_LABEL
    assert (rx.rows, rx.cols) == (6, 4)


@pytest.mark.parametrize("wire,reason", [
    (v1.build_packet(1, [0] * 16), "length"),  # 16-patch frame: profile mismatch (too short for the buffer check)
    (bytes.fromhex(BAD["bad_crc_bitflip"]["wire_hex"]), "length"),
])
def test_experimental_receiver_rejects_wrong_profile(wire, reason):
    rx = Experimental24Receiver()
    good = generate("fill", "experimental24", 0, state=9)
    rx.deliver(v1.build_packet(0, good), 0)
    v = rx.deliver(wire, 1)
    assert not v[0].accepted
    assert rx.snapshot()["states"] == good  # last valid state preserved


def test_experimental_receiver_crc_cobs_and_overflow():
    rx = Experimental24Receiver()
    w = bytearray(v1.build_packet(1, [0] * 24))
    w[-2] ^= 0x01  # flip a bit of the CRC byte (a flip that created 0x00 would split the frame instead)
    assert rx.deliver(bytes(w), 0)[0].reason.startswith("crc")
    assert rx.deliver(bytes([0x22] * 40) + b"\x00", 0)[0].reason.startswith("overflow")
    assert rx.deliver(v1.build_packet(2, [10] * 24), 0)[0].accepted


# ------------------------------------------------------------------ Phase 3.1 B-01: exact UART byte boundaries
def _u(baud=1200, fifo=23, **kw):
    return VirtualUart(UartConfig(baud=baud, fifo_bytes=fifo, **kw))


def test_b01_exact_boundary_reproduction_1200_baud():
    u = _u()
    u.enqueue(0, bytes(range(1, 20)), 0)
    assert u.fifo_occupancy(125_000) == 4  # exactly 15 bytes on the wire (15 * 8333.33.. us)
    r = u.enqueue(1, bytes(range(1, 20)), 125_000)
    assert not r.overflow and u.fifo_occupancy(125_000) == 23  # 4 + 19 fits exactly


def test_b01_one_microsecond_before_and_after_boundary():
    u = _u()
    u.enqueue(0, bytes(19), 0)
    assert u.fifo_occupancy(124_999) == 5  # byte 15 not finished yet (partial byte)
    assert u.enqueue(1, bytes(19), 124_999).overflow  # 5 + 19 = 24 > 23: genuinely full, drop-newest
    assert u.fifo_occupancy(125_000) == 4
    assert u.fifo_occupancy(125_001) == 4
    assert not u.enqueue(2, bytes(19), 125_001).overflow


def test_b01_exact_capacity_and_one_byte_beyond():
    u = _u(fifo=38)
    assert not u.enqueue(0, bytes(19), 0).overflow
    assert not u.enqueue(1, bytes(19), 0).overflow  # 38 == capacity
    r = u.enqueue(2, bytes(1), 0)
    assert r.overflow and r.fault == "overflow"  # one byte beyond
    assert u.fifo_occupancy(0) == 38  # queue unchanged by the rejected frame


def test_b01_partial_byte_progress_is_floor_exact():
    u = _u(baud=9600)  # 10 bits -> 1041.666.. us per byte
    u.enqueue(0, bytes(19), 0)
    for k in range(1, 20):
        boundary_q = k * 10_000_000  # quanta
        exact_us, rem = divmod(boundary_q, 9600)
        at = exact_us + (1 if rem else 0)  # first integer us at/after the boundary
        assert u.fifo_occupancy(at - 1) == 19 - (k - 1)
        assert u.fifo_occupancy(at) == 19 - k


@pytest.mark.parametrize("baud", [1200, 2400, 9600, 19200, 57600, 115200, 230400, 921600, 1_000_000, 2_000_000])
def test_b01_consecutive_packets_at_many_baud_rates(baud):
    u = _u(baud=baud, fifo=19 * 3)
    recs = [u.enqueue(i, bytes(19), 0) for i in range(3)]
    assert not any(r.overflow for r in recs)
    for a, b in zip(recs, recs[1:]):
        assert b.start_q == a.end_q  # back-to-back, exact
    end = recs[-1].end_us_ceil
    assert u.fifo_occupancy(end - 1) >= 1 and u.fifo_occupancy(end) == 0
    arrivals = u.advance(end)
    assert len(arrivals) == 57 and [a.packet_seq for a in arrivals] == [0] * 19 + [1] * 19 + [2] * 19
    assert all(a.at_us <= end for a in arrivals) and all(x.at_q < y.at_q for x, y in zip(arrivals, arrivals[1:]))


def test_b01_nominal_serialization_duration_preserved():
    u = VirtualUart(UartConfig())
    a = u.enqueue(0, bytes(15), 0)
    b = u.enqueue(1, bytes(19), 0)
    assert a.end_us == pytest.approx(1302.0833, abs=1e-3) and b.end_us - b.start_us == pytest.approx(1649.3056, abs=1e-3)
    assert a.end_q == 15 * 10_000_000 and a.end_us_ceil == 1303


def test_b01_advance_delivers_only_arrived_bytes_once():
    u = _u()
    u.enqueue(0, bytes(range(1, 20)), 0)
    first = u.advance(124_999)
    assert len(first) == 14 and u.advance(124_999) == []
    nxt = u.advance(125_000)
    assert [a.index for a in nxt] == [14] and nxt[0].at_us == 125_000

"""FW-01: strengthened native harness. Executes the UNCHANGED production sketch through the real bridge.

Requires the native host (python scripts/build_native.py). If no C++ compiler is available the whole module is
SKIPPED with an explicit reason; it never substitutes a mock that claims to run firmware.
"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from medt_sim.comms import v1
from medt_sim.comms.native_host import NativeFirmwareHost, NativeHostError, find_executable

ROOT = Path(__file__).resolve().parents[2]
FIX = json.loads((ROOT / "backend/medt_sim/comms/fixtures/v1_golden.json").read_text())
CASES = {c["name"]: c for c in FIX["cases"]}
BYTE_US = v1.serialization_us(1, 115200)  # 86.806 us per 8N1 byte
INTENSITY = {0: 25, 1: 60, 2: 100}  # sketch depthIntensity


def _ensure_built():
    exe, why = find_executable()
    if exe is None:
        r = subprocess.run([sys.executable, str(ROOT / "scripts/build_native.py")], capture_output=True, text=True)
        exe, why = find_executable()
        if exe is None:
            pytest.skip(f"native firmware host unavailable: {why}; build output: {r.stderr.strip()[:300]}")
    return exe


@pytest.fixture
def fw():
    h = NativeFirmwareHost(_ensure_built(), owner="test")
    h.start()
    h.t = 0
    yield h
    assert h.close() in ("quit", "terminated", "killed") or not h.alive
    assert not h.alive


def send(h, wire: bytes, run_after_us: int = 20_000):
    h.rx(h.t, BYTE_US, wire)
    h.t += int(len(wire) * BYTE_US) + run_after_us
    return h.run(h.t)


def expected_arrays(states):
    return [INTENSITY[s & 3] for s in states], [s >> 2 for s in states]


def test_vendored_sketch_is_unmodified():
    m = json.loads((ROOT / "backend/medt_sim/comms/native/vendored/PROVENANCE.json").read_text())
    data = (ROOT / "backend/medt_sim/comms/native/vendored/ESP32_CodeForHeatmap.cpp").read_bytes()
    assert hashlib.sha256(data).hexdigest() == m["sha256"]
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    assert blob == m["git_blob"]  # identical to the upstream Git blob at the pinned commit


def test_ready_and_initial_state(fw):
    assert fw.ready["num_led"] == 16 and fw.ready["rows"] == 4 and fw.ready["cols"] == 4
    s = fw.state()
    assert s["depth"] == [0] * 16 and s["blink"] == [0] * 16


@pytest.mark.parametrize("name", [n for n, c in CASES.items() if c["kind"] == "valid" and c["patch_count"] == 16])
def test_valid_16_patch_fixtures_decode_completely(fw, name):
    c = CASES[name]
    r = send(fw, bytes.fromhex(c["wire_hex"]))
    depth, blink = expected_arrays(c["states"])
    assert r["depth"] == depth and r["blink"] == blink  # complete arrays, not a sentinel


@pytest.mark.parametrize("name", ["h24_varied_fid3", "h24_fid256_zero", "b24_levels_fid1", "b24_all_zero_fid0",
                                  "bad_crc_bitflip", "truncated_with_delimiter", "bad_cobs_code", "bad_version_2",
                                  "bad_patch_count_14", "bad_nibble_3"])
def test_rejections_preserve_last_valid_state_and_output(fw, name):
    good = CASES["h16_ramp_fid1"]
    before = send(fw, bytes.fromhex(good["wire_hex"]))
    after = send(fw, bytes.fromhex(CASES[name]["wire_hex"]))
    assert after["depth"] == before["depth"] and after["blink"] == before["blink"]
    depth, blink = expected_arrays(good["states"])
    assert after["depth"] == depth


def test_partial_byte_arrivals_across_runs(fw):
    c = CASES["h16_checker"]
    wire = bytes.fromhex(c["wire_hex"])
    fw.rx(0, BYTE_US, wire[:6])
    r = fw.run(3_000)
    assert r["depth"] == [0] * 16 and r["input_index"] == 6  # partially buffered, not applied
    fw.rx(50_000, BYTE_US, wire[6:])  # rest arrives 50 ms later
    r = fw.run(80_000)
    assert r["depth"] == expected_arrays(c["states"])[0]


def test_truncation_without_delimiter_merges_with_next_frame(fw):
    """ACTUAL legacy behaviour: a frame missing its delimiter merges with the next frame; the combined bytes overflow
    the receiver buffer and are discarded through the next 0x00, so the NEXT valid frame is also lost. The one after
    that is applied."""
    good = CASES["h16_ramp_fid1"]
    send(fw, bytes.fromhex(CASES["h16_all_zero_fid0"]["wire_hex"]))
    send(fw, bytes.fromhex(CASES["truncated_no_delimiter"]["wire_hex"]))
    r = send(fw, bytes.fromhex(good["wire_hex"]))
    assert r["depth"] == [25] * 16  # still the all-zero frame's output: the next frame was swallowed
    r = send(fw, bytes.fromhex(good["wire_hex"]))
    assert r["depth"] == expected_arrays(good["states"])[0]


def test_buffer_overflow_then_recovery(fw):
    send(fw, bytes.fromhex(CASES["h16_all_zero_fid0"]["wire_hex"]))
    r = send(fw, bytes([0x11] * 40))  # no delimiter, longer than the 14-byte buffer
    assert r["discarding"] is True
    r = send(fw, b"\x00")
    assert r["discarding"] is False and r["depth"] == [25] * 16
    c = CASES["h16_checker"]
    r = send(fw, bytes.fromhex(c["wire_hex"]))
    assert r["depth"] == expected_arrays(c["states"])[0]


@pytest.mark.parametrize("ids", [[5, 5, 5], [9, 3, 7], [65534, 65535, 0, 1]])
def test_frame_id_ignored_duplicates_out_of_order_and_wrap(fw, ids):
    """ACTUAL legacy behaviour: the sketch decodes the frame id but ignores it; every valid frame is applied in
    arrival order."""
    legacy = list(v1.LEGACY_VALID_STATES)
    for k, fid in enumerate(ids):
        states = [legacy[(i + k) % 9] for i in range(16)]
        r = send(fw, v1.build_packet(fid, states))
        assert r["depth"] == expected_arrays(states)[0]


def test_back_to_back_frames_last_wins(fw):
    a, b = CASES["h16_all_zero_fid0"], CASES["h16_checker"]
    r = send(fw, bytes.fromhex(a["wire_hex"]) + bytes.fromhex(b["wire_hex"]))
    assert r["depth"] == expected_arrays(b["states"])[0]


def test_virtual_time_and_timestamped_output_trace(fw):
    r = fw.run(40_000)
    assert r["now_us"] == 40_000 and r["loops"] == 10  # 4 rows x delayMicroseconds(1000) per loop()
    t = [e[0] for e in r["tail"]]
    assert t == sorted(t) and all(0 <= x <= 40_000 for x in t)
    kinds = {e[1] for e in r["tail"]}
    assert kinds <= {"g", "p"} and "g" in kinds and "p" in kinds


def test_led_output_derived_from_firmware_writes_preserves_transpose(fw):
    """State for wire index p appears on physical LED (row r, col c) with p = r + 4*c (sketch line 161)."""
    states = [0] * 16
    states[1] = 2  # wire index 1 -> depth level 2 -> 100 %
    r = send(fw, v1.build_packet(1, states), run_after_us=200_000)  # 200 ms, blink level 0 -> on for < 500 ms
    led = r["led_on"]  # physical row-major r*4+c
    hot = max(range(16), key=lambda i: led[i])
    assert hot == 1 * 4 + 0  # p=1 -> r=1, c=0 (transposed), not LED (0,1)
    assert abs(led[hot] - 0.25) < 0.02  # 1/4 multiplex duty at 100 %
    assert all(abs(led[i] - 0.25 * 0.25) < 0.02 for i in range(16) if i != hot)  # 25 % intensity elsewhere


def test_blink_rate_from_brightness_bits(fw):
    states = [8] * 16  # brightness level 2 -> 4 Hz (125 ms half period), depth 0 -> 25 %
    fw.rx(0, BYTE_US, v1.build_packet(1, states))
    on = [fw.run(t)["led_on"][0] for t in range(125_000, 1_000_001, 125_000)]
    assert on[0] > 0 and on[1] == 0 and on[2] > 0 and on[3] == 0  # alternating 125 ms windows


def test_malformed_ipc_and_timeouts_are_truthful(fw):
    with pytest.raises(NativeHostError, match="rejected"):
        fw.request("RX 0 1 zz")
    with pytest.raises(NativeHostError, match="rejected"):
        fw.request("RUN 99999999999")  # > 10 s span
    fw.proc.kill()
    fw.proc.wait(5)
    with pytest.raises(NativeHostError):
        fw.state()
    assert fw.failed


def test_startup_failure_cleans_up(tmp_path):
    bad = tmp_path / "not_a_host.exe"
    bad.write_bytes(b"not an executable")
    h = NativeFirmwareHost(bad, owner="t", timeout_s=1.0)
    with pytest.raises(NativeHostError):
        h.start()
    assert not h.alive

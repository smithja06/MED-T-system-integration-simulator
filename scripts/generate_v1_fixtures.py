"""Generate V1 golden fixtures FROM THE REFERENCE ENCODERS (Phase 3).

Usage:  python -I scripts/generate_v1_fixtures.py <MED-T Full-Pipeline-LED-Array checkout> [--check]

The reference functions (pack_states, crc8, build_packet + constants) are loaded with ``ast`` from:
  * MedT-ESP32 test/scripts/Individual_Testing/Heatmap_Create&Send.py   (nine legacy states, any even N)
  * MedT-ESP32 test/scripts/Individual_Testing/brightnessThreshold.py   (states 0/4/8; 24-patch sender)
so their camera / serial / torch code never runs. Malformed fixtures are explicit, recorded mutations of
reference-encoded frames. Output: backend/medt_sim/comms/fixtures/v1_golden.json (self-contained; tests do not
need the reference checkout). With --check, regenerates in memory and verifies the committed file byte-for-byte.
"""
import ast
import hashlib
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "medt_sim" / "comms" / "fixtures" / "v1_golden.json"
SOURCES = {
    "heatmap": "MedT-ESP32 test/scripts/Individual_Testing/Heatmap_Create&Send.py",
    "brightness": "MedT-ESP32 test/scripts/Individual_Testing/brightnessThreshold.py",
}
REF_COMMIT = "27a34f643021676ee48dc3649eaa1326e70ffb02"


def load(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in ("pack_states", "crc8", "build_packet"))
            or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in ("PROTOCOL_VERSION", "PACKET_HEADER", "VALID_STATES") for t in n.targets))]
    ns = {"struct": struct}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"), ns)
    return ns


def build(ref_root: Path) -> str:
    enc = {k: load(ref_root / v) for k, v in SOURCES.items()}
    src_hash = {k: hashlib.sha256((ref_root / v).read_bytes()).hexdigest() for k, v in SOURCES.items()}
    cases = []

    def add(name, encoder, frame_id, states, note=""):
        wire = enc[encoder]["build_packet"](frame_id, states)
        payload = enc[encoder]["PACKET_HEADER"].pack(1, frame_id, len(states)) + enc[encoder]["pack_states"](states)
        raw = payload + bytes([enc[encoder]["crc8"](payload)])
        cases.append({"name": name, "kind": "valid", "encoder": encoder, "frame_id": frame_id, "states": states,
                      "patch_count": len(states), "raw_hex": raw.hex(), "wire_hex": wire.hex(),
                      "raw_contains_zero": 0 in raw, "note": note})
        return wire

    legacy = [0, 1, 2, 4, 5, 6, 8, 9, 10]
    ramp16 = [legacy[i % 9] for i in range(16)]
    w = add("h16_all_zero_fid0", "heatmap", 0, [0] * 16, "state 0 is NOT off (25% intensity, 1 Hz blink)")
    add("h16_ramp_fid1", "heatmap", 1, ramp16)
    add("h16_all_10_fid65535", "heatmap", 0xFFFF, [10] * 16, "maximum wire id")
    add("h16_fid255", "heatmap", 255, ramp16)
    add("h16_fid256_zero_in_header", "heatmap", 256, ramp16, "LE frame id 00 01 puts a zero in the raw header")
    add("h16_fid0_wrap", "heatmap", 0, ramp16[::-1], "wire id after wrap from 65535")
    add("h16_checker", "heatmap", 4242, [10 if (i // 4 + i % 4) % 2 else 0 for i in range(16)])
    add("h16_single_patch5", "heatmap", 7, [10 if i == 5 else 0 for i in range(16)])
    ramp24 = [legacy[(i * 5) % 9] for i in range(24)]
    add("h24_varied_fid3", "heatmap", 3, ramp24, "24-patch frame from the same reference encoder")
    add("h24_fid256_zero", "heatmap", 256, [0] * 24)
    add("b24_levels_fid1", "brightness", 1, [0, 4, 8] * 8, "brightnessThreshold.py: 4 rows x 6 cols sender order")
    add("b24_all_zero_fid0", "brightness", 0, [0] * 24)

    valid = {c["name"]: c for c in cases}

    def mutate(name, base, fn, note):
        wire = bytes.fromhex(valid[base]["wire_hex"])
        cases.append({"name": name, "kind": "malformed", "derived_from": base, "wire_hex": fn(wire).hex(), "note": note})

    mutate("bad_crc_bitflip", "h16_ramp_fid1", lambda w: w[:-2] + bytes([w[-2] ^ 0x01]) + w[-1:], "flip LSB of last COBS data byte (the CRC)")
    mutate("truncated_with_delimiter", "h16_ramp_fid1", lambda w: w[:-4] + b"\x00", "drop 3 data bytes, keep delimiter")
    mutate("truncated_no_delimiter", "h16_ramp_fid1", lambda w: w[:-4], "drop delimiter: frame never completes")
    mutate("bad_cobs_code", "h16_ramp_fid1", lambda w: bytes([0x20]) + w[1:], "first COBS code points past the frame")

    # header-level faults re-encoded with the REFERENCE crc8 + COBS so only the intended field is wrong
    def reencode(raw_body: bytes) -> bytes:
        raw = raw_body + bytes([enc["heatmap"]["crc8"](raw_body)])
        out = bytearray([0]); ci = 0
        for b in raw:
            if b == 0:
                out[ci] = len(out) - ci; ci = len(out); out.append(0)
            else:
                out.append(b)
        out[ci] = len(out) - ci
        return bytes(out + b"\x00")

    good = bytes.fromhex(valid["h16_ramp_fid1"]["raw_hex"])
    cases.append({"name": "bad_version_2", "kind": "malformed", "derived_from": "h16_ramp_fid1",
                  "wire_hex": reencode(bytes([2]) + good[1:-1]).hex(), "note": "version byte 2, valid CRC"})
    cases.append({"name": "bad_patch_count_14", "kind": "malformed", "derived_from": "h16_ramp_fid1",
                  "wire_hex": reencode(good[:3] + bytes([14]) + good[4:-1]).hex(),
                  "note": "patch_count 14 with a 16-patch payload, valid CRC"})
    cases.append({"name": "bad_nibble_3", "kind": "malformed", "derived_from": "h16_ramp_fid1",
                  "wire_hex": reencode(good[:4] + bytes([0x30]) + good[5:-1]).hex(),
                  "note": "state 3 (depth level 3) is outside the firmware's accepted set"})
    doc = {
        "generator": "scripts/generate_v1_fixtures.py",
        "reference": {"repository": "https://github.com/McMaster-MED-T/MEDT_SensorySubstitution",
                      "commit": REF_COMMIT, "files": SOURCES, "sha256": src_hash},
        "cases": cases,
    }
    return json.dumps(doc, indent=1) + "\n"


if __name__ == "__main__":
    text = build(Path(sys.argv[1]))
    if "--check" in sys.argv:
        ok = OUT.is_file() and OUT.read_text(encoding="utf-8") == text
        print("fixtures match the reference encoder" if ok else "FIXTURE MISMATCH")
        sys.exit(0 if ok else 1)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT} ({len(json.loads(text)['cases'])} cases)")

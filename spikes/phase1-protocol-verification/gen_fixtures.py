"""Phase 1 spike: generate golden packets from the *actual* MED-T encoders.

Simulator-specific tooling. It does not copy production code: it loads the
encoder functions straight out of the reference checkout with `ast`, so the
module-level camera / serial / torch side effects in those scripts never run.

Usage:
    python -I gen_fixtures.py <path-to-MEDT_SensorySubstitution checkout> <out.txt>

Output: one line per case, "<name> <expect> <hex>", consumed by decoder_harness.
"""
import ast
import sys
import struct
from pathlib import Path

ENCODERS = {
    # name: (relative path, functions to extract)
    "heatmap16": ("MedT-ESP32 test/scripts/Individual_Testing/Heatmap_Create&Send.py",
                  ["pack_states", "crc8", "build_packet"]),
    "brightness24": ("MedT-ESP32 test/scripts/Individual_Testing/brightnessThreshold.py",
                     ["pack_states", "crc8", "build_packet"]),
}
CONSTANTS = ["PROTOCOL_VERSION", "PACKET_HEADER", "VALID_STATES"]


def load_functions(path: Path, names):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    keep = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            keep.append(node)
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id in CONSTANTS for t in node.targets
        ):
            keep.append(node)
    module = ast.Module(body=keep, type_ignores=[])
    ns = {"struct": struct}
    exec(compile(module, str(path), "exec"), ns)
    missing = [n for n in names if n not in ns]
    if missing:
        raise SystemExit(f"{path}: missing {missing}")
    return ns


def main():
    root = Path(sys.argv[1])
    out = Path(sys.argv[2])
    h16 = load_functions(root / ENCODERS["heatmap16"][0], ENCODERS["heatmap16"][1])
    b24 = load_functions(root / ENCODERS["brightness24"][0], ENCODERS["brightness24"][1])

    lines = []
    def add(name, expect, pkt):
        lines.append(f"{name} {expect} {pkt.hex()}")

    # 16-patch cases from the depth+brightness encoder (decoder is compiled for 16).
    zero16 = [0] * 16
    add("h16_all_zero_fid0", "accept", h16["build_packet"](0, zero16))
    ramp = [0, 1, 2, 4, 5, 6, 8, 9, 10, 0, 1, 2, 4, 5, 6, 8]
    add("h16_ramp_fid1", "accept", h16["build_packet"](1, ramp))
    add("h16_all_max_fid65535", "accept", h16["build_packet"](0xFFFF, [10] * 16))
    add("h16_fid256_zero_in_header", "accept", h16["build_packet"](256, ramp))
    # Corruptions of a valid packet.
    good = bytearray(h16["build_packet"](7, ramp))
    bad_crc = bytearray(good); bad_crc[-2] ^= 0x01  # flip a bit in the last COBS data byte
    add("h16_bitflip", "reject", bytes(bad_crc))
    add("h16_truncated", "reject", bytes(good[:-3]) + b"\x00")
    # Two packets back to back: decoder should apply the last one.
    add("h16_two_packets", "accept", h16["build_packet"](8, zero16) + h16["build_packet"](9, ramp))

    # 24-patch cases from the brightness encoder: the 16-patch decoder must reject.
    add("b24_all_zero", "reject", b24["build_packet"](0, [0] * 24))
    add("b24_levels", "reject", b24["build_packet"](1, [0, 4, 8] * 8))

    # Raw-layout facts for documentation.
    pkt24 = b24["build_packet"](0, [0] * 24)
    pkt16 = h16["build_packet"](0, zero16)
    print(f"16-patch wire length = {len(pkt16)} bytes; 24-patch wire length = {len(pkt24)} bytes")
    print(f"PACKET_HEADER format = {h16['PACKET_HEADER'].format!r} size={h16['PACKET_HEADER'].size}")
    print(f"heatmap16 VALID_STATES = {h16['VALID_STATES']}")
    print(f"brightness24 VALID_STATES = {b24['VALID_STATES']}")
    out.write_text("\n".join(lines) + "\n", encoding="ascii")
    for line in lines:
        print(line)


if __name__ == "__main__":
    main()

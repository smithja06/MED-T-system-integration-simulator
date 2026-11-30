# ADR-0009: V1 binary protocol is the compatibility baseline

**Status:** Accepted (Phase 1.1). No protocol code in Phase 2.

**Decision.**
- V1, as documented in `binary-protocol.md`, is the baseline:
  - version byte;
  - uint16 little-endian frame id;
  - explicit patch count;
  - packed 4-bit states (high nibble first);
  - CRC-8/SMBUS;
  - COBS framing;
  - `0x00` delimiter;
  - 115200 baud 8N1.
- The 17-byte `AA 55` skeleton from `main` is **not** adopted. Its own source labels it a placeholder.
- Phase 3 must label two things separately:
  - **native legacy 16-patch firmware**: the unmodified `ESP32_CodeForHeatmap.cpp`;
  - any **experimental 24-patch receiver**: a compatibility adapter or a derived sketch.
- V1 state semantics (`brightness<<2 | depth`, levels 0..2) are not redefined. Any new semantics, such as five intensity levels, explicit off or pattern ids, require a new protocol version, recorded as its own engineering decision with the firmware team.

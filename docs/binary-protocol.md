# Binary Protocol: as found in source

Status: Phase 1. **Descriptive, not normative.** Nothing here changes the protocol. The simulator treats the production encoder and decoder as the source of truth and verifies itself against golden fixtures generated from them.

> **Phase 1.1 decision (ADR-0009):**
> - V1 is the compatibility baseline. SK17 (`main` 17-byte skeleton) is **not** adopted.
> - Phase 3 distinguishes the native legacy 16-patch firmware from any experimental 24-patch receiver.
> - New state semantics require a new protocol version.
> - No protocol code exists yet (Phase 2 scope).

## 1. Which format is "current"?

The reference contains five serial formats. Only one is binary *and* has both an encoder and a decoder.

| ID | Format | Encoder | Decoder | Status |
|---|---|---|---|---|
| **V1** | COBS + CRC-8 binary, 4-bit states | `Individual_Testing/Heatmap_Create&Send.py:38-56` (16 patches); `Individual_Testing/brightnessThreshold.py:64-93` (24 patches) | `Individual_Testing/ESP32_CodeForHeatmap.cpp:66-121` (**16 patches only**) | **Only demonstrated binary path.** Baseline for the simulator. |
| SK17 | `AA 55` marker, additive checksum, 17 bytes | `main:EdgeDensity/all_in_one_depth_edge_pipeline.py:215-223` | none | Placeholder. The source says "Placeholder" (line 48) and "TEMPORARY checksum only. Replace with Larry's actual checksum algorithm" (lines 208-211). Never transmitted. |
| CSV | ASCII `v,v,…\n`, 0-100 | `DepthMetricTesting/Heatmap_Create_Send.py:214` (24 values, send disabled) | `DepthMetricTesting/ESP32_CodeForHeatmap.cpp:38-80` (16 values) | Legacy, and sender and receiver disagree on the value count. |
| JSON | `{"fps","num_frames","states":[…]}\n` | `taskD_Pipeline.py:316-339`, `src/send_test.py` | `src/main.cpp:138-194` | Legacy, Task D playback. |
| I2C25 | I²C `[mode][25][xor]` to 0x28 | `main:script/pi_send_frame.py` | none in repo | Obsolete. |

**Conclusion.**

- V1 is the current binary protocol. Its historical description ("four-bit packing, COBS, CRC-8, 19-byte packet") is accurate **only for the 24-patch encoder variant**, and no committed firmware accepts that variant.
- SK17 represents the newer *semantics* (edge × depth, 6×4 grid) but not a finished wire format.
- The team must reconcile V1 and SK17. This is open question Q-01 in `phase-01-handoff.md`.

## 2. V1 frame layout

The raw frame is built before COBS encoding.

| Offset | Size | Field | Encoding | Evidence |
|---|---|---|---|---|
| 0 | 1 | `version` | uint8, must be `1` | `struct.Struct("<BHB")` `Heatmap_Create&Send.py:10-11`; decoder `raw[0] != protocolVersion` `.cpp:88` |
| 1 | 2 | `frame_id` | uint16 **little-endian** (`<H`), wraps at 0xFFFF | encoder `frame_id = (frame_id + 1) & 0xFFFF` `:207`; decoder comment `.cpp:17,87` |
| 3 | 1 | `patch_count` N | uint8. Encoder allows even N from 2 to 254; decoder requires N = 16 | encoder `:16-17`; decoder `raw[3] != num_LED` `.cpp:88`, `static_assert` `.cpp:23-24` |
| 4 | N/2 | packed states | 2 states per byte, **high nibble = even index** (`states[i]<<4 | states[i+1]`) | encoder `:20-23`; decoder `.cpp:91-96` |
| 4+N/2 | 1 | `crc` | CRC-8 over bytes `[0, 4+N/2)` | encoder `:41`; decoder `.cpp:89` |

- **Raw length** is `5 + N/2`: 13 bytes for N=16, 17 bytes for N=24.
- **Alignment and padding:** none. The struct uses the `<` prefix, so it is packed with standard sizes.
- **Wire length** is the raw length + 1 COBS overhead byte + 1 delimiter: **15 bytes** for N=16 and **19 bytes** for N=24. Both were verified by the fixture generator.

## 3. CRC

- **Polynomial** 0x07, init 0x00, no reflection, no final XOR. This is the catalogued **CRC-8/SMBUS**. The check value of `"123456789"` is `0xF4`, which was verified by running the production algorithm.
- **Implementation:** a bitwise loop, identical in Python (`Heatmap_Create&Send.py:26-35`, `brightnessThreshold.py:49-61`) and C++ (`ESP32_CodeForHeatmap.cpp:51-64`).
- **Coverage:** header and payload. The CRC is computed **before** COBS.

## 4. Framing: COBS and a delimiter

- The encoder COBS-encodes `raw` with a single reserved code byte per run and appends `0x00` (`Heatmap_Create&Send.py:45-56`). Its comment states that a v1 payload is at most 132 bytes, so no run reaches 254 and the 0xFF code is never emitted.
- The decoder accumulates non-zero bytes until `0x00` (`.cpp:106-121`).
  - If the buffer would exceed `encodedPacketSize` (= raw + 1), it sets `discardInputPacket` and ignores bytes up to the next `0x00`. This gives **resynchronisation on the next delimiter**.
  - On a delimiter it calls `applyPacket()`, which runs these checks in order:
    1. Encoded length must equal exactly `encodedPacketSize`.
    2. COBS code bytes must be non-zero and in range.
    3. Decoded length must equal `rawPacketSize`.
    4. `version == 1`.
    5. `patch_count == 16`.
    6. CRC must match.
    7. Every nibble must have `(s>>2) <= 2` and `(s&3) <= 2`.
- **Any failure returns silently.** There is no error counter, no NACK and no log. The previous grid stays displayed.

## 5. State encoding (V1)

`state = (brightness_level << 2) | depth_level`, each level 0..2.

- Valid nibbles are {0, 1, 2, 4, 5, 6, 8, 9, 10} (`Heatmap_Create&Send.py:12`).
- `brightnessThreshold.py` emits only {0, 4, 8}, so its depth bits are always 0 (lines 225-228).

Firmware semantics (`ESP32_CodeForHeatmap.cpp:28-29, 100-103, 162-164`):

| Bits | Meaning | Output mapping |
|---|---|---|
| `s & 3` (depth level 0/1/2) | intensity | `depthIntensity = {25, 60, 100}` % PWM |
| `s >> 2` (brightness level 0/1/2) | blink rate | `blinkHalfPeriodMs = {500, 250, 125}`, which is 1 / 2 / 4 Hz on a shared `millis()` clock |

- **There is no "off" state.** State 0 shows 25 % intensity blinking at 1 Hz.
- Capacity is 4 bits per patch. V1 uses 9 of the 16 codes.
- A **five-intensity-level** scheme would fit in the nibble but is **rejected by the current decoder's validation**, and would require a protocol and firmware decision.

### 5.1 Conflicting 9-state encoding (SK17)

`main:…pipeline.py:170-187` uses `combined = edge*3 + depth`, giving dense codes 0..8. Code 3 means "edge medium, depth far" in SK17, but in V1 code 3 is **invalid** and would cause the whole packet to be rejected. **The two encodings must never be mixed silently.** The simulator will carry the *logical* pair `(a_level, b_level)` and encode it through an explicitly selected state codec (`system-contracts.md` §6).

## 6. Ordering, byte order and serial configuration

- **Patch order on the wire:** encoder list order. Both V1 encoders and the SK17 encoder build states in row-major loops (`for row: for col:`). SK17 uses `flatten(order="C")`.
- **LED order in firmware:** `ledIndex = row + 4*col` (`.cpp:161`). The physical LED at matrix (row, col) shows wire index `4*col + row`, an intentional transpose. That is a **display mapping**, not a wire-format property.
- **Multi-byte fields:** little-endian (frame ID only).
- **Serial:** `Serial.begin(115200)` (`.cpp:33`) and `serial.Serial("COM6", 115200, timeout=1)` (`Heatmap_Create&Send.py:61`). No config argument is passed, so this is Arduino's default `SERIAL_8N1`. No flow control.
  - At 115200 8N1 (10 bits per byte), a 15-byte frame takes **1.30 ms** and a 19-byte frame takes **1.65 ms**.
  - The senders throttle to one packet per ≥ 50 ms (20 Hz), not 30 Hz (`Heatmap_Create&Send.py:204`, `brightnessThreshold.py:24`).
- **ESP32-S3 caveat:** if the board is built with USB-CDC-on-boot, `Serial` is the USB CDC port and the baud setting is ignored. Board config is not in source (see `hardware-profiles.md`).

## 7. Frame ordering, duplicates and loss

- The frame ID is transmitted but **ignored by the decoder** ("Apply valid frames in arrival order", `.cpp:87`).
- There is no duplicate detection, no reordering, no gap detection and no staleness timeout. **The last valid frame stays displayed indefinitely** if the link drops.
- UART preserves order, so reordering only matters for future transports.

## 8. Known encoder/decoder inconsistencies

| # | Inconsistency | Evidence | Impact |
|---|---|---|---|
| P-1 | 24-patch V1 encoder against a 16-patch-only V1 decoder | `brightnessThreshold.py:16-18` vs `.cpp:13,88` | **No 24-patch binary path is decodable today.** Verified: fixtures `b24_*` rejected. |
| P-2 | Grid shape 4×6 (brightness) vs 6×4 (DIS, edge) | `brightnessThreshold.py:16-17` vs `DIS.py:20-21` | Same index means a different image region. |
| P-3 | Sparse `b<<2|d` vs dense `e*3+d` | §5.1 | Packets from one are invalid or misinterpreted under the other. |
| P-4 | SK17 big-endian frame ID, sum checksum, `AA55` marker vs V1 | `main:…pipeline.py:217-220` | SK17 can't be decoded by V1 firmware. |
| P-5 | CSV sender (24) vs CSV receiver (16) | §1 | Legacy. Do not use. |
| P-6 | Encoder accepts N from 2 to 254; decoder fixes N at compile time | `.cpp:21-24` | The patch count is effectively a firmware build constant. |

## 9. Golden fixtures

Implemented as a Phase 1 spike in `spikes/phase1-protocol-verification/`:

- **Producer:** `gen_fixtures.py` extracts the real encoder functions from a reference checkout via `ast`. It never executes their module-level camera, serial or model code.
- **Consumer:** `decoder_harness.cpp` `#include`s the **unmodified** firmware sketch by path, with mock Arduino headers. It feeds the bytes through `receiveDepthData()` and checks whether the grid was applied.
- **Result (2026-11-29):** 9 of 9 pass.

| Case | Wire bytes (hex) | Expected |
|---|---|---|
| `h16_all_zero_fid0` | `02010102100101010101010102d800` | accept, all 25 %, 1 Hz |
| `h16_ramp_fid1` | `0301010b1001245689a01245687c00` | accept |
| `h16_all_max_fid65535` | `0e01ffff10aaaaaaaaaaaaaaaaac00` | accept, all 100 %, 4 Hz |
| `h16_fid256_zero_in_header` | `02010c011001245689a01245680b00` | accept (COBS handles a 0x00 in the frame ID) |
| `h16_bitflip` | `0301070b1001245689a01245683f00` | reject (CRC) |
| `h16_truncated` | `0301070b1001245689a0124500` | reject (length) |
| `h16_two_packets` | two frames back to back | accept, last wins |
| `b24_all_zero` | `0201010218010101010101010101010102c100` (19 B) | reject (N≠16) |
| `b24_levels` | `0301010f18048048048048048048048048ac00` | reject (N≠16) |

Phase 3 promotes this into the simulator's test suite. It will pin the reference commit SHA in a fixture manifest, so the tests stay runnable without the reference repository; see the roadmap.

## 10. Phase 3 implementation

- **Codec:** `backend/medt_sim/comms/v1.py`.
  - Production-derived encoder functions `pack_states`, `crc8`, `raw_frame`, `cobs_frame` and `build_packet`.
  - Simulator-specific host decoder `decode_frame`, with rejection reasons labelled host-inferred, and `StreamDeframer`.
- **Golden fixtures:** `backend/medt_sim/comms/fixtures/v1_golden.json`.
  - 19 cases: 12 valid (16 and 24 patches) and 7 malformed.
  - Generated by `scripts/generate_v1_fixtures.py`, which extracts the reference encoder with `ast` at `27a34f6` and records the source files' sha256.
  - `--check` re-verifies them against a reference checkout. The tests run without one.
- **Wire-id handling:**
  - the wire id is a 16-bit counter per comms session that wraps 0xFFFF -> 0;
  - it is separate from the host `packet_seq`, which never wraps;
  - the legacy firmware ignores the id (verified natively).
- **Legacy behaviours preserved (not fixed):**
  - a truncated frame without a delimiter merges with the next frame and the merged frame is rejected;
  - an input overflow beyond the 14-byte input buffer (`encodedPacketSize` for 16 patches) discards until the next delimiter;
  - with back-to-back frames, the last wins.

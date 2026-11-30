# Phase 1 spike: V1 protocol golden fixtures and native firmware execution

These are simulator-specific tools, and are not production code. They prove two things:

- golden packets can be generated from the **real** encoder;
- the **unmodified** ESP32 decoder sketch can be compiled and run natively.

Nothing from the MED-T repository is copied here: both tools read the reference checkout by path.

## Requirements

- A read-only checkout of `McMaster-MED-T/MEDT_SensorySubstitution` at `Full-Pipeline-LED-Array` `27a34f6`.
- Python 3 (standard library only).
- g++ with C++14 (tested with MinGW g++ 6.3.0).

## Run (Git Bash)

```bash
REF=/path/to/MEDT_SensorySubstitution
OUT=$(mktemp -d)
python -I gen_fixtures.py "$REF" "$OUT/fixtures.txt"
g++ -std=c++14 -Wall -Imock_arduino \
  -DMEDT_SKETCH="\"$REF/MedT-ESP32 test/scripts/Individual_Testing/ESP32_CodeForHeatmap.cpp\"" \
  decoder_harness.cpp -o "$OUT/harness"
"$OUT/harness" "$OUT/fixtures.txt"
```

## Result recorded 2026-11-29

`ALL PASS (0 failures)`: 9 cases (5 accept, 4 reject). Both 24-patch packets are rejected by the 16-patch decoder. See `docs/binary-protocol.md` §9 for the byte table.

## Files

| File | Role |
|---|---|
| `gen_fixtures.py` | `ast`-extracts `pack_states`, `crc8`, `build_packet` and their constants from the two production encoders. Their camera, serial and torch code is never executed. |
| `decoder_harness.cpp` | `#include`s the sketch, feeds the bytes to `Serial`, checks `depthGrid`, and runs one `loop()`. |
| `mock_arduino/` | Minimal mock of `Arduino.h`, `Wire.h` and `Adafruit_PWMServoDriver.h`. |

Phase 3 replaces this spike with `simulator/protocol/fixtures/` and `simulator/firmware/native/`.

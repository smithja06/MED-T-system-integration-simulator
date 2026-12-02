# Native Firmware Host

**Label:** *Production ESP32 LED firmware (unchanged sketch, native build, mock HAL), 16 patches only.*
This is the real V1 LED sketch compiled for the host CPU. It is **not** an ESP32-S3, not physical LEDs, and not ERM hardware.

## 1. What runs

| Piece | Path | Kind |
|---|---|---|
| Sketch | `backend/medt_sim/comms/native/vendored/ESP32_CodeForHeatmap.cpp` | **Unmodified production firmware.** Git blob `dcaea93`, sha256 `0e399dc3…` (pinned in `vendored/PROVENANCE.json`, stored `-text` in `.gitattributes` so line endings never change). |
| Mock HAL | `native/mock/{Arduino.h, Wire.h, Adafruit_PWMServoDriver.h}` | Simulator-specific |
| Host | `native/host_main.cpp` | Simulator-specific. `#include`s the sketch through `MEDT_SKETCH`. |
| Bridge | `backend/medt_sim/comms/native_host.py` (`NativeFirmwareHost`) | Simulator-specific |
| Build | `scripts/build_native.py` | Refuses to build if the sketch hash differs from the manifest |

`test_vendored_sketch_is_unmodified` checks the hash on every test run.

## 2. Mock HAL semantics

- **Virtual clock.** `mock::now_us` is a 64-bit virtual microsecond clock.
  - `delayMicroseconds(n)` and `delay(ms)` advance it.
  - `millis()` and `micros()` read it.
  - Nothing sleeps.
- **Serial.** An RX deque of `(arrival_us, byte)`. `available()` and `read()` only see bytes whose arrival time is at or before `now_us`, so a frame can be split across `loop()` calls exactly as the UART schedule dictates.
- **GPIO and PCA9685.** Every `digitalWrite`, `setPin` and `setPWMFreq` raises an event *before* the state changes. This lets the host integrate the previous state over the elapsed interval. `setPin` clamps its value to 0..4095, as the Adafruit driver does.
- **I²C time is not modelled.** `setPin` takes zero virtual time. See the limitations section.

## 3. IPC (line protocol over stdin/stdout; not the UART protocol)

| Command | Meaning |
|---|---|
| `RX <t0_us> <byte_us> <hex>` | Queues bytes. Byte *i* arrives at `t0 + (i+1)·byte_us` (its stop bit). Used by the FW-01 tests. |
| `RXV <hex> <t_1> … <t_n>` | Phase 3.1. Queues bytes with explicit integer arrival times (non-decreasing). The runtime uses it to pass the exact arrival of each byte, rounded up to the first readable µs, and only after that byte has arrived on the virtual UART. |
| `RUN <until_us>` | Calls `loop()` until the clock reaches `until_us`, at most 10 s of virtual time per request. |
| `STATE` | Reports the state without running. |
| `QUIT` | Exits cleanly. |

**Replies** are single-line JSON with these fields:

- `depth` and `blink`: the sketch's own arrays, in logical patch order;
- `led_on`: 16 fractions, physical row-major `r*4+c`;
- `events`: totals;
- `tail`: the last 32 timestamped GPIO and PCA events;
- `rx_pending`, `input_index`, `discarding`;
- `now_us`, `window_us`, `loops`.

**Limits:** line length 16 KiB; `RUN` span 10 s; malformed commands return an error reply and never crash the host.

**LED output** is derived only from the firmware's writes:
`led_on[r][c] += dt · (1 − pwm_c/4095)` while row pin *r* is HIGH.

The sketch multiplexes 4 rows, so the maximum per-LED fraction is 0.25. The UI scales against 0.25.

## 4. Behaviours verified (FW-01)

32 tests in `backend/tests/test_native_firmware.py` run the real executable:

- **Complete arrays.** Full 16-element `depth` and `blink` arrays are checked for every valid golden fixture.
- **Rejections keep the last state.** Every malformed fixture (CRC, COBS, version, patch count, nibble) leaves both the last valid state **and** the LED output unchanged.
- **Split arrivals.** Byte-split arrivals across several `RUN` windows decode correctly.
- **Truncation without a delimiter** merges with the next frame and the merged frame is rejected. This is the legacy behaviour, preserved and documented rather than "fixed".
- **Overflow** of the input buffer (`encodedPacketSize` = 14 bytes for 16 patches, sketch lines 19-25) discards until the next delimiter, then recovers.
- **Frame id is ignored** (duplicates, out-of-order and 0xFFFF→0 wrap all apply); back-to-back frames: last wins.
- **Transpose.** Wire patch `p = r + 4·c` drives physical LED (r, c), i.e. LED index `r*4+c`.
- **Blink.** Brightness bits 0/1/2 give 1/2/4 Hz blinking; 4 Hz shows alternating 125 ms windows.
- **Timing and IPC robustness.** `loop()` costs 4000 µs virtual. Malformed IPC and IPC timeouts raise truthful errors. A start-up failure leaves no child process.

## 5. Process lifecycle (owned by the comms session)

- **One process per comms session.** It is started by `CommsEngine.start()` and never shared or inherited.
- **Transactional startup (Phase 3.4).** `launch()` acquires the child (`proc` is set as soon as Popen returns) and starts the readers; `handshake()` is bounded by `timeout_s`. Neither stage cleans up.
  - The provisional session owns the host from before launch.
  - A failed start is rolled back with the same `close()`/`released` contract as Stop.
  - Anything left unreleased stays owned in `start_failed` (Start refused; Stop retries).
- **Shutdown escalates** with bounds: `QUIT` → `terminate()` → `kill()`. The exit reason is recorded (`exit_info`).
- **Phase 3.3 cleanup.** `close()` never raises and can be retried.
  - Process state comes from `Popen.poll()`; a `wait()` exception is recorded, not trusted.
  - Once the process has exited, stdin, stdout and stderr are closed independently and verified with `.closed`.
  - `released` = process exited and all three streams closed.
  - A session is cleared only when its host is released; otherwise it stays `retiring` and Stop retries only the outstanding streams.
- **If the child dies unexpectedly,** the next request raises `NativeHostError`:
  - the session goes to `error`;
  - the packet record is `native_host_failed`;
  - the UI shows the error.

  It is never replaced by a mock.
- **IPC timeout** (default 2 s) marks the host `failed`.
- **Stuck workers (Phase 3.2).** Stop never closes the child underneath a live worker or an in-progress tick: it closes the host only once no owned worker thread is alive and it holds the tick lock. Until then, Stop raises `CommsStopTimeout`, the session stays `retiring` with the child open, and Stop can be retried. A worker inside a hung IPC call is bounded by the IPC timeout. See `phase-03.2-handoff.md`.

## 6. Build, discovery and failure reporting

```powershell
.\.venv\Scripts\python.exe scripts\build_native.py              # uses $env:MEDT_SIM_CXX or g++
.\.venv\Scripts\python.exe scripts\build_native.py --cxx C:\MinGW\bin\g++.exe
```

- **Flags:** `-std=c++14 -O2 -static` (the Windows build is static, so no MinGW DLLs are needed).
- **Validated compiler:** MinGW.org g++ 6.3.0 on Windows 11. No other compiler has been tested.
- **Output:** `build/native/medt_fw_host.exe` plus `build_info.json` (compiler version, flags, sketch hash). `build/` is git-ignored.
- **Compiler errors** are printed verbatim and the script exits non-zero.
- **Discovery** (`native_host.find_executable`) checks `MEDT_SIM_FW_HOST` if set, otherwise the default path above. No other locations are searched, and the API cannot choose an executable.
- **If the executable is missing,** the legacy profile is shown as **unavailable**, with the missing file name and the build command. The experimental receiver and all Phase 2 features keep working.
- `scripts/setup_windows.ps1` builds the host automatically when a compiler is found.

## 7. Delivery timing (Phase 3.1)

- **Only arrived bytes.** The runtime hands bytes to the firmware only once their exact arrival time is at or before the tick horizon, and the mock Serial additionally gates every read by arrival time.
- **Decode timing.** A native packet is *decoded* only when the firmware has consumed its delimiter (bytes fed − `rx_pending`).
- **Application.** A packet is *applied* (`firmware_observed`) only when the firmware's own depth/blink arrays equal the frame's states.
- **Overshoot.** `RUN` finishes the `loop()` in progress, so the firmware clock can end past the horizon. The sketch also reads Serial inside its row multiplex loop (line 179), so decode and application times are recorded as the firmware clock at the end of the window.
- **Limitation.** Bytes that arrive between the horizon and that clock are handed over on the next tick, so the firmware may see them up to one `loop()` later than a continuously clocked model would.

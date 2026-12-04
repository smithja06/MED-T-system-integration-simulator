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

## 8. IPC reply contract and request correlation (Phase 3.6)

This applies to the internal host IPC only. The MED-T V1 UART format, the sketch and the fixtures are unchanged.

- **Requests.** Every ordinary request is sent as `@<id> <OP> …`. The id is strictly increasing and scoped to one `NativeFirmwareHost` instance; a replacement host starts a fresh id scope and a fresh reply queue.
- **Replies.** The C++ host echoes `"id":<id>` in every reply. Bare requests (no `@`) are still accepted, so the cleanup `QUIT` is unchanged. A malformed `@` prefix is answered without an id.
- **Accepting a reply.** A reply is accepted only if all of these hold:
  - it is a JSON **object** (an array, string, number, boolean or null is rejected);
  - its `id` equals the pending request's id;
  - for `ok:true`, its `cmd` is the operation's reply type (`RX`→`rx`, `RXV`→`rxv`, `RUN`→`run`, `STATE`→`state`);
  - it has exactly the documented fields with valid types (`REPLY_SCHEMAS`): non-negative integers, 16-element `depth`/`blink`/`led_on` arrays, finite `led_on` values in [0, 1], an `events` object, and `tail` entries of at most 32 `[t, kind, ch, v]`.
- **Startup.** The `ready` line has no id and is accepted only by the handshake, which checks its exact shape.
- **Fail closed.** Any violation raises `NativeProtocolError` and marks the host failed: non-object JSON, a missing/extra/ill-typed field, the wrong cardinality, a non-finite number, the wrong operation, or a wrong, missing, stale or duplicate id. The same applies to malformed JSON, a timeout or EOF. After that, every later request is refused, so alignment is never "recovered" by discarding lines, and a delayed reply can never satisfy a later request.
  - Ownership of the process, pipes and readers is unaffected: Stop and shutdown retire a failed host with the normal cleanup contract.
- **Correlated errors.** An `ok:false` reply carrying the right id (for example "RUN span exceeds 10 s") rejects only that request; the host stays usable.
- **Runtime.** Any `NativeHostError` puts the session in `error`. Manual Send gets a structured error (API 502 `native_host_failed`, then 409 while the session is not running). A continuous worker stops making requests and stays owned until reaped. Packet traces record `native_host_failed`; success counters are not incremented.

## 9. IPC validation boundary and operation semantics (Phase 3.7)

A reply reaches the runtime only after all of these stages pass, in order:
1. JSON syntax;
2. object shape;
3. request id;
4. operation;
5. exact field set;
6. total numeric domains;
7. operation semantics against the host's firmware model (`_FwModel`).

The model is committed only after every stage passes. Any failure, including an unexpected exception inside a validator, raises `NativeProtocolError` and fails the host closed (§8). A correlated `ok:false` rejection is still not a protocol violation.

**Numeric validation is total.** Types are checked before any arithmetic or conversion:
- `bool` never counts as a number;
- integers must be `type(v) is int`, compared with exact bounds (int64; arbitrarily large JSON integers are rejected by comparison, never converted);
- floats must be finite;
- strings, null and fractions are rejected where an integer is required.

**Firmware facts the checks rely on** (derived from the pinned sketch and the mock HAL):
- The mock advances time only in `delayMicroseconds`. `loop()` runs 4 rows × `delayMicroseconds(1000)`, so `LOOP_US = 4000`.
- `RUN <until>` takes an **absolute** virtual time; the C++ host calls `loop()` while `now < until`.
- The sketch reads Serial at the start of `loop()` and after every row, so the last read happens at the reply's `now_us`. Each read stops at the first byte that has not arrived.
- `depthIntensity = {25, 60, 100}` and the globals are zero-initialised, so depth ∈ {0, 25, 60, 100} and blink ∈ {0, 1, 2}.
- Each loop makes exactly 16 `setPin` calls and 20–24 `digitalWrite` calls. `setPWMFreq` runs only in `setup()`.
- An LED is lit only while its row is HIGH (1000 of every 4000 µs).

| Operation | Advances firmware time | Changes receiver state | Consumes pending bytes | Semantic checks |
|---|---|---|---|---|
| Handshake (`ready`) | – | – | – | Exact shape, no id. Model starts at `now_us`, nothing pending, zero outputs, window 0, empty trace. |
| `RX t0 byte_us hex` (FW-01) / `RXV hex t…` (runtime) | no | queue only | no | `queued` = n; `rx_pending` = previous + n. The arrival times are computed exactly as the C++ host computes them. **`RX` is now atomic** in the host (parse-then-queue, like `RXV`), so a rejected request changes nothing. |
| `RUN until` (`until > now`) | yes | yes | yes | `until ≤ now_us < until + LOOP_US` (at most one loop of overshoot); `window_us = now_us − previous now`; `1 ≤ loops ≤ window_us`. `rx_pending` = previous − exactly the longest FIFO prefix with arrival ≤ `now_us` (nothing is consumed before it arrives; everything that has arrived is consumed). Depth/blink/input index/discarding change only if bytes were consumed. Events: Δpca = 16·loops, Δgpio ∈ [20·loops, 24·loops], Δfreq = 0. Trace is non-empty, time-ordered and inside `[now_us − window_us, now_us]`. `led_on ≤ 0.25`. |
| `RUN until` (`until ≤ now`) | no | no | no | `now_us` unchanged, loops 0, window 0, nothing consumed, outputs unchanged |
| `STATE` | no | no | no | Must repeat the last confirmed state exactly: time, pending count, window, outputs, LED drive, events, trace |
| `QUIT` | – | – | – | Cleanup only; no reply is read (ownership-aware `close()`) |

Trace retrieval is part of the `RUN`/`STATE` replies (`tail`, `events`); there is no separate operation.

**Trust boundary.** These checks reject structurally valid but impossible replies, using the request parameters, the virtual timeline and the known receive queue. They do not re-implement the firmware's packet decoding in Python, and a child that fabricates an entirely self-consistent execution history is outside the threat model. Nothing here proves firmware execution cryptographically.

**Runtime accounting.**
- **Validation before commit:** a RUN is resolved only after its reply passes every check, and receiver outcomes are planned first and committed together.
- **Transport kept:** on any native failure, the virtual-transport events that genuinely happened stay recorded (`stage` keeps `delivered` / `transmitting` / `queued`, along with delivery times and byte counts).
- **Outcomes marked failed:** each unresolved receiver outcome becomes `native_host_failed` (never accepted, rejected or applied), and no success counter moves.
- **Health:** the session goes to `error`, the published output is withheld, and a non-protocol exception in receiver processing also fails the host closed.

## 10. Exact execution invariants and exactly-once accounting (Phase 3.8)

**Source identity.** Everything below is derived from the pinned sketch (blob `dcaea93`) and the simulator's mock HAL. Changing the sketch means re-deriving these constants and updating `native_host.py`.

### Exact clock

RUN from the confirmed time `t0` to the horizon `h` runs `N = max(0, ceil((h − t0) / 4000))` loops, computed in integer arithmetic. The reply must report exactly all of these:
- `now_us = t0 + 4000·N`;
- `window_us = 4000·N`;
- `loops = N`;
- Δpca = 16N, Δgpio ∈ [20N, 24N], Δfreq = 0.

The `setup()` event baseline is deterministic: gpio 4 (`digitalWrite(LOW)` ×4; `pinMode` emits nothing), pca 4 (`setPin` ×4) and freq 1 (`setPWMFreq`). So the first window is validated too, and a genuine STATE right after start matches it.

### FIFO and delimiter causality

- **Tracked queue.** The host keeps every accepted queued byte as `(arrival_us, value)`. An RX/RXV acknowledgement must report exactly the bytes submitted, and a rejected RX/RXV leaves the queue unchanged.
- **Consumption.** After RUN, the consumed bytes are exactly the longest FIFO prefix with arrival ≤ the loop-ending time, because that is when the last Serial read happens.
- **Parser replay.** The sketch's `receiveDepthData()` bookkeeping (not its decoder) is replayed over the consumed prefix:
  - a `0x00` calls `applyPacket()` only if not discarding, then resets the index to 0 and clears discard;
  - any other byte is stored while `inputIndex < 14`, and sets discard otherwise.

  This predicts `input_index` and `discarding` exactly, and whether `applyPacket()` can have changed the decoded state: that requires a delimiter, while not discarding, with `inputIndex == 14`.
- **What it checks.** Without such an event, `depth` and `blink` must be unchanged. Parser bookkeeping (index, discard) and time-dependent LED drive and blink may still change. A consumed delimiter is **necessary** for an application, not proof that the firmware accepted the frame (a CRC failure is still possible).

### Complete reply boundary

The stages run in order:
1. **Framing:** the reader uses `readline(16385)`; an oversized line is drained in bounded chunks and reported as oversized, never accumulated.
2. **Size:** `MAX_REPLY_CHARS = 16384`. The largest valid reply is under 3 KB (16-element arrays and at most 32 trace entries, regardless of the RUN window, which is capped at 10 s); a line-length check at decode adds defence in depth.
3. **Text:** strict UTF-8.
4. **JSON:** any decoder exception fails closed (`JSONDecodeError`, `RecursionError`, the int-digit `ValueError`, …).
5. **Object shape, request id, operation, exact fields and total numeric checks** (§8, §9).
6. **Exact semantics** (above).
7. **Commit** of the confirmed state.

Every failure raises `NativeProtocolError` and marks the host failed, keeping the last confirmed state. Later requests are refused, ownership is unchanged, and a replacement host gets a fresh queue and id scope.

### Confirmed-state ownership

The confirmed state is held in tuples. Replies returned to callers are separate objects, so mutating them (including nested trace entries) cannot affect later validation.

### Exactly-once transport accounting (runtime)

- **One commit point.** `_tick` commits the UART's deliveries (`_on_arrivals`) **once**, immediately after `uart.advance(horizon)` and before any receiver processing.
- **Failure handler.** It never re-accounts transport; it only marks unresolved receiver outcomes `native_host_failed` (or `receiver_failed` for the in-process experimental receiver).
- **Receiver outcomes** are planned first and committed together, for both profiles.
- **Conservation identities** (asserted in tests):
  - `counts.delivered == uart.frames_delivered` = the number of records with a delivery time;
  - `counts.bytes_delivered == uart.bytes_delivered`;
  - `applied ≤ accepted ≤ delivered`;
  - no failed record is also applied.

### Test methodology

`test_comms_phase38.py` tests properties over deterministic, seeded, bounded workloads on real children. Authentic replies must be **accepted**, which proves the model matches the real firmware; targeted mutations must be **rejected** and leave the host failed closed. It covers:
- the clock oracle over boundary-adjacent horizons;
- the setup baseline;
- seeded frame schedules: complete, partial, malformed, empty, oversized/discarding and split across RUNs, with delimiters exactly on and 1 µs after a read boundary;
- queue and parser contradictions;
- a 14-case decoding and validation boundary table, plus real-reader UTF-8 and oversize faults;
- aliasing;
- exactly-once accounting under late and early failures, across manual, continuous, batch and both profiles, plus a seeded conservation property;
- runtime recovery with a held reader.

## 11. Complete framing, recoverable accounting and unique packet outcomes (Phase 3.9)

### IPC framing

- **What counts as a frame.** A reply is decoded only once its line terminator has been read. stdout is a text pipe with universal newlines, so LF and CRLF both terminate a frame; the terminator is normalised before the reader sees it.
- **Size bound.** `MAX_REPLY_CHARS` (16384) bounds a frame's **content**, terminator excluded. The exact maximum is accepted; one character more is oversized.
- **Unterminated lines.** The reader reads with `readline(MAX_REPLY_CHARS + 1)`, which stops short of the limit without a terminator only at EOF. Such a tail is published as **TRUNCATED** and fails the host closed, however valid its JSON is. EOF never completes a frame.
- **Oversized open lines.** These are reported **immediately**: the OVERSIZE marker is published as soon as the bound is exceeded, so the pending request fails at once rather than at its timeout. The reader then discards the rest of that line in bounded chunks and keeps owning the stream until EOF. Nothing accumulates, and no new blocking cleanup path is added: close() still ends the reader by closing the pipe.
- **Invalid UTF-8.** This publishes UNDECODABLE.
- **Every marker fails closed.** Each marker raises `NativeProtocolError` ("malformed native reply …"). During startup the handshake reports it as "malformed startup handshake".

### EOF and host health

| Situation | Outcome |
|---|---|
| Complete valid reply, then EOF | The reply is a genuinely completed operation and is committed. The host is then failed and the session halted (below) |
| Incomplete reply, then EOF | TRUNCATED: the request fails, the host fails closed, the last confirmed firmware state is kept, and nothing is applied |
| EOF while idle | The reader marks the host failed immediately, with the most specific reason (EOF, truncated or not UTF-8), and calls `on_unexpected_eof` |
| EOF during cleanup (`close()` sets `_closing`) | Normal; nothing is failed |

The runtime's `on_unexpected_eof` handler moves a running session to `error` at once. An exited child is therefore never advertised as healthy, Send and Advance are refused, completed history is kept, and Stop releases the host by the existing ownership rules.

### Transport-event ownership

- **Delivery events.** Each delivered byte is a delivery event with a stable identity: the UART event `seq`, per session, never the 16-bit wire id.
- **The journal.** `VirtualUart.advance` retains every event in an **unacknowledged journal**. The runtime commits events with `_account_transport`, starting from its cursor `accounted` (the next event to commit). Each event's assignments are followed by a cursor increment, and the committed prefix is then **acknowledged**, which discards it from the journal.
- **Where it runs.** The UART advance, `vt_us = horizon` and the accounting all happen in one session-lock section, which is the transport transaction.
- **Bound.** The journal holds at most the events since the last acknowledgement: one advance's worth, at most the FIFO capacity, because an error state stops further ticks.

### Accounting failure policy

1. The retained batch is reconciled exactly once, straight away; the cursor skips already-committed events, so nothing is lost or duplicated.
2. The session enters `error`. Send and Advance are refused and `CommsAccountingError` is raised.
3. Delivered packets without a receiver outcome become `receiver_unresolved`, because the receiver was never given those bytes.
4. If reconciliation also fails, the events stay owned and visible as `transport_events_outstanding`. Stop retries reconciliation before classifying packets. If that fails too, Stop still releases resources, reports the obligation in `cleanup_errors`, and keeps it in the stopped session's journal.
5. A packet with known delivery is never `not_delivered`. Known delivery means it was accounted, or its last byte is a journaled event.

### Packet outcomes and decoder events

- **Four identities** are distinguished:
  - the transmitted packet: `(session, packet_seq)`;
  - the delivery event: `(session, UART seq)`;
  - the receiver (decoder) event: one per processed delimiter or overflow, attributed to the packet that delivered that byte;
  - the packet outcome: `result`, at most one terminal value.
- **Retained events.** Every decoder event is kept in the packet's `receiver_events`, bounded at 16, with `receiver_events_dropped` counting any overflow. Each event records its delivery-event id, byte index, accepted flag, reason, basis and time.
- **One outcome per packet.** Outcomes are planned per packet, for both profiles, before anything is committed. The **first** outcome is terminal, so a later rejection never recounts or overwrites it, and the primary `reason` is the first rejection's. The one exception: an acceptance supersedes an earlier rejection of the same packet. The rejected counter is then corrected, so each packet is in at most one terminal counter, and the rejection stays in `receiver_events`.
- **Incomplete frames.** A transport-incomplete frame is a terminal `incomplete` only if no receiver outcome exists; otherwise `frame_incomplete` records it.
- **Legacy16.** Decoder events are host-inferred (`basis: host_inferred`). Only `applied` is a firmware observation (`firmware_observed`). The sketch exposes no decoder events and none are fabricated.

### Snapshot ownership and concurrency

- **Whole transactions only.** Every UART mutation (enqueue and the transport transaction) happens under the session lock, so a status snapshot sees whole transactions. During a native RUN it shows the committed transport state at the new `vt_us` and the previous window's output.
- **No waiting.** Snapshots never wait for IPC: they take only the session lock, never the tick lock.
- **No aliasing.** Packet records, the output, `send_once` results and the worker log are deep copies, so caller mutation cannot reach runtime history.

### Public communication operation matrix (Phase 3.9)

| Operation | Owner / locks | Inputs | Time | Transport events | Accounting commit | Receiver-outcome commit | Snapshot semantics | Failure state | Recovery / cleanup |
|---|---|---|---|---|---|---|---|---|---|
| `start()` | lifecycle lock; new session owns source, UART, receiver, host | requested config (validated) | `vt_us` 0 | none | – | – | `starting` → `running` | `start_failed` if rollback is incomplete; otherwise cleared | rollback with `close()`/`released`; Stop retries |
| `send_once()` | `op_lock` (tick); `s.lock` per transaction | none (idle transmission required) | +1 period | generated → UART journal | transport transaction under `s.lock` (UART advance, `vt_us`, cursor commit, ack) | planned per packet, then committed under `s.lock` | whole transactions only | `error` on accounting (`CommsAccountingError`), IPC (`NativeHostError`/`NativeProtocolError`) or receiver failure | Stop |
| `advance_once()` | same | none | +1 period | delivers only | same | same | same | same | Stop |
| `set_continuous(True/False)` | lifecycle lock; worker owned until its thread ends | bool | worker ticks as `send_once` | as `send_once` | as `send_once` | as `send_once` | as `send_once` | worker records the error and ends; session `error` | Off/Stop reap confirmed-dead threads |
| `snapshot()` / status / publisher | `s.lock` only (never `op_lock`, never IPC) | history length | – | reads journal size | – | – | deep copies of output, worker log and records; committed state only | – | observational |
| `packet(session, seq)` | `s.lock` | session id, packet seq | – | – | – | – | deep copy of the stored record | – | observational |
| `stop()` | lifecycle lock → workers joined → `op_lock` → host closed | – | – | retained journal reconciled first | `_account_transport` before classification | none (unresolved packets classified: delivered → `receiver_unresolved`, otherwise `not_delivered`) | `stopping` → `stopped` / `retiring` | `retiring` + `CommsStopTimeout` while resources stay owned | retry Stop |
| `shutdown()` | `stop()` + publisher join | – | – | as Stop | as Stop | as Stop | – | `released: False` + outstanding | retry |
| Native `launch`/`handshake` | host owns the child, pipes and readers | – | – | – | – | – | – | `NativeHostError`; a truncated, oversized or undecodable READY gives "malformed startup handshake" | `close()` |
| Native `request` (RX/RXV/RUN/STATE) | host `_lock` (one request in flight) | correlated `@id` line | RUN: exact clock | – | firmware model committed only after framing, decoding, shape, correlation and semantics pass | – | replies never alias the confirmed state | any violation: host failed closed; an unexpected EOF fails it at once | owner Stop / `close()` |

## 12. Transaction integrity and lifecycle consistency (Phase 3.10)

Phase 3.10 replaces several per-assignment fixes with one transaction model. Every shared state update has exactly one owner and one commit point (inventory below).

### Actual IPC terminators

Phase 3.9 read stdout through Python's universal-newline translation, which turns a lone CR into a line end. A RUN reply ending in CR, followed by EOF, was therefore committed. The stdout text wrapper is now reconfigured with `newline="\n"` before the reader starts. Lines then end **only** at LF and keep their actual terminator. Strict UTF-8 decoding, stdin and stderr are unchanged.

| Received | Outcome |
|---|---|
| `content\n` or `content\r\n` (a CRLF may arrive split across writes) | A complete frame; the content is published without its terminator |
| `content\r` then EOF (a partial CRLF), or any content then EOF | TRUNCATED: fails closed, nothing is committed |
| A CR not immediately followed by LF (`\rX…`, or a lone CR inside the line) | BARE_CR: fails closed ("CR not followed by LF inside the message") |
| Content of exactly `MAX_REPLY_CHARS` with LF or CRLF | Accepted (each read is bounded at `MAX_REPLY_CHARS + 2`) |
| One character more | OVERSIZE, reported immediately; an open line is discarded in bounded chunks |
| Invalid UTF-8 | UNDECODABLE: the reader ends and the host fails closed |
| A complete reply, then EOF | The completed operation stays committed; the host then fails and the session halts |
| EOF during `close()` | Normal |

The authentic Windows native host emits CRLF, so complete CRLF is the production path.

### Startup promotion

- **Failures are recorded, whatever the state.** The reader's EOF callback stores `host_failure` under the session lock in any session state, not only `running`.
- **Promotion is one lock section.** Start moves `starting` to `running` in a single session-lock section that re-checks every startup condition: no recorded host failure, `host.failed` unset, the process alive, and the stdout reader alive.
- **Before that point:** a failure makes Start roll back, with the Phase 3.4 contract: `close()` + `released`, and `start_failed` if anything is still owned. No invalid running state is published.
- **After that point:** the callback moves the running session to `error`.
- **Locks.** The callback takes only the session lock and the promotion holds no IPC, so there is no lock-order inversion. The lifecycle lock is held only across the bounded handshake, as before.

### Delivery-event accounting

The authoritative state is one immutable `TransportLedger`: the cursor `accounted`, `bytes_delivered`, `packets_delivered`, and `unprojected` per-packet transport facts. `_account_transport` runs in four steps, all under the session lock:

1. **Prepare** (`_prepare_transport`). Pure: it validates that the journal events are contiguous from the cursor and builds the next ledger. A failure here commits nothing.
2. **Commit.** `s.ledger = new` is a single reference assignment and the only commit point. The cursor, the counters and the facts therefore change together, so an event is either uncommitted or committed exactly once.
3. **Project** (`_project_transport`). Idempotent. It writes the facts onto packet records (forward-only stage, `vt_delivered_us`, `frame_incomplete`, in-flight release) and sets the counters from the ledger. It never counts anything itself.
4. **Acknowledge.** The UART journal is acknowledged up to the ledger cursor, only after the commit.

Recovery repeats the same call:
- Committed events are skipped by the cursor, so a failure after the commit (Codex's reproduction) cannot replay an event.
- Projection and acknowledgement are re-applied harmlessly. An acknowledgement that fails, even part-way, leaves only committed events in the journal, and these are recognised as committed.
- The guarantee covers recoverable in-process exceptions. Interpreter or process destruction is out of scope.

### Physical release, accounting and retirement

| | Physical release | Accounting reconciliation | Retirement |
|---|---|---|---|
| **Meaning** | No live worker, process, pipe or reader | Every delivery event committed and every fact projected | The session is no longer current |
| **Achieved by** | Stop / Shutdown (unchanged contract) | `_account_transport` on every Stop attempt | Both of the previous columns |

- **Unreconciled sessions stay current.** If events remain after physical release, the session stays **current** in `unreconciled` and owns its journal. That is at most one advancement's events, because the session halted at the first failure.
  - Start is refused with `CommsAccountingOutstanding` (HTTP 409 `accounting_outstanding`).
  - Send, Advance and Continuous are refused (the session is not running).
  - `packet()` and the snapshots keep working. The snapshots report `transport_events_outstanding`, `transport_projection_pending` and `accounting_complete`.
- **Stop is never a no-op while anything is outstanding.** Each Stop retries reconciliation, also when nothing physical remains, then classifies packets. A packet with known delivery is never `not_delivered`. Records stay reachable through the history, so later reconciliation still projects onto them. The session becomes `stopped` (retired) only when nothing is outstanding.
- **Shutdown** reports three things separately:
  - `released`: physical release;
  - `accounting_outstanding`: outstanding events;
  - `retired`: whether the session was retired.

  Physical resources are never held just because accounting cannot complete.

### Enqueue publication

Sequence allocation, the UART enqueue and the commit of the packet record and counters run in **one** session-lock section. Allocation stays in local variables until the commit.

A failure before the commit rolls back:
- the UART (`VirtualUart.checkpoint()`/`rollback()`: FIFO, wire schedule, fault RNG and counters);
- the state source.

The send then fails. Nothing is orphaned, no sequence number is consumed, and the session stays running, so the next send is identical to an untouched control. Snapshots therefore see the whole enqueue or none of it. Snapshots taken outside the transaction (between transport and receiver, or during native IPC) never wait and show the last committed boundary.

### Packet stage and receiver evidence

- **Stage only moves forward.** `stage` is the furthest point reached: queued < transmitting < delivered < decoded < applied. The terminal stages are `dropped`, `overflow` and `abandoned`. A later transport fragment can no longer regress `decoded` to `delivered`.
- **Two dimensions:** transport is `vt_delivered_us` and `frame_incomplete`; the receiver is `receiver_events` and `result`.
- **Incomplete frames.** A transport-incomplete frame becomes a terminal `incomplete` through the same outcome planner as decoder verdicts, in delivery-event order. For legacy16 it is resolved once the firmware has consumed that byte.

### Mixed-frame attribution

Both receivers end a frame exactly at a 0x00 byte, so transport byte provenance identifies every packet whose bytes formed a frame.

- **Decoder events** record `sources` (packet seqs) and `mixed`.
- **Packet outcomes.** An outcome taken from a mixed frame keeps the terminating packet's identity, with `frame_provenance: "mixed"`, `frame_sources` and a reason saying it is not an independent decode of that packet. The decoder evidence itself is unchanged.
- **Legacy16** events stay `host_inferred`. No firmware decoder telemetry is invented.

### Transaction-boundary inventory

| # | Transaction | Owner | Validation / prepared state | Commit point | Failure | Outstanding obligation | Snapshot visibility | Locks | Idempotency | Adjacent |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | Session acquisition and promotion | Engine (lifecycle lock); provisional session owns host and receiver | Handshake validated; `_startup_failure` re-checks health | `s.state = "running"` under `s.lock` | Rollback (`close()` + `released`), or `start_failed` | Unreleased resources (Stop retries) | `starting` → `running`, or cleared / `start_failed` | lifecycle → `s.lock`; EOF callback takes `s.lock` only | Start refused while a session is current | → 3 |
| 2 | Native IPC reply → confirmed state | Host (`_lock`, one request) | Framing, decoding, shape, correlation, semantics (§§ 8–11) | `_model` replaced after validation | Host failed closed | none | Committed state only | Host `_lock`; never `s.lock` | Per request id | → 8 |
| 3 | Packet generation and enqueue | Session (tick lock) | Record and counter deltas prepared; UART checkpoint | Record, counters and sequence numbers committed under `s.lock` | UART and source rolled back; send fails | none | Whole enqueue or none | `op_lock` → `s.lock` | n/a (fails cleanly) | → 4 |
| 4 | UART advancement | UART (under `s.lock`) | Exact quanta schedule | Events appended to the journal | n/a | Journal events | With 5 and 6 (same section) | `s.lock` | Events are issued once | → 5 |
| 5 | Delivery-event accounting | Session ledger | `_prepare_transport` (pure, contiguous) | `s.ledger = new` | Nothing committed; reconciled once; session `error` | Events with seq ≥ cursor | Ledger totals | `s.lock` | Cursor skips committed events; projection is idempotent | → 6 |
| 6 | Journal acknowledgement | UART journal | Only seq < ledger cursor | `acknowledge(cursor)` | Committed events stay journaled (harmless) | none | `transport_events_unacknowledged` | `s.lock` | Yes | after 5 |
| 7 | Receiver outcome planning | Session (tick) | Verdicts, incomplete markers, frame sources; one outcome per packet | none (pure) | Receiver-failure path: session `error`, transport facts kept | none | n/a | outside `s.lock` for IPC; plan under `s.lock` | Pure | → 8 |
| 8 | Receiver outcome commit | Session | Planned commits and deltas | `_commit_outcomes` under `s.lock` | n/a (plain assignments) | none | Whole tick's outcomes | `s.lock` | First outcome is terminal | after 7 |
| 9 | Status publication | Engine publisher | Snapshot under `s.lock` (deep copies) | Message replaced under `_pub_lock` with a generation guard | Obsolete snapshot dropped | none | Committed boundaries only | `_pub_lock` → `s.lock` | Yes | reads 1–8, 10–12 |
| 10 | Resource cleanup | Stop (lifecycle lock) | Workers joined; tick lock held | `host.close()` + `released` | `retiring` + `CommsStopTimeout` | Live resources | `stopping` / `retiring` | lifecycle → `op_lock` → `s.lock` | Retries only what is owned | → 11 |
| 11 | Accounting reconciliation | Session ledger | Same as 5 | Same as 5 | Recorded in `cleanup_errors` | Events with seq ≥ cursor | `unreconciled` | `op_lock` → `s.lock` | Yes | → 12 |
| 12 | Session retirement | Engine | Physically released AND nothing outstanding | `stopped`, `_session = None` | `unreconciled` + `CommsAccountingOutstanding` | Journal (current session) | `unreconciled` / `stopped` | lifecycle | Stop retries | — |

### Public operation matrix (Phase 3.10 changes)

This updates the Phase 3.9 matrix above. Rows not listed here are unchanged.

| Operation | Change |
|---|---|
| `start()` | Refused with `CommsAccountingOutstanding` while the current session is `unreconciled`. Promotion re-checks host health atomically (see above) |
| `send_once()` | The enqueue is one transaction; a failure before its commit leaves the session and UART exactly as before |
| `send_once()` / `advance_once()` | Accounting is a ledger commit; the counters come from the ledger |
| `stop()` | Reconciles on every attempt. With nothing physical left but events outstanding: `unreconciled` + `CommsAccountingOutstanding`, retryable |
| `shutdown()` | Returns `{released, retired, accounting_outstanding, error, outstanding}` |
| `snapshot()` | Adds `transport_events_unacknowledged`, `transport_projection_pending` and `accounting_complete`. `awaiting_receiver` now counts packets |
| `packet()` | Reachable for the current (including `unreconciled`) and the last retired session. Records gain `frame_provenance` and `frame_sources`; receiver events gain `sources` and `mixed` |

### Phase 4B integration requirements (status after Phase 4B: see `integrated-runtime.md`)

- **Diagnostics UI.** Presenting outstanding event counts, unresolved totals, receiver-event details, accounting recovery and mixed-frame provenance is deferred to Phase 4B. Phase 3.10 shows only a notice for `unreconciled` and keeps the Stop button available.
- **Tactile output.** A Phase 4B tactile output fed by comms results must treat `mixed` and `host_inferred` evidence as non-authoritative. It must not act on `receiver_unresolved`, `incomplete` or failed outcomes. **Implemented in Phase 4B** (ADR-0014): motors are driven only from the receiver-applied log, and mixed or non-receiver evidence is skipped and reported.

## 13. Operational closure: ledger precedence at Stop and synchronized promotion (Phase 3.11)

Phase 3.11 fixes only the two operational P1 findings from Codex's review of `7a8a710`. Nothing else is redesigned.

**Stop respects ledger-confirmed deliveries.** The `TransportLedger` is authoritative. A delivery it has committed is genuine even while the projection onto the packet record is pending or has failed. `_ledger_deliveries(s)` lists those unprojected deliveries. Both terminal classifiers consult it before choosing an outcome: `_abandon_pending` at Stop, and the accounting-failure path in `_advance_transport`.
- A ledger-confirmed packet is never `not_delivered`/`abandoned`.
- If its frame ended without a delimiter, it is `incomplete` (a transport fact that needs no receiver).
- Otherwise it is `receiver_unresolved`. No receiver evidence existed, so none is fabricated.
- Genuine earlier receiver outcomes are never touched.
- The session still stays `unreconciled` while projection is pending, and Start is refused. A retried Stop projects the timestamps and stages (forward-only) and retires the session. The outcomes, counters (`abandoned`, `unresolved`, `incomplete`, `delivered`) and history agree.

**Native failure and promotion share one synchronization boundary.** `NativeFirmwareHost.health_lock` protects the failure state:
- Every `failed` write takes it, including the reader's EOF record.
- Start's promotion decision holds `session.lock` and then `health_lock` while it checks `host_failure`, `failed`, process liveness and the stdout reader, and sets `running` (`health_failure_locked()`).
- A reader whose body has already ended (`body_done`) also counts as failed, so a reader that has seen EOF but not yet recorded it cannot be mistaken for healthy.

The outcome is one of two orderings:
- **The failure was recorded first.** Promotion is refused and Start rolls back with the usual cleanup contract.
- **The failure is recorded later.** The reader waits for `health_lock`, records the failure after the decision, then invokes `on_unexpected_eof` with **no host lock held**. That callback takes `session.lock` and moves the running session to `error`.

**Lock order:** `session.lock` → `health_lock`. Nothing is acquired under `health_lock`, and no IO or callback runs under it, so it cannot deadlock. The `failed` getter is a single reference read and takes no lock.

**Evidence:**
- `scripts/repro_phase311.py`: 5 cases (four ledger cases across both profiles × projection failing at the first record or after two, plus Codex's startup timing with the real native process). All 5 fail at `7a8a710` and pass now.
- `test_comms_phase311.py`: 22 tests; 18 fail at `7a8a710`.

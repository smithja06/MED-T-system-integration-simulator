# Communications Testing

## Commands

```bash
# build the native host first (once; needs g++)
.venv/Scripts/python scripts/build_native.py

# backend: protocol, UART, receivers, native firmware, runtime, API
PYTHONPATH=backend .venv/Scripts/python -m pytest backend/tests/test_comms_units.py backend/tests/test_native_firmware.py backend/tests/test_comms_runtime.py backend/tests/test_comms_phase31.py

# golden fixtures against the read-only reference checkout (path is the first argument)
.venv/Scripts/python -I scripts/generate_v1_fixtures.py ../medt-ref --check

# Phase 3.1 reproductions of the Codex findings B-01..B-03 (PASS/FAIL per finding)
PYTHONPATH=backend .venv/Scripts/python scripts/repro_phase31.py

# frontend
cd frontend && npm run typecheck && npx vitest run && npm run build && npx playwright test
```

If the native host is not built, `test_native_firmware.py` is skipped with its reason, as are the native cases in `test_comms_runtime.py` and the native Playwright tests. The skip is reported; it is never counted as passing.

## What each suite covers

| Suite | Count | Covers |
|---|---|---|
| `test_comms_units.py` | 50 | Golden byte equality (19 cases); fixture provenance; CRC-8/SMBUS check value and vectors; COBS against independent vectors; nibble order; 15 B and 19 B lengths and serialisation time; encoder strictness; host decoder rejections; streaming deframer (partial, back-to-back, overflow); explicit wire-id wrap; state patterns; UART timing, framing, delay, FIFO bound and overflow, seeded faults, single-bit corruption; experimental receiver acceptance, row-major order, profile mismatch, CRC, COBS and overflow. |
| `test_native_firmware.py` | 32 | FW-01 (see `native-firmware-host.md` §4). |
| `test_comms_runtime.py` | 18 | Subprocess ownership and replacement; packet identity and wire-id wrap across sessions; trace contents and time domains; Stop during continuous transmission; Stop while a worker is blocked before IPC (truthful `retiring`); unexpected native exit; native unavailable with experimental still working; faults; experimental isolation; bounded history and counters; obsolete publication rejected; Stop clears output; manual comms without a camera; API token, origin, validation and websocket policy. |
| `src/comms.test.tsx` | 7 | Key-set check of the TypeScript types against **real** backend output; native and experimental rendering and labels; no output unless running and synchronised; packet selection by (session, seq); send uses the control token; comms stream per-connection authority. |
| `e2e/comms.spec.ts` | 6 | Real backend and real native firmware: send, inspect bytes, compare, LED transpose, Stop clears output; corruption rejection; experimental receiver with continuous mode; manual state editing; session replacement shows no old data; Live workspace intact. |

## Manual demonstration (no camera)

1. Run `scripts\run_windows.ps1` and open the app.
2. Go to **Communications**.
3. Pick a pattern, or select a patch and set its state.
4. Click **Start comms**, then **Send packet**.
5. Inspect the packet: header, packed states, CRC, COBS and wire bytes, and virtual wire timing. Then compare the transmitted and received grids.
6. On the legacy profile, watch the virtual 4×4 LEDs. Patch `p` lights LED `(p mod 4, p div 4)`.
7. Click **Stop comms**, set Corrupt p to 1, click **Apply**, then **Start comms**. Sends now show rejections with *host-inferred* reasons, and the firmware's last valid state is preserved.

## Interpreting results

| Result | Meaning |
|---|---|
| `accepted` (`reason_basis: firmware_observed`) | The firmware's own depth and blink arrays equal the sent states after the run window. |
| `accepted` (`reason_basis: receiver`) | The experimental Python receiver applied the frame. |
| `rejected` (`host_inferred`) | The sketch rejected the frame silently. The reason comes from the host diagnostic decoder running the same checks. |
| `accepted_not_observed` | The host decoder accepted the frame but the firmware state does not match. This would indicate a divergence; it is not expected. |
| `incomplete` | No delimiter has been received yet (truncation, or a corrupted delimiter). |
| `dropped` / `overflow` | The UART fault or FIFO policy stopped the frame. Nothing was transmitted. |
| `native_host_failed` | The firmware subprocess died or timed out. The session is in `error`. |

A packet trace in the browser is not evidence that a physical device received the packet.

## Phase 3.1 additions

| Suite | Count | Covers |
|---|---|---|
| `test_comms_units.py` (B-01 section) | +15 | The 125 000 µs boundary at 1200 baud; ±1 µs; exact FIFO capacity and one byte beyond; partial-byte progress; 10 baud rates with back-to-back frames; nominal serialisation; `advance` delivers each byte once |
| `test_comms_phase31.py` | 28 | **B-02 (both profiles):** 1 s delay reproduction; partial delivery; firmware consumption time; delivered-but-awaiting-firmware; multiple queued; back-to-back; rejection only after delivery; Stop with bytes in the FIFO; replacement with pending packets; continuous with delay; counter consistency. **B-03:** one worker / idempotent On and Off; Off stops generation; Off→On without overlap; the blocked-IPC reproduction; worker exception cleanup; Stop and replacement; 4-thread concurrent toggling with an overlap tracker. **Also:** API `advance` and 409 `comms_busy`; TD-03. |
| `src/inspector.test.tsx` | 10 | **B-04:** 24-patch and 16-patch inspection; stop plus a requested-profile switch; replacement; stop; a held obsolete fetch; historical inspection; transmitted/received identity; pending packet. **TD-02.** |
| `e2e/comms.spec.ts` | +2 | Chromium cross-session DOM test (a MutationObserver records every DOM state); 1 s delay with "Advance 1 period" |

### Result and stage vocabulary (Phase 3.1)

| Field | Values |
|---|---|
| `stage` | `queued` → `transmitting` → `delivered` → `decoded` / `applied`; terminal `dropped`, `overflow`, `abandoned` (Stop before delivery), `failed` (native host died) |
| `result` | `null` while pending; `accepted`, `rejected`, `incomplete` (no delimiter), `accepted_not_observed`, `dropped`, `overflow`, `not_delivered`, `native_host_failed` |
| `receiver_time_basis` | `exact_delimiter_arrival` (experimental) or `firmware_consumed_by_window_end` (native) |

# Phase 3 Handoff: Binary Communication, Virtual UART and Native Firmware

**Date:** 2026-11-30.
**Base:** `304b83c` (Phase 2.5 presentation correction).
**Next:**
- independent verification of `304b83c` (PUB-01 presentation identity);
- Phase 3 review.

Phase 4 has **not** been started.

## Commits

| Commit | Content |
|---|---|
| `304b83c` | Phase 2.5 frontend presentation correction (separate workstream) |
| `d3ec912` | FW-01 native host, vendored unchanged sketch, mock HAL, production-derived V1 codec, golden fixtures, states, UART, receivers |
| `c4051cd` | Session-owned `CommsEngine`, `/api/comms/*`, `/ws/comms` |
| `823f44d` | Communications workspace, comms stream, Vitest and Playwright tests |
| `bbe44a8` | Extra browser tests; native build added to setup |
| docs commit | This handoff and the documentation updates |

Nothing has been pushed (`origin/main` = `282b133`).

## Architecture (as built)

```
StateSource ──StateCommand──▶ CommsEngine._tick (one per send period, virtual time += period)
  manual / patterns            │ v1.raw_frame + cobs_frame (production-derived bytes)
                               ▼
                         VirtualUart.enqueue ── faults, FIFO, per-byte virtual times
                               ▼
         ┌─────────────────────┴─────────────────────┐
 legacy16: NativeLegacyReceiver              experimental24: Experimental24Receiver
   RX/RUN IPC ▶ medt_fw_host.exe               (Python, labelled experimental)
   (unchanged sketch + mock HAL)
   host diagnostic decoder (host_inferred)
               ▼
 PacketTrace record (bounded deque) ─▶ guarded publish ─▶ /ws/comms ─▶ CommsWorkspace
```

- **Independent of the vision engine.** `CommsEngine` is separate from `Engine`; no camera is involved.
- **One session at a time.** Each session owns its source, UART, receiver and subprocess.
- **Lifecycle** mirrors ADR-0011: a lifecycle lock, bounded joins, a truthful `retiring` state, and generation-guarded publication.
- **Ticks** are serialised by `op_lock`. Single sends and the continuous worker never interleave.

## Decisions and deviations

- **Virtual time is the authority.**
  - It advances exactly one send period per tick, whatever the host timing, so results are deterministic.
  - Continuous mode only paces ticks against host time. Measured rate: 20.02 Hz over 5 s at 20 Hz.
- **Accepted means observed.** Native `accepted` means the firmware's own arrays match after the run window (`reason_basis: firmware_observed`). Native rejections are `host_inferred`, because the sketch exposes no reasons.
- **No superseded commands.** Ticks are synchronous, so the only losses are `dropped` and `overflow`, and both are counted.
- **Trace timestamps.**
  - `vt_rx_complete_us` is the delivery/decode-available time. The firmware processes the bytes on its next `loop()` (≤ 4 ms virtual later).
  - `output_vt_us` is the end of the run window, not the exact instant the output was applied.
- **Comms snapshot types.** Only `CommsConfig` is a generated Pydantic → TS contract. The snapshot and packet shapes are hand-written TS, guarded by a key-set test against fixtures captured from the real backend. Promoting them to Pydantic models is a small follow-up.
- **Wire timing is fixed per session.** UART settings and the profile can only change while stopped (409 otherwise). The pattern, states and send rate apply between ticks.
- **Placement.** Production-derived codec functions live in `backend/medt_sim/comms/v1.py`, with an SPDX header and provenance, not under `vision/reference/`. The vendored sketch lives under `comms/native/vendored/` with `PROVENANCE.json`. Both are listed in `PROVENANCE.md`.

## Measurements (host-measured, this machine)

| Measure | legacy16 (native) | experimental24 |
|---|---|---|
| Max single-send rate (500 sends) | 4794/s (0.209 ms mean tick) | 29581/s (0.034 ms) |
| Native IPC per request | p50 0.084 ms, p95 0.254 ms | — |
| Continuous at 20 Hz for 5 s | 20.019 Hz; 100/100 accepted | 20.054 Hz; 100/100 accepted |
| Modelled wire time (115200 8N1) | 1302.08 µs (15 B) | 1649.31 µs (19 B) |

These are simulator figures. They say nothing about ESP32-S3 or CM4 timing.

## Test results

| Suite | Result |
|---|---|
| Backend (both reference roots set) | **261 passed, 2 skipped** (symlink permission; webcam opt-in) |
| Backend comms only | 100 (50 units + 32 FW-01 + 18 runtime/API) |
| Vitest | 46/46 |
| Playwright | 22/22, two consecutive runs (6 comms, 16 existing) |
| Typecheck / build | clean |

## Setup

See `docs/setup.md` and `docs/native-firmware-host.md`. In short: `python scripts/build_native.py`, which `setup_windows.ps1` runs automatically when a compiler is present.

## Limitations

See `docs/simulation-limitations.md` §7. Key points:

- I²C time is not modelled.
- The fault models are drop, single-bit corrupt, truncate and overflow only.
- No vision-to-state path exists (Phase 4).
- The 24-patch receiver is not firmware.
- No physical validation has been done.

## Open questions

- **Q-03 (unchanged).** Is a 24-channel V1 board intended? Until it is confirmed, 24 patches remain experimental-only.
- **Public repository.** Vendoring the public Apache-2.0 sketch follows the existing provenance rules. Distribution authorisation for the public repository is still an open item in `PROVENANCE.md`.

## Recommended Phase 4 scope

1. A configurable classifier (edge density / DIS → state) as a `StateSource` with `source_frame` identity, with presets that are not yet approved mappings.
2. A 6×4 → 4×4 routing policy that never truncates.
3. An ERM response model driven by `led_on`/PWM, labelled "model".
4. Promote the comms snapshot types to Pydantic contracts.
5. Optional I²C timing in the mock HAL.

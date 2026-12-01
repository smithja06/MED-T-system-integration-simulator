# Phase 3.1 Handoff: Communications Integrity and Runtime Remediation

**Date:** 2026-11-30.
**Base:** `15f4bfc`. The Codex Phase 3 review found Gate A (frontend presentation, `304b83c`) PASS and Gate B (communications) FAIL, with P1 findings B-01 to B-04.
**Next:** independent Codex re-review of Gate B.

Phase 4 has **not** been started.

## Commits

| Commit | Finding |
|---|---|
| `e650ce4` | B-01: exact integer UART arithmetic, plus `advance()` delivery |
| `25a4f72` | B-02 + B-03: delivery/application event model and per-worker continuous ownership. Grouped because both are in `runtime.py`. |
| `10b4eaf` | B-04: session- and packet-scoped inspector, plus TD-02 and TD-03 |
| docs commit | This handoff, the debt register, documentation updates and `scripts/repro_phase31.py` |

The frontend presentation correction (`304b83c`) was not modified.

## Root causes and corrections

| Finding | Root cause | Correction |
|---|---|---|
| **B-01** | Byte progress was computed as `int((now - start) / byte_us)` with a float `byte_us` (8333.33… µs at 1200 baud). At 125 000 µs this gave 14.999… → 14 bytes sent, so 5 bytes were counted as remaining instead of 4, and a 19-byte packet that fits exactly was rejected. | Wire times are integers in quanta of 1/baud µs, and one byte is exactly `bits_per_byte × 10⁶` quanta. Progress is `(now·baud − start_q) // byte_q`, with no float and no epsilon. Float µs values are derived for display only. |
| **B-02** | `_tick` passed the whole frame to the receiver right after `enqueue`. Native received it with future arrival times but was then run to `max(horizon, end)`; the experimental receiver applied it immediately. A 1 s delayed packet was "accepted" after the first 50 ms tick. | `enqueue` only schedules. `advance(horizon)` returns only bytes whose exact arrival time ≤ horizon, and the runtime feeds receivers byte by byte. Each verdict is attached to the packet that owns the delimiter byte. The experimental receiver decodes and applies at the exact delimiter arrival. Native packets are decoded only once the firmware has consumed the delimiter (`fed − rx_pending`) and are "applied" only when the firmware's own arrays match. Stages: `queued → transmitting → delivered → decoded/applied`, plus terminal `dropped`, `overflow`, `abandoned` and `failed`. |
| **B-03** | One session-wide `continuous` flag and a single `worker` reference. Off cleared the flag and joined with a timeout; On created a new thread and overwrote the reference. When released, the old worker saw `continuous=True` again and kept running. | `TxWorker` has its own id, cancellation token and state. The token is checked under the tick lock before generation. Off cancels and waits outside the lifecycle lock; if the worker is still alive it stays owned as `retiring` and `CommsStopTimeout` names it. On is idempotent and is refused with `CommsBusy` (409) while any previous worker is alive. Send and advance are refused while any worker exists. Stop cancels and joins every worker. |
| **B-04** | The inspector used the *requested* profile for grid dimensions. The selection was not tied to the listed session. The previous `detail` stayed rendered until the next fetch resolved, so an old session's record could appear under a new session. | A selection is valid only for the session whose packets are listed. A record renders only if `(session_id, packet_seq)` equals the target. Dimensions come from the packet (`receiver_profile`, `patch_count`). Packets not from the current running, synchronised session are labelled historical. Current output is shown separately. |

## Reproduction evidence

`scripts/repro_phase31.py` uses only APIs that exist before and after the change.

**Before** (`15f4bfc`):

```
FAIL  B-01 exact UART boundary: occupancy at 125000 us = 5 (expected 4); second 19 B packet overflow = True (expected False)
FAIL  B-02 delayed delivery (experimental24): result after first 50 ms tick = 'accepted'; receiver applied = True
FAIL  B-02 delayed delivery (legacy16 native): result after first 50 ms tick = 'accepted'; receiver applied = True
FAIL  B-03 continuous Off/On overlap: off=returned, re-on=returned; continuous workers alive after release = 2
```

**After:**

```
PASS  B-01 exact UART boundary: occupancy at 125000 us = 4 (expected 4); second 19 B packet overflow = False
PASS  B-02 delayed delivery (experimental24): result after first 50 ms tick = None; receiver applied = False
PASS  B-02 delayed delivery (legacy16 native): result after first 50 ms tick = None; receiver applied = False
PASS  B-03 continuous Off/On overlap: off=CommsStopTimeout, re-on=CommsBusy; continuous workers alive after release = 0
```

**Regression tests run against the old code:**
- **B-01:** `test_b01_exact_boundary_reproduction_1200_baud` and `test_b01_one_microsecond_before_and_after_boundary` fail on the reviewed `uart.py` (`assert 5 == 4`).
- **B-04:** the 10 inspector Vitest cases all fail on the reviewed component. The behavioural failures are `expected 16 to have a length of 24` (profile switch) and `NaN` (TD-02). The other cases also depend on the new identity attributes, so they fail for that reason too.

## Delivery semantics and one modelling note

- **Experimental times are exact.** The experimental receiver's decode and application time is the exact arrival of the delimiter byte (`receiver_time_basis: exact_delimiter_arrival`).
- **Native times are the firmware's own clock.** The firmware's clock can run past the tick horizon, because `RUN` finishes the `loop()` in progress (for example, horizon 50 000 µs, firmware 52 000 µs). The sketch reads Serial at the start of `loop()` *and* inside its row multiplex loop (line 179), so it reads bytes during that overshoot, never before their arrival (the mock Serial gates by arrival time). Native decode and application times are therefore recorded as the firmware clock at the end of the window (`firmware_consumed_by_window_end`), not as the horizon.
- **Limitation:** bytes arriving in (horizon, firmware clock] are handed to the firmware on the next tick. The firmware may therefore see them up to one `loop()` (about 4 ms virtual) later than a continuously clocked model would.

## Test results (this machine)

| Suite | Result |
|---|---|
| Backend, full, both reference roots | **306 passed, 2 skipped** (symlink permission; webcam opt-in) |
| Comms backend | `test_comms_units` 65 (+1 skipped without a reference root), `test_native_firmware` 32, `test_comms_runtime` 18, `test_comms_phase31` 28 |
| Vitest | 56/56 (10 new inspector cases) |
| Playwright Chromium | **24/24 on two consecutive runs** (8 comms, including the B-04 cross-session DOM test and the B-02 1 s delay test; all Phase 2.x/2.5 presentation tests) |
| Typecheck / production build | clean |
| V1 golden fixtures | byte-identical to `15f4bfc`; `generate_v1_fixtures.py <checkout> --check` passes |
| Vendored sketch | unchanged (blob `dcaea93`); host rebuilt with g++ 6.3.0 and executed |

## Technical debt

See `docs/technical-debt.md`:
- **Resolved:** TD-01, TD-02, TD-03.
- **Open:** TD-04 (FW-01 test hardening; doc buffer size fixed), TD-05 (line-ending-independent provenance hash; invocation fixed).

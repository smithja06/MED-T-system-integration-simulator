# Phase 3.4 Handoff: Transactional Startup and Unified Resource Ownership

**Date:** 2026-12-01.
**Base:** `0ae401e`. Codex verified Gate A, B-01, B-02, all four B-03 findings, and B-04. The remaining integration blocker was native startup rollback ownership.
**Next:** a targeted independent Codex review.

Phase 3 is **not** declared approved until Codex verifies this. Phase 4 components are not integrated into the comms runtime.

## Root cause

`CommsEngine.start()` built the provisional session as a **local variable** and only published it (`self._session = s`) after a successful start.

On any failure it called `host.close()` and **dropped the session without checking `host.released`**. So whatever `close()` could not release had no owner left:
- **Scenario A:** stdin could not be closed.
- **Scenario B:** the child could not be terminated, so the child and all its streams stayed live.

The next Stop found no session, and a replacement Start launched a second child.

There were also two weaker issues:
- `host.start()` closed itself internally on failure.
- A malformed handshake (bad JSON) escaped as a non-`NativeHostError` exception.

The normal Stop path already honoured `released`; startup rollback did not.

## Approach

**Two-stage native startup** (`native_host.py`):
- `launch()` acquires the child, then starts the host-side IPC readers. `self.proc` is assigned the moment `Popen` returns, so a later failure (for example, the reader threads failing to start) still leaves the child reachable on the host object.
- `handshake()` is bounded by `timeout_s`. It turns an invalid reply, malformed JSON, a timeout or child exit (EOF) into `NativeHostError`.
- **Neither stage cleans up.** Rollback belongs to the owner.
- `start()` (launch + handshake + close on failure) remains only for the standalone FW-01 tests.

**Provisional session ownership** (`runtime.py`):
- `CommsEngine.start()` makes the new session the engine's current session in state `starting` **before any resource is acquired**.
- On success the state becomes `running`.
- On failure, `_rollback_start` applies the **same** Phase 3.3 contract as Stop: `host.close()` (never raises, can be retried), then a decision based on `host.released`.

| Rollback outcome | Engine state | Start | Stop |
|---|---|---|---|
| Everything released | Session cleared; original exception re-raised; `error = "comms start failed: …"`; `start_permitted: true` | Allowed | No-op |
| Anything unreleased | Session stays current as `start_failed`; `CommsStartRollbackIncomplete` (API **500 `start_rollback_incomplete`**) reports the original cause **and** the outstanding resources; snapshot exposes `startup_error`, `outstanding`, `start_permitted: false` | Refused (`stop_timeout`) without launching anything | Retries only what is outstanding (`_end`); stays `start_failed` until released; then `stopped` |

**Application shutdown** (`CommsEngine.shutdown`) runs the same Stop. It returns `{released, error, outstanding}` and logs an incomplete cleanup; it never claims release while the session still owns a resource, and the session stays reachable for a retry.

## Unified ownership invariant

From acquisition until confirmed release, every resource is reachable from `CommsEngine._session`, the single owner:
- native process, stdin, stdout and stderr (via `session.host`);
- continuous workers (via `session.workers`);
- pending packets.

A resource is released only by the evidence `Popen.poll()`, the real `stream.closed` and `Thread.is_alive()`. `_session` is cleared only when `host.released` holds (process exited and all three streams closed) and no owned worker thread is alive. That is the same rule on every path: start success, start rollback, Stop, Stop retry and shutdown. Start is refused whenever `_session` is set.

## Lifecycle-path ownership matrix (updated in Phase 3.5)

**Resources** are the process, stdin/stdout/stderr, the **stdout and stderr reader threads** and the continuous workers.

**`released`** (Phase 3.5) = the process has exited, all three streams are closed, and **every started reader thread has terminated** (`Thread.is_alive()`). It is the only completion predicate, and every path below uses it.

**Readers** are registered in `host.readers` *before* `Thread.start()`; a reader is marked `started` only after `start()` returns.

| # | Path | Ownership established | Resources that can exist | Reader threads | Cleanup invoked | Completion decided by | Incomplete cleanup keeps an owner? | Next Start |
|---|---|---|---|---|---|---|---|---|
| 1 | Normal Start | `_session = s` before launch | process, 3 pipes, 2 readers | registered then started in `launch()` | n/a | handshake ok → `running` | n/a | refused (running) |
| 2 | Process-launch failure | `_session` (provisional) | none (`proc` is None) | none created | `_rollback_start` | `released` (True: nothing acquired) | n/a | allowed |
| 3 | Partial host init (a reader's `start()` fails) | `host.proc` at Popen return; each reader in `host.readers` before its `start()` | process, 3 pipes, the stdout reader if stderr failed | failed reader → `start_failed`, never joined; started reader stays owned | `_rollback_start` → `close()` | `released` (includes the started reader) | yes: `start_failed` | allowed if released, else refused |
| 4 | Invalid handshake | `_session` + `host.proc` + `host.readers` | process, pipes, 2 readers | owned until terminated | `_rollback_start` → `close()` | `released` | yes: `start_failed` | as above |
| 5 | Handshake timeout (bounded `timeout_s`) | same | same | same | same | `released` | yes | as above |
| 6 | Child exit during startup (EOF) | same | exited process, pipes, readers | readers end at EOF; join confirms | same | `released` | yes | as above |
| 7 | Startup cancellation | not supported: start is synchronous under the lifecycle lock and bounded by the handshake timeout | | | | | | |
| 8 | Startup rollback retry | `_session` in `start_failed` | whatever is outstanding | live readers re-joined (bounded) | Stop → `_end` → `close()` (outstanding only) | `released` + no live worker | yes: stays `start_failed` | refused until released |
| 9 | Normal Stop | `_session` | process, pipes, readers, workers, ticks | bounded join after the process exits; a live reader stays owned (`retiring`) | `_end` (staged, Phase 3.2/3.3) | worker liveness + tick lock + `released` | yes: `retiring`, reader names in the message | refused until released |
| 10 | Stop after partial cleanup | `_session` (`retiring`) | outstanding only | re-joined | `_end` retry | same | yes | refused until released |
| 11 | Receiver / native IPC failure (including a malformed reply) | `_session` (`error`) | process, pipes, readers | as Stop | Stop → `_end` | same | yes | refused until Stop succeeds |
| 12 | Unexpected child exit | `_session` (`error` on next IPC) | exited process, pipes, readers | readers end at EOF | Stop → `_end` | same | yes | refused until Stop succeeds |
| 13 | Session replacement | old `_session` must be cleared first | | | | | | refused while the old session owns anything |
| 14 | Application shutdown | `_session` | any | as Stop | `shutdown` → `stop` → `_end` | same | yes: `released: false` with the reader names in `outstanding`; session kept | n/a |

## Evidence

`scripts/repro_phase34.py`: real child; faults wrap the real Popen and pipes.

**Before** (`0ae401e`):
```
FAIL  Scenario A invalid handshake + stdin close failure: start=NativeHostError; failed child still owned by engine=False; stop=returned;
      replacement start=ADMITTED a second child (which then failed: NativeHostError); child alive=False; stdin open=True; leaked/unowned=True
FAIL  Scenario B invalid handshake + termination failure: start=NativeHostError; failed child still owned by engine=False; stop=returned;
      replacement start=ADMITTED a second child (which then failed: NativeHostError); child alive=True; stdin open=True; leaked/unowned=True
```
**After:**
```
PASS  Scenario A: start=CommsStartRollbackIncomplete; failed child still owned by engine=True; stop=CommsStopTimeout; replacement start=refused; leaked/unowned=False
PASS  Scenario B: start=CommsStartRollbackIncomplete; failed child still owned by engine=True; stop=CommsStopTimeout; replacement start=refused; leaked/unowned=False
```

**Tests** (`backend/tests/test_comms_phase34.py`, 16 tests). All use real children; the real handshake, timeout and EOF paths run.

| Test | What it checks | Result |
|---|---|---|
| **A** | Invalid handshake, clean rollback: child exited, 3 real pipes closed, no owner left, Start allowed again | pass |
| **B** (stdin, stdout, stderr) | Persistent close failure: other pipes closed, failed pipe owned, `start_failed`, `start_permitted:false`, replacement refused **with no second child launched**, Stop retries; after the fault is removed, released (close attempts 3 / 1 / 1) | pass |
| **C** | Invalid handshake + failed termination: child **alive** and all streams owned; both failures reported; Stop can't claim cleanup; no second child; fault removed → released | pass |
| **D** | Handshake timeout bounded (< 5 s with `ipc_timeout_s` 0.5) and cleaned; with an unreleased stream it stays owned and a retry releases it | pass |
| **E** | Launch failure (`OSError` from Popen): no phantom ownership, later Start succeeds. Reader-thread start failure after Popen: the acquired child is still released | pass |
| **F** | Child exits during startup (EOF detected): cleaned; with an unreleased stream it is retryable. Malformed JSON handshake → `NativeHostError` | pass |
| **G** | Multiple failures (stdin ×2, stdout ×1): independent attempts; Stop retries release progressively (`{F,F,T}` → `{F,T,T}` → all closed) | pass |
| **H** | Existing lifecycle: Start, On, Off, failed worker start, On, Stop with an active worker, replacement | pass |
| **I** | Shutdown uses the same contract: `released:false` with `outstanding` while a pipe can't close, session still reachable; after the fault, `released:true`. API: 403 without token; 500 `start_rollback_incomplete`; status `start_failed`; replacement 500 `stop_timeout` with no new child; Stop recovers | pass |

## Validation

- **Repeated runs:** the ownership- and concurrency-sensitive suites (Phase 3.4 + 3.3 + 3.2 + 3.1 + runtime + FW-01 native + units + API: 215 passed, 2 skipped) passed **5/5 consecutive runs**. `tasklist` shows **0** `medt_fw_host` processes afterwards.
- **Full backend** with both reference roots: 341 passed, 2 skipped, in 2 of 2 runs. TD-06 did not appear in these runs.
- **Reproduction scripts:** all ten pass (Phases 3.1–3.4).
- **Unchanged since `0ae401e`:** V1 codec, golden fixtures, sketch, UART, receivers, vision and frontend.

## Limitations

- **No cancel during startup.** Startup is not cancellable mid-handshake. It is bounded by `ipc_timeout_s` (2 s by default) and runs under the lifecycle lock.
- **Frontend types.** The frontend TypeScript union does not list the new `start_failed` state. The UI shows the state verbatim and offers Stop (its existing behaviour for non-idle states), so the UI can retry cleanup, but no dedicated failed-startup view was added (frontend out of scope).
- **Truthful, not forced.** A resource that never releases (for example a child that survives kill) keeps the subsystem in `start_failed`/`retiring` indefinitely. This is intended.

## Phase 3.11 closure: focused operational closure (2026-12-04)

Codex's review of `7a8a710` raised two operational P1 blockers. Both are fixed without any further architectural change (`native-firmware-host.md` §13).

| | Root cause | Correction |
|---|---|---|
| **1. Stop vs ledger-confirmed deliveries** | `_abandon_pending` (and the accounting-failure path) inferred delivery from the packet record and the uncommitted journal only. A delivery the ledger had committed but not yet projected was therefore called `not_delivered`/`abandoned`. A retried Stop restored the timestamp, but the wrong terminal outcome stayed | Both classifiers consult the ledger's unprojected deliveries first: `incomplete` if the frame lacked its delimiter, otherwise `receiver_unresolved`. `unreconciled` ownership is unchanged |
| **2. Native failure vs promotion** | The reader wrote `host.failed` with no lock shared with Start. Start checked liveness, the child then exited, the reader recorded EOF and blocked in its callback (still alive), and Start promoted a session with a known failed host | `health_lock`: every failure write and the promotion decision take it (`session.lock` → `health_lock`); the EOF callback runs with no host lock held |

**Restored assertions.** `test_comms_phase34.py::test_i_application_shutdown_uses_ownership_aware_cleanup` (`released_everything(h)`) and `test_comms_phase35.py::test_c_d_shutdown_with_live_reader` (`fully_released(h)`) had their direct physical-release checks folded into comments in Phase 3.10. They are real assertions again, next to the new shutdown fields.

**Evidence:**
- **Reproductions.** `scripts/repro_phase311.py`: 5 of 5 fail at `7a8a710` (four packets `not_delivered`/`abandoned` after the retry, or 2 of 4 in the partial variant; Start returned a session promoted to `running` with `host.failed` set). All 5 pass now.
- **Tests.** `test_comms_phase311.py`: 22 tests, 18 of which fail at `7a8a710`. They cover:
  - both profiles × projection failing before the first record or after two;
  - Stop twice while the fault persists, then retried Stop, with replacement Start before and after reconciliation;
  - the complete history checked, with an earlier genuine outcome preserved;
  - ledger-confirmed incomplete frames, and undelivered packets still abandoned;
  - Codex's startup timing with the real process ×10;
  - a pre-recorded failure, a genuinely later failure (running → error, no deadlock), no host lock held in the callback, and setter/decision serialization.
- **Runs.** Comms, native and API suites: 631 passed / 2 skipped on 5 of 5 runs. Race and lifecycle subset: 32 passed on 5 of 5. Reproductions 3.1 to 3.11 all pass. Full backend: 1425 passed / 2 skipped. Chromium comms: 8 passed. No native process, open pipe or reader/worker thread remains (fixture and `released(h)` checks).
- **Unchanged.** V1, UART timing, the pinned sketch, vision, tactile (Phase 4A.6 `176df39`), API and frontend.

**Deferred** (recorded in `technical-debt.md`, not expanded here): TD-12 (oversize diagnostic at exactly 16,385 non-CR characters), TD-13 (unbounded open-frame source provenance during sustained truncation; **must be revisited before unrestricted endurance or resource-constrained testing**), TD-14 (simulated allocation failure inside the final enqueue assignment block). TD-04 to TD-08, TD-10 and TD-11 are unchanged. TD-09 is closed.

**Phase 3 is not declared accepted until Codex verifies this checkpoint.** Phase 4B is not started.

## Phase 3.10 closure: communications transaction integrity and lifecycle consistency (2026-12-04)

Codex's review of `19924cf` confirmed the Phase 3.9 guarantees and raised five P1 blockers plus two P2 findings. Phase 3.10 resolves them with one transaction model (`native-firmware-host.md` §12, including the transaction-boundary inventory).

| Finding | Root cause | Correction |
|---|---|---|
| **A**: CR + EOF committed a RUN at 52000 µs | Universal-newline translation turned a lone CR into a line end | stdout is reconfigured with `newline="\n"`: a frame ends only at LF or a complete CRLF; a lone CR is TRUNCATED at EOF and BARE_CR otherwise |
| **B**: EOF after READY, before promotion, gave a `running` session with a dead host | The EOF callback ignored non-running states, and promotion did not re-check health | The callback records `host_failure` in any state; promotion re-checks every condition in one session-lock section; failures before promotion roll back |
| **C**: a failure after an event was recorded but before the cursor advanced replayed it (61/5 and 77/5 instead of 60/4 and 76/4) | Counters and cursor were separate assignments | One immutable `TransportLedger`, committed by a single assignment; idempotent projection; acknowledgement only after the commit |
| **D**: obligations were lost through Stop, Shutdown and replacement Start (TD-09) | Physical release retired the session | The session stays current in `unreconciled` until reconciled. Start is refused (`accounting_outstanding`); every Stop retries; Shutdown reports `released`, `retired` and `accounting_outstanding` separately |
| **E**: a snapshot showed FIFO 15 B with 0 generated packets | Enqueue, sequence allocation and record insertion were separate lock sections | One enqueue transaction; UART and source rollback on failure |
| P2: the stage regressed from decoded to delivered | Transport set the stage unconditionally | The stage only moves forward; transport and receiver evidence kept separately |
| P2: a mixed-frame verdict was attributed to a clean packet as if independent | No frame provenance | Decoder events record `sources`/`mixed`; packet outcomes record `frame_provenance`/`frame_sources` |

**Evidence:**
- **Reproductions.** `scripts/repro_phase310.py` has 9 cases: A through the physical-pipe proxy; B; C and D for both profiles; E; and the two P2 findings. All 9 FAIL at `19924cf` with Codex's figures and PASS now. The 3.1–3.9 and 4A.1–4A.5 reproductions all pass.
- **New tests.** `test_comms_phase310.py` has 97 tests:
  - a 14-case framing matrix over real OS pipes, the delayed-LF and open-oversize pipe cases, and RUN and READY framing through the proxy (6 + 2 modes);
  - startup barriers 1–7;
  - the 13-point accounting fault matrix for both profiles against an untouched control, the four-packet reproduction, continuous-mode faults and ledger purity;
  - the lifecycle sequences 1–12 for both profiles;
  - enqueue barriers inside and outside the transaction, and enqueue failures at 6 points against a control;
  - the P2 stage and mixed-frame cases for both profiles;
  - seeded invariant sequences with wire-id wraparound.

  The shared `invariants()` covers event conservation, ledger = counters, unique outcomes, forward-only stage and frame provenance.
- **Repeated runs.** Targeted suite (comms, native, API): 609 passed, 2 skipped on each of 5 runs.
- **Full backend:** 1252 passed, 2 skipped.
- **Chromium comms end-to-end:** 8 passed.
- **Cleanup.** No `medt_fw_host` processes and no `fw-*` or `comms-tx-*` threads remain.

**Intentional test changes:**
- The three shutdown-dict assertions (phase 3.4 and 3.5) now include `retired` and `accounting_outstanding`.
- `test_comms_phase35::test_g_reader_exception…`: a reader that dies right after READY now refuses Start. A hook makes this deterministic.
- `test_comms_phase38`: the oversize read bound is now `MAX_REPLY_CHARS + 2`.
- `test_comms_phase39`:
  - the reader framing helper uses the `newline="\n"` stream, and published frames exclude the terminator;
  - the open-oversize stub uses the new bound;
  - the permanent-failure test asserts the new `unreconciled` policy (TD-09 resolved);
  - the partial-failure test injects at the new preparation boundary.

## Phase 3.9 closure: complete IPC framing and recoverable packet accounting (2026-12-03)

Codex's review of `715f58d` confirmed the Phase 3.8 fixes and raised three P1 blockers, plus three related findings:

| Finding | Root cause | Correction (`native-firmware-host.md` §11) |
|---|---|---|
| **B-03G.7**: an unterminated RUN reply, followed by EOF through a physical pipe, was applied at 52000 µs and the session stayed running | The reader published any line no longer than the bound, terminated or not, so EOF completed a frame | Only terminated lines are frames. An EOF tail is TRUNCATED and fails the host closed. An unexpected EOF fails the host and halts the session at once |
| **B-03G.8**: one exception on entry to `_on_arrivals` lost a genuine delivery (UART 1, runtime 0), the session stayed healthy, and Stop called the packet `not_delivered` | The UART handed its events over once, with no retention, so the failure handler had nothing to reconcile | The UART journal plus a runtime cursor: per-event commit and acknowledgement, reconciliation exactly once, then the session errors. Stop reconciles before classifying. A known delivery is never `not_delivered` |
| **B-03G.9**: seed 23 on experimental24 counted 2 rejections for 1 packet, and `version` overwrote `length` | Each decoder verdict was committed as a packet outcome | Outcomes are planned per packet, with the first outcome terminal. Decoder events are retained per packet |
| Legacy analogue: seed 94 also counted 2 rejections for 1 packet | Same, in `_resolve_native` | The same planner; host-inferred events are labelled |
| Caller mutation of `send_once`/`packet`/`snapshot` data changed stored history and output | Shallow copies and direct references | Deep copies; the output is an owned copy |
| A Snapshot during an Advance showed a delivery at 1303 µs with `vt_us` still 0 | The UART was mutated outside the session lock, and `vt_us` was updated only at the end of the tick | UART enqueue and the transport transaction now run under the session lock, and `vt_us` advances with transport |

**Evidence:**
- **Reproductions.** `scripts/repro_phase39.py` (9 cases, using the physical-pipe proxy `scripts/fw_ipc_proxy.py`): all FAIL at `715f58d`, checked in a detached worktree, and all PASS now. The 3.1–3.8 and 4A.1–4A.4 reproductions all pass.
- **Tests.** `test_comms_phase39.py` has 44 tests:
  - physical-pipe truncation, complete-then-exit and CRLF;
  - a reader framing matrix over the real reader, including the exact bound, one over, unterminated input, empty EOF, cleanup EOF, an immediate oversized open line, and startup markers;
  - accounting-handoff failure in 4 modes;
  - retained obligations reconciled by Stop, and permanently failing accounting;
  - partial accounting failure at 3 points, compared with a control;
  - seed-23 and seed-94 uniqueness, cross-tick decoder events and the acceptance-supersedes rule;
  - a seeded event-identity property with wraparound and repeated frame ids;
  - aliasing;
  - mid-tick snapshot coherence and snapshot-during-IPC under concurrency.
- **Repeated runs.** IPC and accounting suites: 510 passed, 2 skipped, 5/5 runs.
- **Full backend.** 1066 passed, 2 skipped. Tactile: 430 passed.
- **Cleanup.** No `medt_fw_host` processes and no `fw-*` or `comms-tx-*` threads remain.

**Intentional test changes.** An unexpected EOF now halts the session immediately, where before it waited for the next request. Two tests (`test_comms_runtime::test_unexpected_native_exit_is_reported_not_hidden` and `test_comms_phase35::test_g_child_exit_eof_path`) now join the reader and assert the immediate halt; the earlier packet stays `accepted`. In `test_comms_phase38::test_reader_decoding_faults_fail_closed`, the reader now fails the host itself with the specific reason. The next request is therefore refused with `NativeHostError` and that reason, rather than reading the marker.

**New outcome and counter.** `receiver_unresolved` (counted in `unresolved`) marks a delivered packet that never got a receiver outcome. New per-packet fields: `receiver_events`, `receiver_events_dropped` and `frame_incomplete`. New snapshot fields: `transport_events_accounted` and `transport_events_outstanding`. The frontend treats results as strings and counts as a record, so it needs no change.

## Phase 3.8 closure: exact native execution invariants and transactional transport accounting (2026-12-03)

Codex's review of `dd4e90d` found three problems:
- **(A)** the RUN clock was checked against a one-loop range, not exactly (52001 was accepted), and decoded state could change with no consumed delimiter, because the queue tracked arrival times but not byte values;
- **(B)** `_tick` accounted UART deliveries in the success path **and** again in its failure handler, so one 15-byte delivery counted twice;
- **(C)** `_wait_reply` caught only `ValueError`, so a deeply nested reply raised a raw `RecursionError`, and the reader accumulated unbounded lines.

**Correction** (`native-firmware-host.md` §10):
- the exact integer clock, with exact loop and event counts and a deterministic setup baseline;
- a FIFO of byte values with the sketch's parser bookkeeping replayed;
- a single transport commit with planned receiver outcomes for both profiles;
- a bounded strict-UTF-8 reader and a catch-all decoding boundary;
- immutable confirmed state.

No change to the C++ host or the sketch was needed.

**Evidence:**
- `scripts/repro_phase38.py`: all 6 cases (A1, A2, B ×3, C) FAIL on `dd4e90d` and PASS after. The authentic partial-frame case stays accepted (pending 1, input_index 14, depth 0).
- `test_comms_phase38.py`: 58 tests.
- IPC and ownership suites: 466 passed, 2 skipped, 5/5 runs.
- Full backend: 761 passed, 2 skipped.
- **Leftovers:** no `medt_fw_host` processes, `fw-*` reader threads or `comms-tx-*` worker threads remain after shutdown.
- **One Phase 3.5 test changed.** Its reader-fault injection moved from `__iter__` to the bounded `readline` the reader now uses; its assertions are unchanged.

## Phase 3.7 closure: native IPC semantic integrity and atomic application accounting (2026-12-03)

Codex's review of `399a457` found two problems:
- **Impossible but well-formed reply:** a correctly correlated, well-formed RUN reply with an impossible timeline (`now_us` 0 and `rx_pending` 0 for `RUN 50000`, before the bytes had even arrived) was counted as a firmware application at 0 µs.
- **Huge integer:** a JSON integer `10**400` in `led_on` raised a raw `OverflowError` (HTTP 500, packet unresolved, host healthy).

**Correction:**
- total numeric validators;
- a firmware model used for per-operation semantic checks (`native-firmware-host.md` §9);
- a fail-closed catch-all for validator exceptions;
- an atomic `RX` in the internal C++ host;
- runtime accounting that keeps genuine transport events and marks receiver outcomes failed;
- output published only while running.

**Evidence:**
- `scripts/repro_phase37.py`: both cases FAIL on `399a457` and fail closed after. For A, the child's true state is read independently: `now_us` 0, 15 bytes pending, depth 0.
- `backend/tests/test_comms_phase37.py`: 147 tests on real children, including a 121-case numeric matrix and 12 time/output consistency cases.
- IPC and ownership suites: 408 passed, 2 skipped, 5/5 runs, with 0 `medt_fw_host` processes left.
- **One Phase 3.6 test changed.** `test_d_repeated_same_operation_reply_…` now duplicates a *genuine* RUN reply to keep its purpose. Its old STATE-derived injection is rejected immediately on semantics and has its own new test.

## Phase 3.6 closure: native IPC reply validation and request correlation (2026-12-03)

Codex's review of `1aac2ca` found two problems:
- **Shape:** valid JSON of the wrong shape (`[]`, or an object without the expected fields) escaped as `AttributeError`/`KeyError`, leaving the host healthy and the session `running`, and the orphaned reply was then consumed by the next request.
- **Correlation:** a well-formed reply to a different command satisfied the pending request, because replies were matched purely by FIFO position.

**Correction:**
- request ids `@<id>` echoed by the internal C++ host;
- a strict per-operation reply contract;
- any violation raises `NativeProtocolError` and fails the host closed;
- the reader-registry snapshot is now lock-protected.

The details are in `native-firmware-host.md` §8. Matrix rows 11 and 12 are unchanged: a protocol violation is one more "native IPC failure" handled by Stop → `_end` with the same `released` predicate.

**Evidence:**
- `scripts/repro_phase36.py`: A ([]), B (wrong-command reply) and C (manual Send) all FAIL on `1aac2ca` and fail closed after the fix.
- `backend/tests/test_comms_phase36.py`: 32 tests on real children, covering non-object JSON ×7, invalid objects ×13, wrong operation, wrong/stale/duplicate/missing ids, a delayed reply after timeout, manual Send and API, continuous transmission, all valid operations, and the snapshot race.
- IPC and ownership suites: 260 passed, 2 skipped, 5/5 runs, with 0 `medt_fw_host` processes left.

## Phase 3.5 closure: native IPC reader-thread ownership (2026-12-01)

Codex's review of `de8818a` found that the two host-side reader threads were started anonymously and never owned. A reader still alive after the child exited and all three streams closed was therefore invisible to `released`, and startup rollback, Stop and shutdown all reported complete cleanup.

**Correction** (in `native_host.py`, plus diagnostics in `runtime.py`):
- **Ownership:** `host.readers` holds each reader from before `start()` until `is_alive()` is False. States: registered, start_failed, running, retiring (body done, thread alive), terminated.
- **`released`:** now also requires every started reader to have terminated.
- **`close()`:** after the process exits, joins started readers (bounded by `close_grace_s`; never an unstarted thread or the calling thread). A live reader stays owned and is named in the diagnostics.
- **Readers stop blocking at cleanup:** they publish with `put_nowait` once cleanup begins, so a full queue with no consumer can't hold them.
- **Reader exceptions** are recorded and never skip cleanup.
- **Malformed replies:** a malformed native reply now fails the host instead of desynchronising request/reply pairing. The startup wording stays "malformed startup handshake".

**Evidence:**
- `scripts/repro_phase35.py` holds the real stdout reader just before EOF. On `de8818a` all three paths FAIL: rollback and Stop claim release and admit a replacement Start; shutdown reports `released=True`. After the fix all three PASS (owned, refused, `released=False`, then complete after the reader is released).
- `backend/tests/test_comms_phase35.py` (13 tests, real children and readers) covers:
  - A: rollback with a live stdout reader;
  - B/D: Stop, for stdout and for stderr;
  - C/D: shutdown, for stdout and for stderr;
  - E: both readers alive, one released is not enough;
  - F: a failed reader start, for each stream;
  - G: reader exception, malformed reply, a full queue with no consumer (bounded), EOF;
  - H: the normal lifecycle.

  The ownership suites (228 passed, 2 skipped) passed 5/5. Afterwards there were 0 `medt_fw_host` processes and 0 `fw-*` reader threads.

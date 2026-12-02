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

## Lifecycle-path ownership matrix

| # | Path | Ownership established | Resources that can exist | Cleanup invoked | Completion decided by | Incomplete cleanup keeps an owner? | Next Start |
|---|---|---|---|---|---|---|---|
| 1 | Normal Start | `_session = s` before launch | process, 3 pipes, 2 reader threads | n/a | handshake ok → `running` | n/a | refused (running) |
| 2 | Process-launch failure | `_session` (provisional) | none (`proc` is None) | `_rollback_start` | `released` (True: nothing acquired) | n/a | allowed |
| 3 | Partial host init (reader start fails) | `host.proc` set at Popen return | process, 3 pipes, maybe 1 reader | `_rollback_start` → `close()` | `released` | yes: `start_failed` | allowed if released, else refused |
| 4 | Invalid handshake | `_session` + `host.proc` | process, pipes | `_rollback_start` → `close()` | `released` | yes: `start_failed` | as above |
| 5 | Handshake timeout (bounded `timeout_s`) | same | same | same | `released` | yes | as above |
| 6 | Child exit during startup (EOF) | same | exited process, pipes | same | `released` | yes | as above |
| 7 | Startup cancellation | not supported: start is synchronous under the lifecycle lock and bounded by the handshake timeout | | | | | |
| 8 | Startup rollback retry | `_session` in `start_failed` | whatever is outstanding | Stop → `_end` → `close()` (outstanding only) | `released` + no live worker | yes: stays `start_failed` | refused until released |
| 9 | Normal Stop | `_session` | process, pipes, workers, ticks | `_end` (staged, Phase 3.2/3.3) | thread liveness + tick lock + `released` | yes: `retiring` | refused until released |
| 10 | Stop after partial cleanup | `_session` (`retiring`) | outstanding only | `_end` retry | same | yes | refused until released |
| 11 | Receiver / native IPC failure | `_session` (`error`) | process, pipes | Stop → `_end` | same | yes | refused until Stop succeeds |
| 12 | Unexpected child exit | `_session` (`error` on next IPC) | exited process, pipes | Stop → `_end` | same | yes | refused until Stop succeeds |
| 13 | Session replacement | old `_session` must be cleared first | | | | | refused while the old session owns anything |
| 14 | Application shutdown | `_session` | any | `shutdown` → `stop` → `_end` | same | yes: reported `released: false`, session kept | n/a |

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

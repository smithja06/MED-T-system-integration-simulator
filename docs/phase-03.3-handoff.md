# Phase 3.3 Handoff: Complete Resource Cleanup and Off/On Concurrency

**Date:** 2026-12-01.
**Base:** `0ea49ab`. The Codex review of Phase 3.2 passed B-01, B-02, both original B-03 defects, B-04 and Gate A. Two findings remained.
**Next:** independent Codex re-review.

Phase 3 is **not** declared approved until Codex verifies this cleanup fix, which is an integrated release blocker. Phase 4 has not been started. Any separately authorised Phase 4 component work will go in separate commits.

## Finding A: Stop lost ownership of open IPC pipes

**Root cause.** `NativeFirmwareHost.close()` treated termination and stream release as one step:
- If `Popen.wait()` raised (Codex: an `OSError` after the real child had exited), the exception left `close()` before the three pipe closes ran.
- `_end` recorded the error and checked only `host.alive`, which was False because the child was dead. It therefore declared the session `stopped` and cleared it.
- stdin, stdout and stderr stayed open, and a second Stop had nothing left to clean.

**Resource model.** The process and each of the three streams are tracked separately, with `released` = process exited **and** all three streams closed.

| Resource | Authority |
|---|---|
| Native process | `Popen.poll()`. A wait() result or exception is never trusted on its own. |
| stdin / stdout / stderr | The real stream's `.closed` after each close attempt |
| Native host object | `released` |
| Session | Cleared only when every worker thread is dead and the host is `released` |

**`close()` stages.** It never raises, is idempotent and can be retried.
1. **Process.** If the child is running: QUIT, then bounded wait, terminate, bounded wait, kill, bounded wait. Every step is isolated: a `wait()` exception is recorded and escalation continues, and the outcome is decided by `poll()`.
2. **Streams.** Only once the process has exited, so never underneath a live child that a worker might still be talking to. stdin, stdout and stderr are each closed in their own `try/except` and verified via `.closed`. Streams already closed are never touched again, and nothing is recreated.

All failures are appended to `host.cleanup_errors` and surfaced in the session's `cleanup_errors`.

**Stop.** `_end` closes the host only when it is not yet released, and only after the Phase 3.2 conditions hold (no live worker, tick lock held). It then retires if the host is not `released`, naming the streams still open. The session, host and stream references are kept, and the next Stop retries only what is outstanding.

## Finding B: Off evaluated workers it did not cancel

**Root cause.** After joining its targets outside the lifecycle lock, Off computed `stuck` from the *current* `session.workers`. A concurrent On could reap the dead worker 1 and start worker 2 in that window, so Off reported the healthy, never-cancelled worker 2 as "did not retire".

**Correction.**
- Under the lifecycle lock, each Off gets an operation identity (`off_seq`) and captures its **target** worker references, then cancels exactly those.
- The joins and the completion check use only those references, by thread liveness (`[w.id for w in targets if w.alive]`).
- A replacement worker is never cancelled, joined or reported by an earlier Off.
- Messages name the operation (`Off #n`).

## Evidence

`scripts/repro_phase33.py` runs on both revisions; each finding uses a real native child.

**Before** (`0ea49ab`):
```
FAIL  A wait() OSError after real exit: first Stop=success (pipes closed {'stdin': False, 'stdout': False, 'stderr': False}, session kept=False); second Stop=success (pipes closed all False); child exited=True
FAIL  B Off reports replacement worker: Off result='CommsStopTimeout: continuous worker(s) [2] did not retire within 1.0 s; ...'; worker 2 alive=True, cancelled by Off=False
```

**After:**
```
PASS  A wait() OSError after real exit: first Stop=success (pipes closed {'stdin': True, 'stdout': True, 'stderr': True}); ... child exited=True
PASS  B Off reports replacement worker: Off result='success'; worker 2 alive=True, cancelled by Off=False
```

In A, the first Stop may now succeed **because** every resource is verifiably released. The `wait()` error stays recorded in `cleanup_errors` and in the session's `error`.

**Tests** (`backend/tests/test_comms_phase33.py`, 10 tests, all with a real child). Pipe failures are injected with a proxy whose `closed` reports the real stream.

| Test | What it checks | Result |
|---|---|---|
| A (2) | `wait()` raises after the real exit: three independent close attempts, all real streams closed, error recorded, Stop succeeds only because everything is released. Also: child already exited before Stop. | pass |
| B (3, one per pipe) | One close fails: the other two still close, the failed stream stays owned, the session stays retiring and recoverable, the retry touches only that stream, then Stop succeeds. | pass |
| C | The exact Codex sequence plus an outstanding stream: the first Stop keeps ownership, the second completes; all pipes closed, child dead, reader and worker threads gone. | pass |
| D | `wait()` fails while the child is really alive (QUIT swallowed, terminate/kill neutralised): streams stay open, host and session stay owned, state `retiring`. After the child really terminates, Stop completes. | pass |
| E | The exact Off/On interleaving: Off succeeds for worker 1; worker 2 keeps running, not cancelled, no overlap. | pass |
| F | Targeted worker alive past the timeout: Off reports `Off #n … [1]`, On is refused, Stop keeps the child and pipes open; after exit, Stop completes. | pass |
| G | Repeated Off, Off→On, On→Off, Stop during Off, session replacement, repeated Stop after partial pipe closure, worker exception with native exit. Asserts no orphaned worker, reader or native processes. | pass |

**Repetition:** all comms suites (Phase 3.3 + 3.2 + 3.1 + runtime + FW-01 native + units: 163 tests, 1 reference-gated skip) passed **5/5 consecutive runs**. After every run, `tasklist` shows **0** `medt_fw_host` processes.

## Regressions

- **Full backend** with both reference roots, 3 runs: 2 fully green (325 passed, 2 skipped). One run had a single failure in the known TD-06 timing-sensitive vision benchmark test, which also fails at the reviewed revisions.
- **Reproduction scripts:** Phase 3.1 (B-01, B-02, B-03) and Phase 3.2 (Defects A and B) still pass.
- **Unchanged since `0ea49ab`:** V1 codec, golden fixtures, the vendored sketch, UART, receivers, vision and frontend. Vitest and Playwright are therefore not affected and were not rerun.

## Limitations

- **Lazy reaping.** A worker whose thread has ended is still listed until the next lifecycle operation reaps it (as in Phase 3.2).
- **Retry, not repair.** A stream whose `close()` keeps failing keeps the session in `retiring`. Stop can be retried indefinitely, but nothing beyond retrying is attempted.
- **Hung IPC.** A child that survives QUIT, terminate and kill (seen only with injected faults) keeps the session retiring with its streams open, by design.

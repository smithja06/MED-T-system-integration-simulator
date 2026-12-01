# Phase 3.2 Handoff: Worker Ownership and Native Process Cleanup

**Date:** 2026-12-01.
**Base:** `89f9d8d`. The Codex review of Phase 3.1 passed B-01, B-02, B-04 and Gate A, and left two B-03 blockers.
**Next:** independent Codex re-review of B-03.

Phase 4 has **not** been started. TD-04 and TD-05 remain open in `docs/technical-debt.md` and are not affected.

## Root causes

| Defect | Root cause |
|---|---|
| **A: premature ownership release** | `_continuous_loop`'s `finally` removed the worker from `session.workers` itself, while its thread was still running. Every lifecycle check then saw no owner, so On started a replacement next to a live thread, and Stop's view of remaining resources was incomplete. |
| **B: failed startup** | The worker was registered (state `running`) *before* `Thread.start()`, and a start failure left that registration in place. The retry saw a "running" worker and returned success. Stop called `join()` on the never-started thread, which raised `cannot join thread before it is started`. Because the joins came before `host.close()` in an unprotected sequence, the exception skipped native cleanup: the session stayed `stopping` and the child stayed alive. |

## Worker lifecycle (`backend/medt_sim/comms/runtime.py`)

| State | Meaning |
|---|---|
| `starting` | Registered under `session.lock`, before `Thread.start()` |
| `running` | `start()` returned (`started=True`) and no cancellation is pending |
| `retiring` | Cancelled (Off or Stop), or the body finished on its own (for example after a native failure) |
| `exited` | Set **only by `_reap`**, after `Thread.is_alive()` is False for a started thread; ownership is then released |
| `start_failed` | `Thread.start()` raised. Recorded in `worker_log` with the error; the worker is removed in the same transaction (its thread never ran, so there is nothing to own) |

- The worker body only sets `body_done` and moves `starting`/`running` to `retiring`. It never touches ownership.
- `_reap` runs in On, Off, Stop, and the send and advance checks. It never blocks.
- `continuous` is true only for a `starting`/`running` worker whose body is not done.
- A cancellation that races thread start is handled: the controller promotes `starting` → `running` only if the worker is still `starting`.

## Stop cleanup order (`_end`)

1. Mark the session `stopping`, cancel every owned worker's token, and set `stop_evt`. No new ticks or workers can start.
2. Bounded `join()` for **started** threads only. Each join is in its own `try/except`, and failures are recorded.
3. `_reap`: confirm termination from thread liveness. Live workers stay owned.
4. Close the native host only if **no owned worker is alive** and the tick lock (held by every IPC) can be acquired within the timeout. The host is therefore never closed underneath an active IPC. A `close()` failure is recorded, not raised.
5. Decide the final state from the resources that actually remain (live worker, busy tick, live child, failed cleanup):
   - if anything remains: `retiring` with a specific message and `CommsStopTimeout`; ownership is kept and Stop can be retried;
   - otherwise: `stopped`. Recorded cleanup errors stay visible in `cleanup_errors` and `error`.

This replaces the Phase 3 behaviour of closing the child to unblock a stuck worker. A worker inside a real IPC call is bounded by the IPC timeout (2 s), after which it exits and a retried Stop closes the child.

**Locking:**
- Joins are always bounded.
- Off joins outside the lifecycle lock.
- Stop's bounded joins run under the lifecycle lock, as before.
- The worker takes only `session.lock` (briefly) in its exit path. It never takes the lifecycle lock, so it cannot deadlock while retiring.
- No lifecycle lock is held during native IPC.

## Evidence

**Reproduction script** (`scripts/repro_phase32.py`).

Before (`89f9d8d`):
```
FAIL  Defect A: off=CommsStopTimeout; on=started replacement; tx threads alive=2; stop=CommsStopTimeout while old thread alive=True
FAIL  Defect B: first On=RuntimeError; retry On=returned success; phantom running worker=True;
      stop=RuntimeError: cannot join thread before it is started; native child alive after Stop=True; unstarted thread joined=True
```
After:
```
PASS  Defect A: off=CommsStopTimeout; on=CommsBusy; tx threads alive=1; stop=CommsStopTimeout while old thread alive=True
PASS  Defect B: first On=CommsWorkerStartFailed; retry On=CommsWorkerStartFailed; phantom running worker=False;
      stop=ok; native child alive after Stop=False; unstarted thread joined=False
```

**Tests** (`backend/tests/test_comms_phase32.py`, 9 tests, real native child; liveness asserted with `Thread.is_alive()`/`join` and `Popen.poll()`):

| Test | Result |
|---|---|
| **A:** ownership kept until the thread terminates; then exactly one replacement | pass |
| **A:** Stop cannot succeed while the old thread is alive; the child stays open; a retry after termination succeeds | pass |
| **B:** failed start leaves no phantom worker, retry fails truthfully, a later On succeeds, the unstarted thread is never joined | pass |
| **B:** Stop after a failed start closes the native child | pass |
| **B:** start/immediate-cancellation race | pass |
| **C:** one worker's `join()` raises; the other is still processed; errors recorded; no success while a worker is alive | pass |
| **C:** `host.close()` raises; Stop reports retiring with the child alive; a retry succeeds | pass |
| **D:** worker held inside native IPC; Off times out, On is refused, Stop is retiring, `close()` is never called during IPC; release → Stop succeeds | pass |
| **E:** repeated Off/On/Stop, Stop during retirement, Stop after failed start, replacement, worker exception; no orphaned threads or child processes | pass |

**Repetition:** the concurrency suites (`test_comms_phase32` + `test_comms_phase31` + `test_comms_runtime`, 56 tests) passed **5/5 consecutive runs**. After the runs, `tasklist` shows **0** `medt_fw_host` processes.

**Changed expectations in earlier tests:**
- `test_stop_while_worker_blocked_before_ipc_retires_truthfully` now asserts that the child stays **open** while the worker is alive, and is closed by the retried Stop.
- Two Phase 3.1 tests now assert that a dead worker stays owned until a lifecycle operation reaps it.

## Regression status

- **Full backend** with both reference roots: across 9 runs, 5 were fully green (315 passed, 2 skipped: symlink permission, webcam opt-in). The other 4 had exactly one failure, always one of two timing-sensitive **vision** tests:
  - `test_benchmark_unique_publications_count_distinct_frames`;
  - `test_queued_frame_finalised_after_retired_worker_exits`.

  Run as a pair 6 times, they also fail at `89f9d8d` without these changes (4 of 6 runs; 5 of 6 with Phase 3.2). They don't touch the comms code, so they're recorded as **TD-06** and not fixed here.
- **Phase 3.1 reproductions:** B-01, B-02 and B-03 all still pass.
- **Unchanged since `89f9d8d`:** V1 golden fixtures, the vendored sketch and the frontend. Vitest and Playwright were therefore not affected and were not rerun.
- **API:** a worker start failure maps to **503 `worker_start_failed`**.

## Limitations

- **Stop can take a few seconds.** A worker blocked in a genuinely hung native IPC call is bounded by the IPC timeout rather than by Stop. Until that timeout fires, Stop reports `retiring` and keeps the child open, so Stop may need to be retried after about `ipc_timeout_s`.
- **Reaping is lazy.** A worker whose thread has ended stays listed (alive = false, `continuous` false) until the next lifecycle operation reaps it.

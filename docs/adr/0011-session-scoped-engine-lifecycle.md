# ADR-0011: Session-scoped engine lifecycle

**Status:** Accepted (Phase 2.1, 2026-11-29). Amends ADR-0004. Resolves RT-01, RT-02 and RT-03.

**Context.** Codex reproduced two failures:
- A Stop racing a Start left the engine `idle` while new workers ran.
- A failed source switch destroyed a valid session.

Workers and lifecycle code shared engine-wide fields across several lock scopes.

**Decision.**
- **One `Session` object per Start, Restart or source switch.** Each has a fresh `uuid4().hex` id and owns:
  - its source;
  - its capture and processing threads;
  - its capacity-1 slot;
  - its pipeline and strategy;
  - its accounting, latest result and telemetry.

  Workers receive their `Session` and never read engine-level mutable state.
- **One lifecycle lock (`Engine._lifecycle`)** serialises start, stop, pause, resume, restart, `update_config` and shutdown.
  - Workers never take it, so the holder can join workers without deadlock.
  - Acquisition is bounded (`lifecycle_timeout_s`, which raises `EngineBusy`).
- **Transactional source switch.**
  - The new source is opened and its processed geometry validated *before* the old session stops. On failure, the old session and the requested config are untouched.
  - Exclusive devices (same webcam index) can't be pre-opened. There the old session stops first, and a failed open leaves `state=error`, no session, and the previous requested config.
- **Paused state is preserved** across source switches and restarts.
- **Requested config** (latest accepted) and **applied config** (what the session's worker uses; it changes only between frames) are reported separately. Every frame carries the revision actually used.
- **Durable discontinuities.** A per-session continuity generation is stamped on every captured frame. Flow is only computed within one generation. A reset therefore can't be lost when its first frame is superseded.
- **Ownership and cleanup.**
  - The capture worker owns `read()` and closes the source when it exits (stop, EOF, error).
  - Joins are bounded. On a timeout the session stays visible as `state=error` with live workers counted, and its source is **not** released. New sessions are refused until the worker exits; no unsafe thread kill is attempted.
  - Processing failures count as `failed`, set `state=error` and stop capture.

**Session table** (also in `engine.py`):

| Operation | Session |
|---|---|
| start | new |
| restart | new |
| source switch | new |
| stop | ends it |
| pause, resume | same |
| config change without source change | same |

**Phase 2.2 amendment (RT-01A, RT-01B).**
- A Stop timeout leaves the session current in `retiring`, not orphaned. Stop keeps raising `StopTimeout` until all workers have exited. The last worker finalises the queue; the next Stop completes cleanup.
- `_orphans` was removed. Fully stopped = workers exited, queue finalised, source closed, moved to `_last_session`, publication invalidated.
- The applied config revision is promoted only after `apply_config` succeeds.

**Phase 3 consequence.** A future firmware subprocess and virtual UART become session-owned resources, with the same bounded shutdown. The host identity `(session_id, frame_id, config_revision)` stays separate from the V1 16-bit wire frame id, which wraps.

# ADR-0013: Telemetry accounting model and frame-identity presentation

**Status:** Accepted (Phase 2.1). Resolves PERF-01 and UI-01.

**Context.** Two problems:
- The dashboard put two-second rate estimates, each over its own first-to-last event span, next to session-cumulative drops. Codex reproduced "30 vs 30 FPS with 34 drops" from the same event totals.
- The browser could pair a previous frame's JPEG with the current frame's features.

**Decision.**

**Throughput.** Capture, completion and unique-publication counts are taken over **one common window**:
- the window is `(max(end - 2 s, session_start), end]`;
- `end` is the session end once stopped or ended (frozen), otherwise the snapshot time;
- `partial` is flagged while the session is younger than the window;
- all counts come from one snapshot under the session lock;
- while paused, the window keeps sliding, so rates fall towards 0.

**Session accounting.** Disjoint categories, with the invariant asserted on every snapshot:

```text
captured == completed + superseded + discarded + failed + queued + in_flight
```

- `superseded`: overwritten in the realtime capture slot.
- `discarded`: removed from the slot by stop, restart or source switch, by reason.
- `failed`: processing raised.

Publisher re-sends are never frame drops; they are counted as `publications_repeat`. Unique publications are keyed by `(session, frame_id)`, so reused frame ids in a new session count again.

**Latency.** Stage percentiles carry their own `latency_window_s` (10 s) and are labelled as host pipeline time, **not** camera-to-motor latency.

**Benchmark.** `scripts/benchmark.py` measures from the engine's event stream (`Engine(event_sink=...)`) with explicit warm-up and one window, independently of the dashboard.

**Phase 2.2 amendment (PUB-01, PERF-01A): publication transaction.**
- Snapshot (generation + session + same-session status, frame and telemetry), then encode outside locks, then atomic validate+commit under `_pub_lock`.
- Lifecycle transitions bump the generation and commit a status-only message before returning.
- A publication is counted only at commit. Failures (`publication_failures`) and obsolete discards (`publications_discarded`) are counted separately.
- "Publication" means committed to the broadcast cache. It is not delivery to, or rendering by, a client. Clients drop messages whose `seq` is not newer and messages that mix sessions.

**Presentation identity (frontend).**
- Every `LiveMessage` carries features, images and vectors from one `(session_id, frame_id, config_revision)`.
- The UI commits a presentation only when all its images have decoded and no newer frame has been committed (monotonic arrival sequence). Otherwise it keeps the previous coherent presentation and shows "decoding newer frame…".
- A message without features (stopped session, ended webcam session) clears the presentation, and a late decode can't resurrect it.
- `freshness` is `live`, `paused`, `historical` or `none`. Historical is used for ended video and synthetic sessions only, never for a webcam.

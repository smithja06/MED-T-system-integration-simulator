# ADR-0004: Single-process threaded runtime with latest-value slots

**Status:** Accepted (implemented in Phase 2).

**Context.**
- Freshness matters more than completeness.
- OpenCV releases the GIL in heavy calls.
- Windows `multiprocessing` spawn and frame copies add latency and complexity.
- The CM4 has only 1 GB.

**Decision.**
- Use capture, processing, output-scheduler and telemetry threads, connected by size-1 overwrite slots (latest wins).
- Monotonic ns timestamps.
- Commands carry `valid_until_ns`.
- The output is paced at a fixed rate (default 20 Hz, matching upstream `SEND_INTERVAL = 0.05 s`).
- The browser is a passive subscriber.

**Consequences.**
- Simple and low-latency.
- Revisit with process isolation only if profiling shows GIL contention.
- The same engine runs headless on a CM4 for benchmarking.

**Phase 2.1 amendment:** worker ownership, lifecycle serialisation and continuity generations are now defined by ADR-0011; accounting and windows by ADR-0013.

# ADR-0017: Constrained runs launched from the dashboard, with a per-frame record

**Status:** Implemented (after 0.9.0rc1; see `docs/phase-08-handoff.md`). Approved by the project owner. Supersedes one constraint of ADR-0015
("the application must not gain Docker control: no launch API"). Everything else in ADR-0015 stands.

**Context.** Constrained runs (ADR-0015) could only be started from a terminal with `scripts/medt_container.py`,
and a saved run kept a per-frame trace for its first 24 frames only. The owner asked for two things:

- start a constrained run of the embedded workload from the Performance Laboratory;
- review the saved run frame by frame, with the resource usage (CPU and memory) next to each frame.

ADR-0015 rejected a launch button because the obvious design mounts the Docker socket into the simulator, which is
equivalent to root on the Docker VM. That rejection still holds. This ADR keeps it.

**Decision.**

1. **The simulator starts the existing host launcher, nothing else.** `POST /api/constrained/launch` runs
   `scripts/medt_container.py embedded ...` as a child process with an argument list built only from a validated
   `LaunchSpec`: fixed choices and bounded numbers, no shell, no free-form Docker argument. All Docker control, limit
   verification, monitoring, outcome classification and cleanup stay in the launcher (ADR-0015, Phase 5B.1-5B.3).
   A UI run writes the same record as a terminal run. There is still no Docker socket in any container.
2. **Off unless the operator enables it.** The launch endpoints work only when the server is started with
   `--allow-container-launch` (or `MEDT_SIM_ALLOW_CONTAINER_LAUNCH=1`) and the server runs natively on the host. They
   are always refused inside a container (`--container`). Reading, comparing and importing records is unchanged.
3. **Embedded workload only.** The launch API runs Mode B only (the CM4-intended computation). Mode A, deploy,
   endurance and limit checks remain terminal-only. A *local* run (`--local`: a host process, no container, no limits,
   labelled as such) is offered too, for machines without Docker.
4. **Same rules as every other state change.** The launch and cancel endpoints need the control token (ADR-0012).
   One run at a time.
5. **A constrained run owns the engines while it runs.** Admission takes the coordinator's experiment ownership
   (Phase 5A.1) under the operation gate, so standalone sessions, integrated sessions, Laboratory experiments and
   hardware activation are refused until the run ends. A launch is refused while any of them is running. Host load
   from the simulator would otherwise distort the constrained measurement.
6. **Cancellation and shutdown are bounded.** The server talks to the launcher over its standard input. A `cancel`
   line, or end-of-file (the server stopped or crashed), sets the launcher's cancel event, which stops and removes the
   container as before. The launcher reports its progress as `MEDT_PROGRESS {json}` lines on standard output.
7. **Per-frame record.** Runs started from the UI set `frame_log`. The workload writes `frames.jsonl.gz` next to
   `result.json`. One line per frame, warm-up and measurement:
   - identity: frame id, source index, source time, measured or not;
   - status: completed or superseded (realtime mode);
   - the stage timings already measured;
   - usage at frame completion: the process CPU time and RSS and, inside a container, the container's own cgroup
     counters (`cpu.stat usage_usec`, `memory.current`);
   - per patch: edge density, motion, category, motor state; the V1 packet bytes;
   - a fingerprint of the input frame (CRC-32 of a 4x subsampled copy).

   A background writer serialises and compresses the lines. A full queue drops lines and counts them; processing is
   never blocked. Logging stops after `frame_log_max_s` (default 600 s); the run's summary statistics still cover the
   whole run. The record says that frame logging was on: its cost is part of the measurement.
8. **Frames are re-rendered on the host, not stored.** The viewer rebuilds an input frame from the recorded source
   index: synthetic scenes from their settings and seed, videos from the same file (checked by SHA-256). The rebuilt
   frame's fingerprint is compared with the recorded one. A frame that does not match is shown as **not verified**,
   never as the frame the run processed.
9. **External samples are associated, never interpolated.** The launcher's external monitor samples every 0.25 s for
   UI runs. Each frame shows the nearest sample and the time between them. Per-frame figures come from the
   workload's own cgroup reads. Both are labelled with their source.

**Consequences.**

- Anyone with the control token on a host where the operator enabled launching can start containers with fixed
  profiles. That is the same power as running `medt_container.py` in a terminal, and nothing more.
- The image must contain the per-frame recorder. Preflight checks the `medt-sim.frame-log` image label and asks for a
  rebuild when it is missing.
- Results remain desktop/container measurements. They are never CM4 or CM5 performance.

**Alternatives considered.**

- *Mount the Docker socket into the simulator.* Rejected again (root-equivalent on the Docker VM).
- *Call `perf/container.py` in the server process.* Rejected: a crash or a blocked Docker call would take the server
  with it, and the launcher's signal and cleanup behaviour is already proven as a separate process.
- *Store a thumbnail of every frame during the run.* Rejected: JPEG encoding inside the container uses the CPU and
  memory budget being measured. Re-rendering costs nothing during the run and is verified frame by frame.
- *Interpolate the external samples to each frame.* Rejected: it would present estimates as measurements.

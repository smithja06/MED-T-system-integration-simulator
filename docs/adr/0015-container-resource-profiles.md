# ADR-0015: Container resource profiles, external monitoring and the embedded-workload boundary

**Status:** Implemented (Phase 5B). Not independently approved.

**Context.** Phase 5B needs constrained desktop experiments that are trustworthy: limits that are really enforced,
resource figures with honest boundaries and units, and a measurement of the computation intended for the Raspberry
Pi CM4, separate from the whole simulator. Constraints:
- the application must not gain Docker control (no socket, no launch API). *Amended by ADR-0017: the simulator may
  start the host launcher (`medt_container.py embedded`) with validated arguments when the operator enables it; still
  no socket and no other Docker route.*
- authentication and loopback-only exposure (ADR-0012) must hold inside containers;
- desktop quotas must not be presented as CM4 speed.

**Decision.**

1. **One multi-stage image.** Node (frontend assets, build platform), g++ (the unmodified pinned sketch plus host
   harness, target architecture) and a Python 3.14.2 slim runtime with pinned requirements and a transitive
   constraints file. Non-root, read-only root filesystem, no capabilities, no Docker socket. Compose publishes on
   `127.0.0.1` only. `--container` binds `0.0.0.0` only inside the container namespace, only when the image says so;
   the Host and Origin allow-lists and the token are unchanged.
2. **Docker control lives in a host-side launcher.** `scripts/medt_container.py` (library `perf/container.py`) runs
   fixed profiles or a validated custom profile. The simulator only reads and imports the structured records it
   writes.
3. **Every constrained run verifies its limits in three layers:** requested, `docker inspect` and the kernel's cgroup
   files. A mismatch or an unverifiable limit refuses the run (`resource_limits_not_applied`). Swap is disabled
   whenever memory is limited. CPU quota and affinity are distinct; `os.cpu_count()` is never a limit.
4. **External monitoring.** Docker Engine API stats (outside the container) at 1 Hz; kernel `memory.peak` and
   `memory.events` read by the workload itself (Mode B) or once before Stop (Mode A). Measurement windows are located
   by workload markers in the daemon clock. Process, container and host figures are kept separate.
5. **Outcomes need corroborated evidence.** The workload's own result decides first. OOM is only reported with exit
   137 plus Docker OOM evidence and no result. An exit code alone is never OOM. Failed or partial workloads are never
   `completed`. Containers are always removed and are never restarted automatically.
6. **Two workload boundaries.**
   - Mode A runs the complete simulator (and its Laboratory) in the container.
   - Mode B (`perf/embedded.py`) runs the CM4-intended pipeline headless: production `FeaturePipeline`,
     `classify_feature_frame`, the shared integrated export rule `export_wire_states` (moved out of the coordinator so
     both use one rule) and the V1 encoder.

   Mode B offers `realtime` (source-paced, latest-frame slot) and `throughput` (every frame of a finite ordered input,
   source-time optical flow).
7. **TD-13 is resolved first:** bounded `FrameSources` (first/last 8 identities, exact total, truncation flag), before
   any sustained or constrained fault experiment.

**Alternatives considered.**
- *Mount the Docker socket into the simulator for a launch button.* Rejected: equivalent to root on the Docker VM;
  out of the security model.
- *`docker exec` sampling of cgroup files.* Rejected as the main monitor: each exec runs inside the container and
  adds CPU and pids to the measured cgroup. Used only once at start and once before Stop.
- *Compose `deploy.resources`.* Not relied upon: the launcher passes explicit `docker run` flags and verifies the
  kernel result instead of trusting a configuration label.
- *Live split-process integration (container workload feeding the host simulator).* Deferred: it is a larger
  redesign. Mode B produces real V1 bytes, which are checked byte-for-byte against the comms runtime and accepted by
  the experimental receiver and the native firmware.

**Consequences.**
- Constrained results are comparable only with their workload, profile, platform, input, instrumentation and mode,
  which every record and Laboratory row carries.
- ARM64 is verified for compatibility (emulated here). Timing from emulation is labelled and never used as
  performance.
- The images are local only; nothing is published.

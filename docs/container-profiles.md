# Container resource profiles, verification and monitoring (Phase 5B)

Engineering experiment profiles for constrained desktop experiments. **Not** measured hardware equivalence:

- a CPU quota on a modern x86-64 desktop does not reproduce Cortex-A72 execution speed (per-core speed, caches,
  memory bandwidth and SIMD differ);
- a memory limit reproduces a resource **ceiling**, not the CM4 memory architecture;
- ARM64 emulation verifies architecture compatibility, not native timing.

No Phase 5B result is physical CM4 performance.

## 1. Profiles

| Name | CPU quota | Memory limit | Swap | Purpose |
|---|---|---|---|---|
| `desktop` | none | none | Docker VM default | Desktop baseline; the Docker VM limits (24 CPUs, 15.18 GiB here) still apply |
| `cm4_ceiling` | 4.0 | 1024 MiB | disabled | CM4-inspired ceiling (4 cores, 1 GB module) |
| `cm4_budget` | 4.0 | 768 MiB | disabled | CM4 application budget (memory left for the application) |
| `reduced` | 2.0 | 512 MiB | disabled | Reduced-resource stress |
| `severe` | 1.0 | 256 MiB | disabled | Severe stress |
| `custom` | 0.1 … VM CPUs | 64 MiB … VM memory | disabled when limited | Validated custom profile |
| `local_desktop` | — | — | — | The embedded workload as a native host process (no container) |

- **Swap.** With a memory limit, `--memory-swap` equals `--memory`: swap disabled. Verified through `memory.swap.max`
  = 0 in the container's cgroup.
- **CPU quota is not affinity.** `--cpus 4` limits CPU *time* (CFS quota 400 000 µs per 100 000 µs period); threads
  may still run on any of the 24 VM CPUs. Optional affinity (`--cpuset 0-3`) is separate and recorded separately
  (`cpuset.cpus.effective`). `os.cpu_count()` inside a container reports the VM's 24 CPUs and is NEVER used as a
  limit. OpenCV keeps its default thread count unless a spec sets `cv_threads` explicitly. That default FOLLOWS the
  container's CPU quota (OpenCV reads the cgroup `cpu.max`): 24 with no quota, 4 for `cm4_*`, 2 for `reduced`, 1 for
  `severe` (observed in the Phase 5B matrix, `opencv_threads_effective`). The setting is
  recorded in every result. Phase 5B never tunes threading implicitly between comparable runs.
- **Profiles never change classifier, mapping or vision settings.** They only add container limits.

## 2. Verification (every constrained run)

Three layers are recorded and compared; any mismatch makes the run `resource_limits_not_applied`. It is then stopped
and is never labelled as running under the profile.

| Layer | Source | Example (`cm4_budget`) |
|---|---|---|
| Requested | profile | 4 CPU, 768 MiB, swap disabled |
| Docker-configured | `docker inspect` HostConfig | `NanoCpus` 4e9, `Memory` 805306368, `MemorySwap` 805306368 |
| Kernel-observed | container cgroup v2 files, read with `docker exec cat` at start and by the workload itself at start and end | `cpu.max` = `400000 100000`, `memory.max` = 805306368, `memory.swap.max` = 0 |

**One policy for every reading (Phase 5B.1).** Every kernel reading is checked against the request and Docker's
configuration at that time: the controller's start read; the workload's own `cgroup_start` / `cgroup_end` (embedded
workload, limit check, endurance); and the controller's read before Stop (Mode A). Docker's configuration is
inspected again at the end (`docker_configured_end`), so a limit changed during the run is caught. The result is
`verification.state`:

| State | Meaning | Outcome |
|---|---|---|
| `verified` | at least one usable reading, and every usable reading matches | the workload's own outcome |
| `mismatch` | any usable reading (or Docker's configuration) disagrees | `resource_limits_not_applied`, whatever the workload reported (kept as `workload_status` for diagnosis) |
| `unavailable` | no usable reading anywhere (a reading whose `cpu.max`/`memory.max` cannot be read is not usable) | a workload that completed becomes `incomplete` ("limits could not be verified"); never presented as verified |

An unusable controller start read does not refuse the run: verification is decided from every reading at the end.
`verification.observations` lists each reading and its result; `decisive_source` names the one that decided.

**Limits sampled during the run (Phase 5B.2).** The existing external monitor also records, at every stats sample,
Docker's configured CPU quota and memory limit (`HostConfig`) and the memory ceiling the stats report
(`memory_stats.limit`, the kernel cgroup limit, never memory consumption). Each distinct combination is tallied in
`record.limits_sampled` with its first and last daemon time and sample count; the tally is kept apart from the bounded
sample buffer, so an evicted sample cannot erase it (at most 32 combinations, then an `overflow` entry, itself a
mismatch). It joins the policy as the `sampled_during_run` observation:

- only equivalent semantics are compared: CPU = Docker's configured quota (the kernel CPU quota is not in the stats,
  so `kernel_observed` is null and the panel says "CPU not observed"); memory = Docker's configured limit and the
  stats ceiling. Without a requested memory limit the stats ceiling is the VM's memory and is not compared;
- a disagreement at any sample makes the run `resource_limits_not_applied` (decided by `sampled_during_run`); restoring
  the limits later cannot erase it. The workload's outcome and measurements are kept for diagnosis;
- sampled evidence can invalidate a run but never verify it alone: `verified` still needs a kernel cgroup reading;
- **limitation:** this is sampled verification. A change that starts and ends entirely between two samples (default
  interval 1 s) cannot be detected. Kernel readings at start and end still catch any change that persists to the end.

**Enforcement evidence** (`python scripts/medt_container.py verify --profile severe`): see `phase-05b-handoff.md` §6.
The CPU check runs 2 busy processes under a 1-CPU quota: CPU equivalents settle at the quota and periods are
throttled. The memory check allocates in a child process with swap disabled: the kernel OOM-kills the child at the
limit, and `memory.peak` equals the limit. The check is bounded by the container's own limits, so the host is never
exhausted.

## 3. Monitoring

Outside the container (`backend/medt_sim/perf/container.py`, run by the host launcher):

| Measurement | Source | Notes |
|---|---|---|
| Container CPU time | Docker Engine API stats (`cpu_usage.total_usage`, cgroup `usage_usec`), 1 Hz | Rates are deltas between samples over the samples' own daemon timestamps |
| CPU equivalents / share of quota | Δ CPU time / Δ elapsed; ÷ quota | 1.0 = one CPU busy |
| Throttling | `throttling_data` (`nr_periods`, `nr_throttled`, `throttled_usec`) | Throttling without failure is a resource flag (`cpu_throttled`), not a failure |
| Memory current | stats `usage` = cgroup `memory.current` | **Includes page cache** charged to the container (see below) |
| Anonymous / file memory | stats `memory.stat` `anon`, `file`, `inactive_file` | `anon` is the closest measure of the workload's own heap |
| Memory peak | cgroup `memory.peak` (kernel), read by the workload at its end (Mode B) or by the controller before Stop (Mode A) | Whole container lifetime |
| Memory events | `memory.events`: `max`, `high`, `oom`, `oom_kill` | `max` > 0 means reclaim at the limit (flag `memory_pressure`) |
| OOM evidence | Docker `State.OOMKilled`, Docker `oom` events, `memory.events oom_kill` | See §4 |
| Tasks | stats `pids.current` | |
| Exit | `docker inspect` `State` (`ExitCode`, `OOMKilled`, `Error`, times) | |

**Measurement window.** The workload prints `MEDT_PHASE measure_start` / `measure_end`; the controller reads them with
`docker logs -t`, which gives Docker-daemon timestamps, the same clock as the stats samples. The window summary uses
the samples inside it. In Mode A, the lab phase is polled over HTTP, so alignment is to host wall time, ±0.1 s plus one
sample interval (`window_alignment` says which). Lifetime summaries (including start-up and warm-up) are separate.

**Distinct quantities (never interchangeable):**

- Python backend / workload process RSS (the workload's own `psutil` samples; Mode A: the lab's process sampling);
- native firmware child RSS / CPU (Mode A, lab process sampling);
- container memory (`memory.current`, cgroup: all processes, page cache included) and container CPU (cgroup);
- whole-host / Docker VM figures (context only, `environment`).

**Cache accounting.** `memory.current` counts anonymous memory plus page cache charged to the cgroup. A page is
charged to the cgroup that first faults it in. Shared-library and image pages already cached by an earlier container
may stay charged to that earlier (now dead) cgroup. Process RSS counts every mapped resident page, including shared
libraries. So RSS can EXCEED container `memory.current`: observed in Mode A, ~118 MiB backend RSS against ~85 MiB
`memory.current`. Docker's CLI `docker stats` subtracts `inactive_file`; the records keep the raw value and the
breakdown.

**Monitoring overhead.** The external monitoring adds no instrumentation to the measured workload process, but it is not free: Docker daemon stats requests (1 Hz), `docker exec` cgroup probes (once at start; Mode A also once before Stop), `docker logs` reads and, in Mode A, the launcher's HTTP polling of the lab (10 Hz) all run on the same host and Docker VM, and `docker exec` probes run inside the container's cgroup. The start probe precedes the measurement window; Mode A's end
probe and HTTP polling overlap it. These costs are small but system-wide; they are not zero.

## 4. Outcomes

| Outcome | Rule |
|---|---|
| `completed` | The workload wrote a completed result (exit 0 for Mode B) AND the limits are verified. A process inside the container may have been OOM-killed (for example the limit check's child); the reason says so and the flag `oom_kill` is set |
| `cancelled` | The controller was asked to cancel (Ctrl+C → `docker stop`, SIGTERM) and the workload's saved result acknowledged it, or no result exists after checking every result location |
| `failed` | The workload saved a failure, including one saved before or during a launcher cancellation (its own diagnostic is kept) |
| `incomplete` | The workload reported incomplete collection (input exhausted, max-duration cap), the controller deadline was reached, or the workload completed but its limits could not be verified |
| `oom_killed` | No workload result, exit 137 (SIGKILL), AND corroborated OOM evidence (Docker `OOMKilled` or an `oom` event) |
| `unexpected_exit` | No workload result otherwise. Exit 137 without OOM evidence is "killed without OOM evidence", never OOM |
| `resource_limits_not_applied` | Verification failed; the run was refused |

**The saved workload result is authoritative (Phase 5B.1).** The launcher retrieves it before classifying:
- Mode B, limit check and endurance read `result.json` from the run directory;
- Mode A: after a launcher cancel or deadline, the launcher posts the lab's Cancel and waits (bounded, 30 s) for the
  lab to save its result, then reads it over HTTP; if that fails, it reads the lab's own result file
  (`sim/<experiment id>.json` on the mounted results directory) after the container stops.

A cancel request never turns a saved outcome into a cancellation: the Phase 5A rule applies (an observed operational
failure stays `failed`, with `failure_preserved` and the native diagnostic). The record keeps both sides:
`workload_status` (inner) and `status` (outer), plus `launcher` (`requested_stop`, `cancel_requested`) and
`workload_result_retrieval` (what was checked and how the result was found, or an explicit note that none was).

Never inferred: OOM from an exit code alone; `completed` for a failed or partial workload. Resource flags
(`cpu_throttled`, `memory_pressure`, `oom_kill`, `limits_unverified`) annotate any outcome. The Phase 5A
failure-versus-cancellation policy is unchanged inside Mode A runs (the lab's own status is reported).

When a container dies before writing a result, the host-side record still holds the samples, the kernel readings
taken so far, the exit state, OOM evidence and the last 40 log lines.

## 5. Workload boundaries

| | Mode A: complete simulator (`simulator`) | Mode B: embedded workload (`embedded`) |
|---|---|---|
| Runs | Vision, classification, V1 encoding, virtual UART, receiver, native host or ERM model, backend API, telemetry, Laboratory runner | Input acquisition (synthetic render / video decode), preprocessing, Canny, DIS, optional existing motion compensation, aggregation, normalization, classification, integrated export rule, V1 packet preparation |
| Excludes | The browser | UART, native host, receiver, ERM, API, dashboard, JPEG/visualization, analysis |
| Pacing | Real time (Laboratory run) | `realtime` (source-paced, latest-frame slot) or `throughput` (every frame, no pacing) |
| Purpose | Integrated stability and packaging under limits | The CM4-intended computation |

Mode B is a verified headless benchmark of the same production code. It is **not** live split-process integration:
the simulator does not consume its packets live (a future improvement). Compare stage timings across the modes, not
total CPU or FPS.

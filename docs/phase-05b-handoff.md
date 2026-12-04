# Phase 5B handoff: Docker hardware-constrained simulation and embedded workload benchmarking

**Status:** implemented and validated by the implementer, 2026-12-04. **Not independently approved.** Phase 5C was not
started. No figure in this document is physical Raspberry Pi CM4 performance: every number comes from a Windows 11
desktop (AMD Ryzen AI 9 HX 370) running Docker Desktop's WSL2 VM, with or without container limits. ARM64 runs were
emulated (QEMU).

Base: accepted Phase 5A checkpoint `22f1f19`. Design: ADR-0015. Guides: `docker.md`, `container-profiles.md`,
`performance-lab.md` §11.

## 1. What was delivered

| Item | Where | Notes |
|---|---|---|
| TD-13 resolved | `comms/runtime.py` (`FrameSources`), `tests/test_comms_td13.py`, `scripts/repro_td13.py` | Open-frame provenance keeps the first/last 8 identities, the exact total and a truncation flag |
| Linux container | `Dockerfile`, `.dockerignore`, `compose.yaml`, `constraints.txt`, `__main__.py --container` | Complete simulator incl. native firmware host built from the unmodified sketch; loopback publishing; non-root; read-only rootfs |
| Resource profiles + verification + monitoring | `perf/container.py`, `perf/cgroup.py`, `perf/limitcheck.py`, `scripts/medt_container.py` | Host-side only. requested = docker = kernel, or the run is refused |
| Embedded workload (Mode B) | `perf/embedded.py`, `integration.export_wire_states` | Production pipeline + classifier + shared export rule + V1 encoder; `realtime` and `throughput` modes |
| Laboratory integration | `perf/constrained.py`, `api.py` `/api/constrained*`, `ConstrainedRuns.tsx` | Read, compare, CSV export, token-protected import. No launch route |
| Sustained truncation endurance | `perf/endurance.py` | Separate from the 0.2-capped Laboratory experiments |
| Experiment matrix and reports | `scripts/run_phase5b_matrix.py`, `report_phase5b.py`, `compare_embedded.py` | Results under gitignored `results/constrained/` |
| Docs | `docker.md`, `container-profiles.md`, ADR-0015, `performance-lab.md` §11, `architecture.md`, `setup.md` §4d, `technical-debt.md`, AGENTS.md, CLAUDE.md | |

## 2. Commits (local, not pushed)

| SHA | Summary |
|---|---|
| `4d41b03` | fix(comms): bounded open-frame provenance (TD-13) |
| `0f3f7e1` | build: Linux container for the complete simulator |
| `116f648` | feat(perf): embedded workload, container profiles, verification and monitoring |
| `e9aa04c` | feat(lab): constrained runs in the Performance Laboratory |
| `46cc1ca` | feat(perf): sustained-truncation endurance workload, experiment matrix and cross-platform comparison |
| `e853506` | build: keep container build inputs LF on Windows checkouts |
| `65f1abd` | docs: Docker setup, container resource profiles, ADR-0015 and Phase 5B guidance |
| `be94e59` | fix(lab): normalize architecture names before marking a constrained run emulated |
| (this commit) | docs: Phase 5B handoff |

## 3. Commands

```powershell
$env:PYTHONPATH = "backend"
docker build --target runtime -t medt-sim:local --build-arg MEDT_SIM_COMMIT=$(git rev-parse --short HEAD) .
docker build --target test -t medt-sim:test .
docker run --rm --network none medt-sim:test                                   # Linux full backend suite
docker buildx build --platform linux/arm64 --target runtime -t medt-sim:local-arm64 --load .
docker compose up                                                              # http://127.0.0.1:8765
python scripts/medt_container.py env
python scripts/medt_container.py verify --profile severe
python scripts/medt_container.py embedded --profile cm4_budget --mode throughput --measure-frames 1500
python scripts/run_phase5b_matrix.py --repeats 2                               # ~8 min here
python scripts/report_phase5b.py
python scripts/compare_embedded.py results/constrained/<amd64>/record.json results/constrained/<arm64>/record.json
python scripts/repro_td13.py
```

## 4. Environment (verified, unchanged)

Docker Desktop 4.101.0 (it was started; no settings were changed), Engine 29.10.1 (API 1.57), Compose v5.8.1,
Buildx v0.39.0. WSL2 kernel 6.18.58.1; VM 24 CPUs / 15.18 GiB (WSL2 defaults, no `.wslconfig`); cgroup v2,
private namespace; CPU quota, cpuset, memory, swap and pids limits supported. ARM64 through Docker Desktop's built-in
QEMU binfmt (no host change). Host: Windows 11 Pro, Python 3.14.2, Node 24.13.0.

## 5. TD-13 (resolved)

Before: an open (never-terminated) frame accumulated one source identity per packet (5000 identities after 5000
truncated packets). After: 16 retained identities plus the exact total, at any length; RSS flat (~1.2 MiB growth
over 30 000 packets in `repro_td13.py`). The reason text says `... N more ...`; events and provenance carry
`frame_sources_total` / `frame_sources_truncated` only when truncated, so existing records are unchanged. The
Laboratory's 0.2 truncation cap stays: it is an accepted Phase 5A contract (`test_perf_phase5a.py` rejects 0.5).
Sustained truncation is a separate workload (§9).

## 6. Limit enforcement evidence (`verify --profile severe`: 1 CPU, 256 MiB, swap disabled)

- Verification: requested, `docker inspect` (`NanoCpus` 1e9, `Memory` = `MemorySwap` = 268435456) and kernel
  (`cpu.max` `100000 100000`, `memory.max` 268435456, `memory.swap.max` 0) agree.
- CPU: two busy processes settle at **0.992 CPU equivalents**; every scheduling period in the window was throttled.
- Memory: a child process allocating in steps reported 224 MiB, then was SIGKILLed by the kernel OOM killer;
  `memory.peak` = 256 MiB (= limit), `memory.events` `oom_kill` 1, `max` 39. The check itself completed; outcome
  `completed` with flags `memory_pressure`, `oom_kill` (the child, not the container, was killed: correctly not
  `oom_killed`).

## 7. Measurements (matrix `matrix-20261204-150522`, 2026-12-04 14:57–15:05, 34 runs, all `completed`, all container limits verified)

Workload unless stated: Mode B, synthetic `global_translation` (the `EmbeddedSpec` default; corrected in Phase
5B.1 from the matrix records), process width 320, experimental24, `full` instrumentation, amd64 native. OpenCV
threads were left at the default, which FOLLOWS the container's CPU quota (corrected in 5B.1; recorded per run as
`opencv_threads_effective`): 24 for the local process and the unlimited `desktop` container, 4 for `cm4_ceiling` /
`cm4_budget`, 2 for `reduced`, 1 for `severe` and the custom 1-CPU probe. Throughput runs measured 300 to 1,500
warm-up-excluded frames (A and E: 1,500; B: 1,500, the custom probe 300; C and D: 1,000; G: 600). FPS = completed /
elapsed (acquisition included).

**A. Environment (throughput, 2 repeats, means):** local Windows process 143.1 FPS; container `desktop` 145.4;
`cm4_ceiling` 150.5; `cm4_budget` 150.5. Total p50 6.4–6.6 ms. Container CPU 1.70–1.72 CPU equivalents under the
4-CPU quota (~43 % of quota, no throttling); unconstrained container 4.7–4.8 (OpenCV spreads over 24 threads with no
throughput gain). Container memory (cgroup, cache included) 49–51 MiB; process RSS 81–82 MB (RSS > cgroup, see
`container-profiles.md` §3). Real time (30 fps source): 30.0 FPS, 0 superseded, 0.44 CPU equivalents in `cm4_budget`
(0.82 for the local process).

**B. Degradation:** `reduced` (2 CPU / 512 MiB) 153.1 FPS, 1.25 CPU eq, no throttling; `severe` (1 CPU / 256 MiB)
147.5 FPS at 1.00 CPU eq, 8.8 % of periods throttled. At width 640: `severe` real time held 30.0 FPS (0 superseded,
35 % of quota); a custom 1 CPU / 64 MiB probe at width 640 COMPLETED (83.1 FPS, cgroup peak 52.8 MiB under 64 MiB,
10 % throttled). The intended failure probe therefore did not fail: the workload's working set fits in 64 MiB, and
no memory-failure point was found for Mode B.

**C. Resolution (`cm4_budget` throughput):** width 160: 169.4 FPS, p50 5.63 ms (DIS 0.08, Canny 0.33 ms);
320: 151.7, 6.36 ms (0.27 / 0.88); 640: 103.8, 9.11 ms (0.78 / 1.43); memory 49 → 56 MiB.

**D. Real time vs throughput (width 640, `cm4_budget`):** real time 30.0 FPS (source-limited, 15 % of quota, p50
9.53 ms); throughput 104.0 FPS (48 % of quota). The real-time headroom at 30 fps is ~3.5× on this desktop. That
says nothing about the CM4.

**E. Instrumentation (3 repeats):** `full` 151.5 FPS mean (151.1–152.4), `reduced` 151.1 (150.8–151.6): the
difference is within run-to-run variation; CPU identical (1.71–1.73).

**F. Workload boundary (`cm4_budget`, real time, 30 fps):** complete simulator (Mode A) experimental24: 30.0 FPS,
0.55 CPU eq, cgroup 89 MiB (peak 95), RSS 124 MB; legacy16 through the native firmware host: 30.0 FPS, 0.47 CPU eq,
peak 94 MiB. Embedded (Mode B): 30.0 FPS, 0.44 CPU eq, cgroup 52 MiB. The totals are different work: Mode A's
(2.5–3.0 ms p50) is the vision pipeline total; Mode B's (8.5 ms) is pipeline + classify + export + V1 encode per
frame. The comparable rows agree (p50, experimental24): vision total 2.89 ms (B) / 2.52 (A); DIS 0.32 / 0.30;
Canny 1.00 / 0.93; classify + export 5.51 (B) / classification total 4.63 (A). Classification of the 24-patch
experimental profile costs more than the whole vision pipeline here (legacy16 classification total 1.00 ms). Compare
stage rows, not totals (`performance-lab.md` §11).

**G. Motion compensation (`cm4_budget` throughput):** none 154.6 FPS (p50 6.26 ms); `homography_orb` 64.3 FPS
(p50 15.25 ms). Compensation is the largest single cost measured in Phase 5B.

**ARM64 (emulated, compatibility only):** `cm4_budget`, 100 frames, throughput: completed, 64/64 packets valid.
`compare_embedded.py` against the same run on amd64: every required property equal (configuration identity, grid,
patch ids, processed size, source indices and times, packet validity); edge density max |Δ| 0.0; motion max |Δ|
1e-4 px; categories, states and V1 wire bytes equal in 100/100 frames. Emulated speed (7.0 FPS) is QEMU, not ARM64
and not CM4.

## 8. Correctness evidence for Mode B

- Matches an independent run of the production components frame by frame (both receiver profiles).
- Its V1 packets are byte-identical to the comms runtime's for the same states and are accepted by the experimental
  receiver and by the native firmware host (legacy16).
- Throughput processes every frame in order with source-time optical flow; an exhausted finite input is
  `incomplete`; real time supersedes when it cannot keep pace; cancellation is reported truthfully.

## 9. Sustained truncation endurance (`severe`, every frame truncated)

| Run | Packets | Retained ids | Total kept | RSS first → last checkpoint | cgroup peak | Recovery | Checks |
|---|---|---|---|---|---|---|---|
| experimental24 | 50 000 | 16 | 50 001 | 67.42 → 67.93 MB | 43.6 MiB | closing frame `rejected` (overflow), provenance `mixed`, not authoritative; next 4 packets accepted, single provenance; open frame 0 | 7/7 |
| legacy16 (native host) | 20 000 | 16 | 20 001 | 66.93 → 67.86 MB | 43.8 MiB | same | 7/7 |

Checks: provenance bounded, exact total kept, no fabricated decode during the fault, closing frame mixed and not
authoritative, recovered, one terminal outcome per packet (50 005 / 20 005), ledger consistent.

## 10. Validation

| Suite | Result |
|---|---|
| Host full backend (Windows, once, final checkpoint) | 1531 passed, 12 skipped, 0 failed (247.6 s) |
| Linux container full backend (`medt-sim:test`, amd64) | 1532 passed, 11 skipped, 0 failed (216.2 s). Includes the native firmware host and both receivers on Linux |
| ARM64 emulated subset (5B, TD-13, comms units, comms 3.10, tactile classify) | 198 passed, 1 skipped, 8 failed: the `test_comms_phase310` physical-pipe framing tests hit their fixed 1.0 s IPC timeout under QEMU (TD-27); they pass natively. Phase 5B suite alone: all passed. The independent review re-ran the timing-sensitive tests on ARM64 with review-only timing allowances and reported them passing (production IPC timeouts unchanged; no review artifact with counts was retained in this repository) |
| Frontend | `tsc -b` clean; Vitest 78/78 (7 files); `vite build` OK; Playwright (Chromium) `performance.spec.ts` + `integrated.spec.ts` 7/7 |
| Compose security checks | `docker compose up`: port published only as `127.0.0.1:8765` (LAN address refused); uid 10001; read-only rootfs; not privileged; `cap_drop ALL`; `no-new-privileges`; no Docker socket; media mounted read-only; POST without token 403 (import and experiments); foreign Origin 403; foreign Host 400; dashboard served; 41 constrained records listed |
| Leftover containers after all runs | 0 |

## 11. Deviations from the brief

- **No memory failure point for Mode B.** The planned 64 MiB probe completed (§7 B). The memory-limit mechanism is
  demonstrated by `verify` (§6) instead.
- **Live split-process integration not built** (TD-25); Mode B packets are verified offline against the runtime and
  both receivers.
- **ARM64 only emulated**; 8 timing-bound tests fail under emulation (TD-27).
- **OpenCV threads left at default** for comparability with Phase 5A; recorded per run (TD-26). The default follows the CPU quota (24 / 4 / 2 / 1 threads by profile; corrected in 5B.1).
- **External monitoring is not free** (corrected in 5B.1): external monitoring adds no instrumentation to the measured workload process, but it is not free: Docker daemon stats requests (1 Hz), `docker exec` cgroup probes (once at start; Mode A also once before Stop), `docker logs` reads and, in Mode A, the launcher's HTTP polling of the lab (10 Hz) all run on the same host and Docker VM, and `docker exec` probes run inside the container's cgroup.
- **Laboratory 0.2 truncation cap kept** (accepted 5A test); sustained truncation uses the endurance workload.
- **Webcam not available in containers** (Docker Desktop has no USB passthrough).

## 12. Open questions and decisions (recorded 2026-12-04)

| Open question | Decision |
|---|---|
| OpenCV threading policy (TD-26) | Evaluate explicitly in Phase 5C |
| Can the CM4 afford motion compensation? (§7 G) | Not yet established; compare alternative algorithms |
| Native ARM64 verification (TD-27) | Perform on physical hardware when available |
| Live split-process integration (TD-25) | Keep TD-25 deferred for now |

These are decisions about future work only; nothing was implemented for them in Phase 5B.

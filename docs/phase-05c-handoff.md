# Phase 5C handoff: existing pipeline optimization and performance evaluation

**Status:** implemented and validated by the implementer, 2026-12-05, for operational review. **Phase 5C is not
independently approved. Phase 6A was not started.** Every figure here is a desktop or Docker container measurement
on the development host (x86-64, 24 logical CPUs, Docker Desktop / WSL2). **None of it is physical Raspberry Pi CM4
performance**, and the CPU/memory profiles do not reproduce any physical processor.

Baseline checkpoint: `07c8be5` (Phase 5B approved). Optimization commit: `5d90f59`.

The pipeline is unchanged:
- input, preprocessing, Canny edge density, DIS flow, aggregation, normalization, classification, V1 encoding;
- no new mappings, classifiers, depth models or compensation algorithms;
- no change to defaults (compensation `none`, OpenCV threads, widths, thresholds, presets);
- the Mode B terminal outcome policy, the Laboratory and the launcher are untouched.

## 1. Baseline (matched)

| Item | Value |
|---|---|
| Workload | Mode B embedded workload (`perf/embedded.py`), throughput mode, 30 warm-up + 1,500 measured frames (severe: 600) |
| Scene | synthetic `global_translation` (2 px/frame at 640 px) |
| Resolution | 640×480 input, processed at 320 (aspect kept) |
| Grid / profile | 6×4, `experimental24` (one run `legacy16`) |
| Classifier | `combined_table`, example normalization (edge 0–0.3, `motion_raw_px` 0–20), example nine-state mapping |
| Compensation | `none` |
| DIS / Canny | `ultrafast`; 60 / 150 |
| OpenCV threads | default (follows the CPU quota: 4 / 2 / 1; desktop 24), applied count recorded per run |
| Instrumentation | `full` (one `reduced` run) |
| Limits | `cm4_budget` 4 CPU / 768 MiB unless stated; every run `verified` (requested = Docker = kernel, sampled during the run) |
| Workload boundary | the container's cgroup, measured externally; window = workload `MEDT_PHASE` markers (actual interval recorded) |
| Images | `medt-sim:5c-before` (built from `07c8be5`), `medt-sim:5c-after` (built from `5d90f59`) |

## 2. Profiling

Host profiling of the real `Workload.compute` (`cProfile` kept separate from timing runs; timings from un-profiled
runs only). Defaults, 640→320, 24 threads, 600 frames:

| Stage | ms/frame (host, HEAD `07c8be5`) |
|---|---|
| Acquisition | 0.85 |
| Preprocess (resize + grey) | 0.19 |
| Canny / edge density total | 0.92 / 1.04 |
| DIS flow | 0.47 |
| Flow aggregation | 1.00 |
| **Classification** (normalization + classification + validation + result construction) | **5.20** |
| **Export** (wire states) | **2.44** |
| V1 encoding | 0.04 |
| Total | 10.95 (83.6 FPS) |

`cProfile` over 200 frames of classification + export (2.56 s): **`config_id()` took 1.46 s (57 %)**, about 81 calls
per frame. That is the canonical-JSON SHA-256 of the mapping, recomputed for every patch's `WireCommand` and for
every embedded-snapshot check. Most of the rest was Pydantic validation and construction of the `WireCommand` per
patch. The numerical normalization and classification took under 0.1 s. `legacy16` (no mapping) was already cheap
(1.11 + 0.43 ms).

The root cause is therefore identity recomputation, not classification arithmetic.

## 3. Optimization (`5d90f59`, `tactile/contracts.py`)

- **`config_id()` memoised per frozen instance.**
- **`ExperimentalMapping.command_for_wire_state()` memoised per instance and wire state.** Validation of the
  argument still runs on every call; errors are never memoised.
- The memo is a module-level side table keyed by `id()` and guarded by a weak reference. It is not a Pydantic
  private attribute, because those take part in `__eq__`. Entries are released with their instance.
- It never crosses instances: every embedded snapshot and revalidated copy computes its own identity, so
  `verify_result`, `revalidated()` and the result validators still recompute and compare identities as before.

Phase 4A contracts preserved: strategies, normalization, mappings, explicit off, non-actionable behaviour,
provenance, configuration identities (same values), receiver admission, legacy state 0, validation boundaries. The
remaining classification cost (about 1 ms per frame) is the Pydantic validation those contracts require; it was
kept (TD-19 note in §11).

**Rejected candidate.** A faster flow aggregation (contiguous mean when every pixel is finite, 0.47 → 0.39 ms on the
host) was **not** adopted: its float sums are not bit-identical to the current per-patch mean (two of three scenes
differed), so equivalence could not be shown, and the gain is small.

## 4. Tests

`backend/tests/test_perf_phase5c.py` (10 tests):
- the memoised identity equals a fresh computation, for five presets and for validated copies;
- the memo never crosses instances and is released after garbage collection;
- equality, hashing and immutability are unchanged;
- memoised commands equal fresh commands, and errors (unmapped, bool, out of range, float) are raised every time;
- stale and substituted identities are still rejected;
- a mapping mutated through `object.__setattr__` after its identity was memoised is still rejected at the result
  boundary ("mapping identity/name/label do not match the embedded mapping").

## 5. Output equivalence

DIS is not bit-reproducible between runs (TD-30), so end-to-end comparison cannot be exact. Instead,
`scripts/classification_equivalence.py` captures vision features once and replays the identical features through the
real `Workload.compute` (classification, export, V1):
- 480 captured frames: 2 grids × 6 scene/compensation cases × 40 frames. The cases are uniform, static, moving
  object and global translation with `none`, plus moving object and global translation with `homography_orb`;
- 96 configurations: 2 profiles × 4 strategies × 2 unavailable policies × 6 cases;
- per frame: the full result JSON, wire states, non-actionable reason and V1 bytes, hashed.

| Run | Result |
|---|---|
| Baseline twice (`07c8be5`) | identical to each other |
| After `5d90f59` (twice, and once more at the end) | **identical to the baseline**: 3,774 actionable, 66 non-actionable frames |

The Docker packet digests (§7) also match before/after for every scene, as a secondary check.

## 6. OpenCV threading (TD-26)

Optimized image, throughput, global translation. `cv_threads` omitted = the default, recorded as applied.

| CPUs (profile) | Threads | FPS | Total mean / p95 ms | CPU equiv. | Quota used | Throttled |
|---|---|---|---|---|---|---|
| 1 (`severe`, 256 MiB) | 1 | 251.1 | 3.83 / 4.29 | 1.00 | 1.00 | 0.10 |
| | 2 | 199.9 | 4.85 / 8.55 | 1.00 | 1.00 | 1.00 |
| | 4 | 134.0 | 7.15 / 48.86 | 1.00 | 1.00 | 1.00 |
| | default (1) | 255.1 | 3.78 / 4.08 | 1.00 | 1.00 | 0.05 |
| 2 (`reduced`, 512 MiB) | 1 | 255.2 | 3.78 / 4.03 | 1.00 | 0.50 | 0 |
| | 2 | 266.3 | 3.60 / 4.12 | 1.44 | 0.72 | 0 |
| | 4 | 253.0 | 3.79 / 4.32 | 2.00 | 1.00 | 1.00 |
| | default (2) | 276.6 | 3.47 / 4.06 | 1.42 | 0.71 | 0 |
| 4 (`cm4_budget`, 768 MiB) | 1 | 248.7 | 3.86 / 4.21 | 1.00 | 0.25 | 0 |
| | 2 | 264.5 | 3.63 / 4.15 | 1.45 | 0.36 | 0 |
| | 4 | 270.2 | 3.54 / 3.89 | 2.27 | 0.57 | 0 |
| | default (4) | 266.9 | 3.59 / 3.90 | 2.24 | 0.56 | 0 |
| 4 (`cm4_ceiling`, 1024 MiB) | default (4) | 266.7 | 3.60 / 3.92 | 2.29 | 0.57 | 0 |
| 4 (custom, 2048 MiB) | default (4) | 271.9 | 3.53 / 3.82 | 2.29 | 0.57 | 0 |
| desktop (no limits) | default (24) | 266.2 | 3.60 / 4.13 | 7.01 | | |
| desktop | 4 | 270.3 | 3.56 / 3.86 | 2.31 | | |

Single runs. Differences under about 5 % are within run-to-run variation (the three matched repeats in §7 spread
about 1 %), so they are not claimed as effects.

Findings:
- **More threads than the CPU quota is harmful.** At 1 CPU, 2 and 4 threads lose 22 % and 47 % throughput, the
  quota is throttled in every period, and the p95 rises to 8.6 and 48.9 ms.
- **Within the quota, extra threads buy little.** 1 → 4 threads at 4 CPUs: +9 % throughput for 2.3× the CPU.
  `cv_threads=1` is the CPU-efficient choice (about 4 ms of CPU per frame vs about 8.4).
- **The default already follows the quota** in containers, so it never oversubscribes there. On the unconstrained
  desktop it uses 24 threads for no gain over 4 (7.0 vs 2.3 CPU equivalents).
- Memory is not affected (about 49–50 MiB container memory, 80–82 MiB RSS).

**Decision: keep the default; no code change.** It is never worse than the best explicit setting by more than run
noise in any constrained profile. The setting stays explicit and reproducible per Mode B run (`--cv-threads`,
recorded as `opencv_threads_effective`) and is process-global, set once at workload start, never during a run. Mode
A does not change it (TD-31). Phase 6A can carry `cv_threads` (or "1 = efficiency") into hardware profiles.

## 7. Before / after (matched, interleaved, real Docker)

| Case | Before `07c8be5` | After `5d90f59` | Change |
|---|---|---|---|
| `cm4_budget` ×3, FPS (range) | 151.5 (151.1–151.7) | 269.8 (268.4–270.6) | **+78 %** |
| total mean / p95 ms (mean of 3) | 6.41 / 7.14 | 3.55 / 4.03 | −45 % |
| vision ms | 1.99 | 1.92 | unchanged |
| classification ms (p95) | 2.96 (3.33) | 1.06 (1.21) | **−64 %** |
| export ms | 1.43 | 0.54 | −62 % |
| CPU equivalents | 1.73 | 2.27 | more frames per second |
| CPU per frame (equiv. ÷ FPS) | 11.4 ms | 8.4 ms | −26 % |
| container memory max | 49.2–49.8 MiB (one 243 MiB first-run reading, page cache) | 49.6–50.1 MiB | unchanged |
| RSS peak | 80.3–81.5 MiB | 80.8–81.1 MiB | unchanged |
| packet digest | `aeabf7c1bb…` | `aeabf7c1bb…` | identical |
| `cm4_budget`, `reduced` instrumentation | 152.3 FPS | 271.0 FPS | +78 % |
| `desktop` (24 threads) | 146.7 FPS | 269.2 FPS | +84 % |
| `legacy16` (`cm4_budget`) | 485.2 FPS | 488.3 FPS | none (no mapping) |
| `severe` (1 CPU / 256 MiB, 600 frames) | 150.6 FPS | 256.6 FPS | +70 % |

Every run: `completed`, limits `verified`, commit recorded in the record, 0 experiment containers left.

## 8. Existing parameters (small evaluation, not a sweep)

**Cost** (optimized image, `cm4_budget`, default threads, global translation, single runs):

| Variant | FPS | Total ms | Vision ms | Canny ms | DIS ms |
|---|---|---|---|---|---|
| default (320, ultrafast, 60/150) | 266.9 | 3.59 | 1.94 | 0.77 | 0.29 |
| width 160 | 333.9 | 2.86 | 1.27 | 0.32 | 0.08 |
| width 640 | 126.3 | 7.28 | 5.12 | 1.41 | 0.99 |
| DIS `fast` | 163.4 | 5.75 | 3.19 | 0.63 | 1.13 |
| DIS `medium` | 168.4 | 5.69 | 3.78 | 0.62 | 2.10 |
| Canny 30/90 | 246.6 | 3.82 | 1.95 | 0.63 | 0.29 |
| Canny 100/200 | 254.4 | 3.73 | 1.94 | 0.65 | 0.30 |

The Canny rows differ from the default by less than run noise in vision time. In the `fast` row classification also
read higher (1.64 ms), which is noise in a single run, not an effect of the preset.

**Behaviour** (host, 60 frames per scene, one OpenCV thread, against the default on the same synthetic frames):

| Variant | Static scene | Moving object | Global translation |
|---|---|---|---|
| width 160 | edge 0.011 → 0.023; no state change | motion 0.22 → 0.10 px; **2.2 %** of wire states and 21/60 packets differ | motion 0.99 → 0.41 px; no state change |
| width 640 | edge → 0.006; no state change | motion → 0.43 px; **6.9 %** of states, 44/60 packets differ | motion → 2.00 px; no state change |
| Canny 30/90 | no change | edge 0.0188 → 0.0189; 0.1 % of states, 2 packets | edge 0.383 → 0.388; no state change |
| Canny 100/200 | no change | edge → 0.0180; 0.7 % of states, 9 packets | edge → 0.367; no state change |
| DIS `fast` / `medium` | no change | motion 0.22 → 0.26 px; no state change | motion 0.99 → 1.05 / 1.00 px; no state change |

- Motion is measured in processed pixels, so the processing width rescales what the classifier sees (TD-28). Width is
  therefore a classification decision, not only a cost one.
- "Changed" means changed, not better or worse. These are synthetic scenes; no perceptual or clinical claim follows.

## 9. Compensation (existing methods only)

**Cost** (`cm4_budget`, default threads):

| Scene | `none` FPS | `homography_orb` FPS | Compensation ms |
|---|---|---|---|
| Static shapes | 344.4 | 139.0 | 4.01 |
| Moving object | 294.6 | 109.6 | 5.95 |
| Global translation | 266.9 | 78.0 | 8.80 |

**Quality** (host, 60 frames, ground truth from the synthetic scene definitions):

| Scene | Ground truth | Raw motion | Compensated motion | Observation |
|---|---|---|---|---|
| Static | no motion | 0.0 px | 0.0 px | correct, `ok` |
| Global translation | all motion is camera motion (1 px/frame processed); residual should be 0 | 0.99 px mean | **0.14 px** mean (0.09–0.20 per patch) | camera motion −86 % |
| Moving object | static background, one moving square | object patches up to 0.91 px, background about 0 | the two strongest object patches 0.36–0.39 px; background patches **1.3–3.1 px** | the object's motion is partly removed and **spurious background motion is added**: on a featureless background the homography fits the object |
| Rotation | | | | **not available**: no rotation scene in the synthetic source |
| Combined camera + object | | | | **not available**: no such synthetic scene |

- The example normalization uses `motion_raw_px`, so compensation changes no classification or packet: the packet
  digests are identical with and without it (TD-29).
- The default stays `none`, unchanged.

## 10. Validation and cleanup

| Suite | Result |
|---|---|
| `test_perf_phase5c.py` | 10 passed |
| Tactile (`test_tactile_*`, 4A–4A.6), vision (`test_vision*`), integration (`test_integration_phase4b*`, real packets through the native receiver), Phase 5B (`5b`, `5b1`, `5b3`) | 847 passed together |
| Output equivalence | §5, identical |
| Real constrained Docker | 14 matched + 27 evaluation runs, all `completed` and `verified` |
| Frontend | not run: no frontend change |
| Cleanup | 0 experiment containers after each batch |

Not repeated, as directed: the 34-run matrix, ARM64, TD-13 endurance, Mode A audits.

## 11. Limitations and debt

- Single runs outside §7. A few repeats only; no claim of statistical significance.
- Synthetic scenes only. The behavioural findings are about these scenes.
- DIS bit-nondeterminism (TD-30) limits end-to-end equality; equivalence is shown by feature replay.
- Remaining classification cost (about 1 ms/frame) is Phase 4A validation, kept on purpose. A future optimization
  would need validated-once construction paths, an architecture change that was deferred.
- TD-19 (normalization not timed separately) unchanged. New entries: TD-28 (motion units vs width), TD-29
  (compensation unused by the default normalization), TD-30 (DIS nondeterminism), TD-31 (Mode A threads).
- TD-25, TD-27, physical calibration, firmware and clinical validation are deferred. TD-13 stays closed. TD-26 is
  resolved by measurement (§6).

## 12. Reproduction

From the repository root, with Docker Desktop running and the image built from the commit under test:

```sh
docker build --target runtime -t medt-sim:5c-after --build-arg MEDT_SIM_COMMIT=$(git rev-parse --short HEAD) .

# baseline / matched case (repeat 3x, interleave with the image built from 07c8be5)
python scripts/medt_container.py embedded --image medt-sim:5c-after --profile cm4_budget \
  --mode throughput --scene global_translation --warmup-frames 30 --measure-frames 1500 --instrumentation full

# threading: --profile severe|reduced|cm4_budget, with --cv-threads 1|2|4 or omitted (default)
python scripts/medt_container.py embedded --image medt-sim:5c-after --profile severe \
  --mode throughput --scene global_translation --measure-frames 600 --cv-threads 2

# parameters / compensation
python scripts/medt_container.py embedded --image medt-sim:5c-after --profile cm4_budget --mode throughput \
  --measure-frames 1500 --process-width 160          # or --flow-preset fast|medium, --canny-low 30 --canny-high 90,
                                                      # --compensation homography_orb --scene translating_object|static_shapes

# output equivalence (host); keep outputs outside the repository
PYTHONPATH=backend python scripts/classification_equivalence.py capture <dir>/features.jsonl
PYTHONPATH=backend python scripts/classification_equivalence.py classify <dir>/features.jsonl <dir>/after.json
#   check out the baseline commit, run "classify" on the SAME features.jsonl, and compare the two JSON files
```

The measurements in this handoff were taken with a scratch driver that calls the same `perf.container.ContainerRun`
with these specifications (external sampling every 0.5 s instead of the launcher's default 1 s). Records stayed
outside the repository.

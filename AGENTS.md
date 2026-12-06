# Agent Guidance: MED-T System Integration Simulator

This guidance applies to every coding agent (Claude Code, Codex, others) working in this repository.

## Repository boundaries

- All development happens **in this repository**.
- The MED-T repository (`McMaster-MED-T/MEDT_SensorySubstitution`) is **read-only reference material**:
  - never modify it, branch it, fork it or push to it, with one exception approved by the project owner
    (2026-12-06): this repository's `main` is published, on the owner's explicit request only, as the branch
    `med-t-pipeline-simulator` of the MED-T repository. Never touch any other branch there, never push tags there,
    never merge into its `main`, and never copy MED-T code into this repository outside `vision/reference/`;
  - never add it as a submodule or a runtime dependency.
- Never push this repository automatically. Commit locally at coherent milestones only.
- **Commit messages must not include `Co-Authored-By` or any AI attribution trailers** (project-lead instruction).
- Preserve user changes. Inspect `git status` before starting.

## Evidence and labelling

- Claims about upstream behaviour must cite a file, line range and SHA (`docs/repository-audit.md`, `PROVENANCE.md`).
- Never invent firmware, protocol, hardware or performance behaviour. Mark unknowns as unknown and add them to the current handoff doc.
- Label every component as one of:
  - **production-derived**;
  - **production firmware (native build)**;
  - **compatibility adapter**;
  - **experimental**;
  - **simulator-specific**.
- Never present a reimplementation as firmware execution.
- Never fabricate measurements. Telemetry is measured on the host. The `cm4_1gb` profile is a label and never an estimate.

## Reusing production code (authorised by the project lead, 2026-11-29)

- Copies go only in `backend/medt_sim/vision/reference/` (or a future `reference/` sibling), each with:
  - an SPDX Apache-2.0 header;
  - the source path, branch, SHA and line range;
  - a list of modifications.
- When adding one, update `PROVENANCE.md` and `NOTICE`.
- Preserve function bodies. Turn module globals into keyword parameters with production defaults.
- Add a test to `backend/tests/test_reference_compat.py` that loads the original via `ast`, with explicit tolerances.
- Do not change the V1 wire protocol (ADR-0009). Protocol questions go to the handoff doc.
- Phase 3 adds two production-derived locations:
  - `backend/medt_sim/comms/v1.py` (encoder functions);
  - `backend/medt_sim/comms/native/vendored/` (the **unmodified** sketch, sha256-pinned in `PROVENANCE.json`). Never edit the sketch; the build refuses a changed file.

## Architecture invariants

- Grids: `6x4` (default) and `4x4` (legacy). `patch_id = row*cols + col` on the unmirrored, rotation-corrected processed image. Never truncate 24 patches to 16. Keep the camera grid, logical ids, physical placement and firmware channels separate (ADR-0008).
- Edge density and DIS stay **independent extractors** sharing one grayscale frame. Combined logic goes through `CombinedStrategy` (ADR-0010). Do not couple edge density to intensity or DIS to pattern.
- No finalised classification or tactile semantics until Phase 4 is approved.
- Phase 4A (`backend/medt_sim/tactile/`):
  - unavailable features stay `None` with a reason, never 0;
  - experimental mappings (4-bit, configurable off) and legacy mappings (nine firmware states, no off) stay separate types;
  - every result records its source identity and config ids, and synthetic input never carries a camera-frame identity;
  - the ERM model uses integer-µs virtual time;
  - (Phase 4A.2) a `TactileFrameResult` embeds its classifier, normalization and mapping snapshots, and every patch is re-derived on validation. Never build a result whose commands do not come from its mapping;
  - motor commands are applied via `apply_result` or `apply_wire_states` (equivalent);
  - every `ErmArray` operation must stay validate-then-execute with rollback;
  - (Phase 4A.3) a batch is actionable only if `experimental_wire_states()` succeeds, and a missing command is never an implicit off;
  - `apply_result` must stay a thin wrapper over export plus `apply_wire_states`;
  - `trace` is one transaction with a whole-operation `max_segments` budget, and `segments` counts committed work only;
  - contract models use `revalidate_instances="always"`;
  - (Phase 4A.4) motor parameters enter only through `_admit_params` (re-validated, owned, frozen) and every command through `_admit_drive`;
  - `ErmChannel` operations are transactions too. `ErmArray` calls only the channels' private `_advance`/`_command` inside its own transaction, never a public channel operation;
  - every successful operation leaves finite state (never clamp a non-finite value);
  - (Phase 4A.5/4A.6) behaviour-affecting flags are `ActualBool` and command-selecting integers are `ActualInt`: a `BeforeValidator` checks the raw input in every mode, so caller `strict=False` cannot override it; `model_validate_strings` is unsupported for these models (a string for such a field is always rejected); use these types for any new flag or selector, never plain `StrictBool`/`int`;
  - connect it to the comms runtime only through `IntegrationCoordinator` (Phase 4B).
- Phase 4B integration (`backend/medt_sim/integration.py`, ADR-0014, `docs/integrated-runtime.md`):
  - one integrated session coordinates one vision and one comms session through their accepted lifecycles; never add a weaker lifecycle or a second engine;
  - while `owns_resources()` is true, standalone state-changing routes return `409 integrated_session_active`; Stop reports success only when everything is retired;
  - (Phase 4B.1) every standalone state-changing API route runs through `integration.standalone(fn, ...)` / `route_vision_config`, so the ownership check and the mutation share the coordinator's operation gate with the integrated lifecycle. Never check ownership and then await a mutation outside the gate. Lock order: gate → coordinator lifecycle → engine/comms locks; observers never take the gate;
  - (Phase 4B.1) a failed integrated Start adopts the comms session it left in `start_failed` and retries it through comms Stop; never clear the integrated session while it owns anything;
  - (Phase 4B.1) motor admission also requires this session's provenance (`integrated_session_id`, `result_seq`, classifier and mapping ids) on the received packet;
  - motors are driven only from the receiver-applied log (`receiver_applied_since`), at `ceil(vt_applied_us)`, in order, with the receiver-decoded states and the pinned mapping. Never from classifier intent, `mixed`, host-inferred, unresolved, incomplete, dropped or rejected evidence. A missing command is never an implied off;
  - motor time is comms virtual time; label wall-clock and virtual measurements separately;
  - profile, classifier, mappings, unavailable policy, UART and motor parameters are pinned per session (restart to change); only normalization is live;
  - the experimental receiver nibble set is pinned to the mapping's wire states for integrated sessions only; never change the V1 frame format, CRC or COBS;
  - classifiers, mappings and motor parameters are examples and must stay labelled as such.
- Phase 5A performance laboratory (`backend/medt_sim/perf/`, `docs/performance-lab.md`):
  - experiments run on the REAL integrated session, started with `configure_and_start(..., owner)`. Never add a separate benchmark engine;
  - Phase 5A.1 ownership: the runner holds `acquire_experiment` ownership from queue admission until the last run has stopped AND restored the configuration (vision, standalone comms, integrated), then `release_experiment`. While held, every standalone and integrated mutation without the owner returns `409 experiment_active`. `stop(owner)` never releases it. Restore is verified; `config_restored` is true only on an exact match;
  - window membership is by PRODUCER timestamp and session id, assigned after Stop (`MEMBERSHIP_RULE`); never gate statistics on callback delivery time;
  - warm-up is never in the statistics; rates use the actual measured elapsed time; cancelled, failed or trajectory-incomplete runs (losses in ANY phase, `trajectory.lost_*`) are never `completed`;
  - per-run cancellation events; a Run during an acknowledged cancellation is refused. Cancel and terminal-result commitment are decided under the runner lock (5A.2): an acknowledged cancel is always stored as `cancelled`, a committed outcome is never acknowledged as cancelled. Packet-encode `offered` is by producer-timestamp membership, never a counter delta; Records store the `applied` configuration read back from the runtime; chronology is `order.started_ns`, never the id suffix;
  - live coordinator rolling statistics belong to one integrated session (reset on change, other sessions ignored, labelled historical when not current); `jpeg_encode` is timed only when encoding is performed;
  - unavailable metrics are `null` (count 0), never 0; percentiles are numpy linear (type 7); bounded reservoirs, series, store and queue;
  - wall-clock and comms virtual-time metrics stay separate; no end-to-end latency; `virtual_receiver` only for the native legacy profile (host observation window);
  - CPU is `% of one logical CPU` (plus equivalents and % of host). The backend process and native children are measured separately, and the browser is not measured;
  - every figure is a desktop measurement, never CM4. Results live in gitignored `results/` and are never committed; exports contain no frames, video content, tokens or user paths;
  - Laboratory experiments keep the 0.2 truncation cap (an accepted 5A contract) even though TD-13 is resolved (Phase 5B: bounded `FrameSources`); sustained truncation runs use the separate endurance workload (`perf/endurance.py`);
  - observation routes (`/api/perf/live`, `/api/experiments` GETs) never take the operation gate.
- Phase 5B containers and constrained experiments (`Dockerfile`, `compose.yaml`, `docs/docker.md`, `docs/container-profiles.md`, ADR-0015):
  - Docker control lives ONLY in the host-side launcher (`scripts/medt_container.py`, `perf/container.py`). Never mount the Docker socket into a container, never publish images. The simulator's only route to Docker is ADR-0017: `perf/launch.py` starts `medt_container.py embedded` as a child process from a validated `LaunchSpec` (no shell, no free-form Docker argument), only with `--allow-container-launch`, never inside a container; never add any other Docker or container route;
  - compose publishes on `127.0.0.1` only. `--container` (bind 0.0.0.0 in the container namespace) requires `MEDT_SIM_CONTAINER=1` plus a container marker. Never weaken the Host/Origin allow-lists or the token for container routing;
  - every constrained run verifies requested = `docker inspect` = kernel cgroup limits; refuse otherwise (`resource_limits_not_applied`). Swap is disabled with memory limits. CPU quota is not affinity; `os.cpu_count()` is never a limit; OpenCV threads are recorded and changed only explicitly (`cv_threads`);
  - outcome: the workload's own SAVED result decides first and is retrieved before classifying (Mode A: bounded wait for the lab's result after posting Cancel, then the lab's result file). A launcher cancel never turns a saved failure or completion into `cancelled` (Phase 5A rule); keep `workload_status` (inner) and `status` (outer) apart. `oom_killed` needs exit 137 + Docker OOM evidence + no result; an exit code alone is never OOM; containers are always removed, never auto-restarted;
  - (5B.1) one verification policy for EVERY kernel reading (controller start/end, the workload's `cgroup_start`/`cgroup_end`): any mismatch = `resource_limits_not_applied`; no usable reading = never `completed` (`incomplete`). Never display requested limits as effective: requested, Docker-configured and kernel-observed values stay separate;
  - (5B.1) Mode B real-time windows use the ACTUAL monotonic interval (cancel, input end, cap); `max_duration_s` bounds warm-up + measurement in both modes and reaching it is `incomplete`;
  - (5B.2) the cap is rechecked after every frame and before committing `completed`: work finishing past the deadline never meets the target; overshoot and teardown are recorded apart. Limits sampled DURING the run by the existing monitor (Docker config + stats memory ceiling, eviction-proof tally) join the verification policy: a mismatch at any sample is `resource_limits_not_applied` and a later restore never erases it; sampled evidence never verifies alone. Never compare memory usage with a limit;
  - (5B.3) Mode B outcomes come ONLY from `embedded.Events.select` (shared by both modes): loops record monotonic event times, the earliest decisive event wins (ties: success, deadline, cancel, input end), cancellation counts at its receipt time (never invented), failure always wins. Do not add outcome decisions in the loops;
  - keep process RSS, container cgroup memory (page cache included) and host/VM figures separate; windows by workload `MEDT_PHASE` markers in the daemon clock;
  - Mode B (`perf/embedded.py`) reuses `FeaturePipeline`, `classify_feature_frame`, `export_wire_states` and `v1`. Never re-implement Canny, DIS, classification or V1 there. Throughput mode processes every frame in order with SOURCE timestamps (never wall time); it is not live split-process integration;
  - `constraints.txt` pins the validated transitive set; container builds use it;
  - every figure is desktop/container measured; ARM64 here is emulated (compatibility only). Never CM4 performance.
- Phase 5C (`docs/phase-05c-handoff.md`): optimization and evaluation of the EXISTING pipeline only. `config_id()` and `command_for_wire_state()` are memoised per frozen instance (side table keyed by `id()`, weakref-guarded, never a pydantic private attribute, never shared across instances, errors never memoised). Any change to the classification path must show identical output with `scripts/classification_equivalence.py` (feature replay; DIS is not bit-reproducible, TD-30). Keep the OpenCV thread default (follows the quota); never more threads than the CPU quota; set it only at process/workload start. Defaults (compensation `none`, width 320, `ultrafast`, Canny 60/150) are unchanged; changing width rescales motion units (TD-28). The direct-Python unhashable-`int`-subclass behaviour of the memo is recorded as TD-32 (non-blocking).
- Proposed hardware (2026-12-04, `hardware-profiles.md` §4.3): ESP32-S3 + 2× PCA9685 (0x40/0x41) + 24 MOSFET ERM modules. It is a proposal, not a final electrical design. Phase 6A models the PCA9685 layer only (virtual registers + I²C, see below); never invent pins, motor currents, PWM frequency or supply values; keep any future channel map separate from the canonical patch ordering, and keep PWM carrier separate from vibration pattern timing.
- Phase 6A (`docs/phase-06a-handoff.md`, ADR-0016, `docs/hardware-configuration.md`, `docs/physical-deployment.md`): configurable hardware in `backend/medt_sim/hardware/`. Keep nominal module specs (official Raspberry Pi docs; no 1 GB CM5), requested budgets and actual/verified values apart; selecting a target never requires detecting it. `HardwareConfig` changes only at an idle boundary (`HardwareManager.activate`, 409 `hardware_busy` otherwise); OpenCV threads are applied there (TD-31 resolved) and recorded requested/applied. Docker limits come from `medt_container.py --hardware-config` and the unchanged 5B verification; a quota is never ARM speed. `PacketTransport` is the only way V1 bytes leave the process: connect never transmits, only an armed transport writes, endpoints are exclusively owned, bytes are verbatim, patch-count mismatches are refused (never resized), evidence stops at "written" (no acks exist; never infer received/accepted/applied for a physical receiver). Motor outputs need the explicit verified-shutdown acknowledgement to arm. Legacy state 0 is not off and there is no all-off packet. The virtual PCA9685 (`hardware/pca9685.py`) follows the NXP datasheet (prescale quantization, requested vs effective carrier, full-on/off with off precedence, no 4096 counter, OE, sleep); its effective duty drives the EXISTING ERM model; failed writes are never applied; `disable_outputs` is a labelled controller policy. `IntegrationConfig.output` defaults to `direct_erm`. No firmware edits, no flashing, no Docker/shell from the web app, no electrical values (current/power unavailable). Mocked/loopback serial tests are not physical tests; ARM64 tests do not prove ARMv6. Phase 6B not started.
- Phase 6A.1 (`docs/phase-06a1-handoff.md`): arming goes only through `transport.arm_admission` via `PacketTransport.arm` (every entry point: API, send-test, deploy incl. profile-only, serial bridge incl. `--replay`); a motor-capable physical output needs the acknowledgement exactly `True` (never coerce strings/ints/null), unknown capability fails closed, and the acknowledgement is never described as electrical verification. `HardwareManager.activate` must stay inside `IntegrationCoordinator.exclusive` (lock order gate -> manager lock -> coordinator lifecycle; never read the Laboratory runner's status under the gate). Experiments resolve profile/output from the activated hardware (`ExperimentRunner.resolve_hardware`, `profiles.integration_output`); records carry `applied_hardware`. The PCA9685 model applies writes/OE/resets as timed events and its transition stream drives the ERM model. Deploy results carry `deployment.{compute,transport,overall}`; the top-level status is the overall outcome.
- Phase 6A.2 (`docs/phase-06a2-handoff.md`): never classify a serial endpoint as non-physical because its address is a URL. `SerialSink` uses the allowlist `transport.SERIAL_URL_SCHEMES` (device path and `spy://` physical; `loop://`, `socket://` non-physical; all other handlers refused); `file:` targets naming a device are refused; the dry-run target cannot be armed (`deploy --target none --arm` is rejected); `written_packets` counts complete writes only (incomplete -> `short_writes`, transport failed). Phase 6A.3: `FileSink` admits regular files only through `admit_capture_path` (one absolute path for validation and open; lstat-only validation; symlinks, devices, pipes, sockets, directories and ambiguous validation errors refused; a new file only in an existing directory, created with O_CREAT|O_EXCL|O_NOFOLLOW) and `open_capture` (fstat of the opened descriptor must be the validated regular file before any byte is written).
- Phase 6B + 7 (`docs/phase-07-release-handoff.md`, `docs/release-0.9.0rc1.md`): release candidate 0.9.0rc1 under a feature freeze. Startup goes through `scripts/setup_windows.ps1`/`run_windows.ps1`, `scripts/setup_linux.sh`/`run_linux.sh` and `scripts/doctor.py` (installs only into `.venv`/`node_modules`, with `-c constraints.txt`). `examples/hardware/*.json` are examples: no serial port, nothing armed, no physical motor example (`test_release_examples.py`). Bench guides: `docs/raspberry-pi.md`, `docs/esp32.md`, `docs/bench-checklist.md`. Bump the version in `__init__.py`, `pyproject.toml` and `frontend/package.json` (+ lock) together.
- `None`/`null` means unavailable. Never substitute 0.
- Contracts: `backend/medt_sim/contracts.py` is authoritative. After changing it, run `python scripts/export_schemas.py` and `cd frontend && npm run gen:types`. Never hand-edit `generated.ts`.
- Runtime (ADR-0011): every Start, Restart and source switch is a new `Session` that owns its source, workers, slot, pipeline and accounting. Lifecycle operations take `Engine._lifecycle`. Workers must never take it and must only touch their own `Session`. Discontinuities use continuity generations, never one-frame markers. Nothing may block the asyncio loop: wrap engine calls in `asyncio.to_thread`.
- Accounting (ADR-0013): keep `captured == completed + superseded + discarded + failed + queued + in_flight` true under `Session.lock`. Rates must use one common window. Never present pipeline time as end-to-end latency.
- Frontend: render frame-bound views only from one `usePresentation` presentation (one `session:frame:revision` key).
- Publication (Phase 2.2/2.3): every asynchronous cache write (success AND error) goes through `_commit_guarded(gen, session, body)` under `_pub_lock`; only lifecycle invalidation may call the raw commit. Count publications only at the guarded commit. Lifecycle transitions must invalidate before returning. Stop must not return success while any session worker is alive.
- Security (ADR-0012): loopback-only; exact origin allow-list; every state-changing route requires `X-MEDT-Token`; never log the token; no CORS.
- Frontend: React for layout and controls; imperative Canvas (`src/visualization/draw.ts`) for images, vectors and heatmaps (ADR-0007). No per-pixel or per-vector React elements.
- No filesystem access beyond names in the media directory (one validation rule for listing and opening).
- The repository is **public** (verified 2026-11-29). Do not add non-public MED-T material.
- Edge density and DIS are not depth or distance. Don't label them as such.
- **Communications (Phase 3).**
  - `CommsEngine` sessions own the state source, UART, receiver and native subprocess. Stop escalates the subprocess shutdown and reports `retiring` truthfully. Comms publication is guarded by generation and session.
  - Keep virtual (`vt_*`) and host (`host_*`, `ipc_ms`) times separate.
  - Native rejection reasons are `host_inferred`. If the native host is missing, report it unavailable; never substitute a mock.
  - The 24-patch receiver is always labelled experimental.
  - Phase 3.1:
    - wire times are integer quanta (no float byte progress);
    - receivers only ever get bytes returned by `VirtualUart.advance` (arrived bytes);
    - continuous workers each own a cancellation token, and a retiring worker blocks re-activation;
    - (Phase 3.2) a worker never releases its own ownership: only `_reap` does, after `Thread.is_alive()` is False;
    - worker start is transactional (`start_failed`), and Stop is staged and never closes the native host while a worker is alive or a tick holds the tick lock;
    - (Phase 3.3) a session is cleared only when `host.released` (process exited by `poll()` and stdin/stdout/stderr verifiably closed); `close()` never raises and is retryable;
    - Off checks only the workers it captured and cancelled;
    - (Phase 3.5) `host.released` also requires both IPC reader threads (registered before `start()`, owned until `is_alive()` is False) to have terminated;
    - (Phase 3.6) native IPC requests carry `@<id>`; a reply is accepted only if it is a JSON object with the same id, the operation's `cmd` and exactly the `REPLY_SCHEMAS` fields; anything else fails the host closed (`NativeProtocolError`). Never resynchronise by discarding replies;
    - (Phase 3.7) every reply is also checked against the host's firmware model (`_FwModel`: clock, FIFO of byte arrivals, last confirmed outputs; see native-firmware-host.md §9), and numeric validation must be total (no `math.isfinite` on ints, no bool-as-number). The runtime commits receiver outcomes only after validation and never overwrites genuine transport stages on failure;
    - (Phase 3.8) RUN is checked against the exact integer clock (`t0 + 4000·ceil((h−t0)/4000)`, exact loop and event counts, setup baseline); the queue keeps byte values and replays the sketch's parser bookkeeping (decoded state changes only after a consumed complete-frame delimiter);
    - replies are read with a bound (`MAX_REPLY_CHARS`) in strict UTF-8, and any decoder exception fails closed. Confirmed state is immutable;
    - UART deliveries are accounted ONCE, right after `uart.advance` — never in a failure handler;
    - (Phase 3.9) a native reply is a frame only once its terminator is read (EOF never completes one), and an unexpected EOF fails the host and halts the session;
    - delivery events stay in the UART journal until the runtime commits them (cursor `accounted`) and acknowledges them. An accounting failure is reconciled once, then the session errors, and a known delivery is never `not_delivered`;
    - one terminal outcome per packet, with decoder events kept in `receiver_events`;
    - UART mutations happen only under the session lock, and returned records and output are deep copies;
    - (Phase 3.10) stdout keeps its actual terminators (`newline="\n"`): only LF or a complete CRLF ends a frame, and a lone CR is never a terminator. Never reintroduce universal-newline reads;
    - a session is promoted to `running` only in one session-lock section that re-checks host health. The EOF callback records `host_failure` in every state;
    - transport accounting is the immutable `TransportLedger`: prepare (pure), commit (one assignment), project (idempotent), acknowledge. Never add a separate progress flag or increment delivery counters elsewhere;
    - (Phase 3.11) a delivery committed in the `TransportLedger` takes precedence over its packet-record projection: never classify it `not_delivered` (use `_ledger_deliveries`);
    - (Phase 3.11) every native `failed` write and the promotion decision take `host.health_lock`; lock order `session.lock` -> `health_lock`; never acquire anything, do IO or invoke a callback under `health_lock`;
    - physical release is not retirement: a session with outstanding events stays current in `unreconciled` (Start refused, Stop retries);
    - enqueue = sequence allocation + UART enqueue + record/counters in one `s.lock` section, rolled back on failure. The stage only moves forward (`_raise_stage`), and decoder events carry frame `sources`;
    - (Phase 3.4) `CommsEngine.start()` publishes the provisional session (`starting`) before acquiring anything, and native startup is `launch()` + `handshake()`, which never clean up themselves;
    - a failed start is rolled back with `close()` + `released`, and anything unreleased stays owned in `start_failed` (Start refused, Stop retries). Never drop a session whose host is not `released`;
    - the packet inspector renders a record only when its `(session_id, packet_seq)` matches, with dimensions taken from the packet.

## Workflow

- Work phase by phase as set out in `docs/development-roadmap.md`. Do not start the next phase until the current one is reviewed.
- End each phase with `docs/phase-NN-handoff.md`, covering commands, real test results, measurements, deviations and open questions.
- Tests:
  - backend: `PYTHONPATH=backend .venv/Scripts/python -m pytest`;
  - frontend: `cd frontend && npm run typecheck && npm test && npm run build && npx playwright test`.
  - native firmware host (once, needs g++): `.venv/Scripts/python scripts/build_native.py`.
  - Linux container suite: `docker build --target test -t medt-sim:test . && docker run --rm --network none medt-sim:test`.
- Platform: Windows first (PowerShell / Git Bash). Keep WSL2 and Linux working. No absolute paths.

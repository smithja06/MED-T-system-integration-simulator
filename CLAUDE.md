# CLAUDE.md

Follow `AGENTS.md`. It is the shared guidance for all agents in this repository. Key points:

- The MED-T repository is read-only reference. All work happens here. Never push.
- **No `Co-Authored-By` or AI attribution trailers in commit messages.**
- Production-derived code goes only in `backend/medt_sim/vision/reference/`, with headers, a `PROVENANCE.md` entry and reference-compat tests.
- Edge density and DIS are independent extractors. Combined logic goes through `CombinedStrategy`. No classification before Phase 4.
- Never fabricate measurements. The CM4 profile is a label only.
- Sessions own resources (ADR-0011); state-changing API calls need the control token (ADR-0012); keep the accounting invariant (ADR-0013).
- The repository is public. Do not add non-public MED-T material.
- Communications (Phase 3):
  - comms sessions own the native firmware subprocess;
  - the vendored sketch is never edited;
  - native rejection reasons are host-inferred;
  - the 24-patch receiver is experimental.
- Phase 4A tactile components live in `backend/medt_sim/tactile/` (see `docs/tactile-components.md`). They reach the comms runtime only through the Phase 4B coordinator, and all presets are examples.
- Phase 5A performance laboratory lives in `backend/medt_sim/perf/` (`docs/performance-lab.md`). Experiments run on the real integrated session; the runner holds experiment ownership from admission through the last run's verified configuration restore (Phase 5A.1, `docs/phase-05a1-handoff.md`). Desktop measurements only, never CM4. Results stay in gitignored `results/`.
- The proposed ESP32-S3 + 2× PCA9685 + 24 MOSFET ERM architecture is recorded in `docs/hardware-profiles.md` §4.3. It is documentation only: not simulated, not final.
- Phase 5B (containers, constrained experiments) is implemented (ADR-0015, `docs/docker.md`, `docs/container-profiles.md`):
  - Docker is controlled only by the host-side `scripts/medt_container.py`: no socket in containers, no launch API, no published images, loopback publishing only;
  - constrained runs must verify their limits (requested = docker = kernel);
  - Mode B (`perf/embedded.py`) reuses the production pipeline and is not live split-process integration;
  - TD-13 is resolved (bounded `FrameSources`);
  - Phase 5B.1: the saved workload result is authoritative through cancellation; one limit-verification policy for every reading; real-time windows use the actual interval;
  - Phase 5B.3: Mode B outcomes come only from the shared terminal-outcome policy (`embedded.Events`), ordered by monotonic event times;
  - Phase 5B.2: the duration cap is enforced at completion; limits sampled during the run can invalidate a run (sampled, so a change entirely between samples is undetectable);
  - container and ARM64 (emulated) figures are never CM4 performance.
- Phase 5C (`docs/phase-05c-handoff.md`) optimized the existing pipeline only (memoised identities; output proven identical with `scripts/classification_equivalence.py`). Keep the OpenCV thread default, never above the CPU quota. Defaults unchanged.
- Phase 6A (`docs/phase-06a-handoff.md`, ADR-0016) lives in `backend/medt_sim/hardware/` (`docs/hardware-configuration.md`, `docs/physical-deployment.md`):
  - nominal specs, requested budgets and actual/verified values stay apart; configurations change only at an idle boundary (OpenCV threads applied there, TD-31 resolved);
  - `PacketTransport` is the only exit for V1 bytes: connect never sends, only armed transports write, bytes are verbatim, patch-count mismatches are refused, evidence stops at "written" (no acks);
  - motor outputs need the verified-shutdown acknowledgement; legacy state 0 is not off; no all-off packet;
  - the PCA9685 is a register-level model driving the existing ERM model; `output` defaults to `direct_erm`;
  - no firmware edits, no flashing, no Docker/shell from the web app, no electrical values; loopback serial tests are not physical tests; ARM64 does not prove ARMv6. Phase 6B not started.
- Phase 4B integration lives in `backend/medt_sim/integration.py` (ADR-0014, `docs/integrated-runtime.md`). Motors are driven only by receiver-applied commands; standalone control is refused while an integrated session owns the engines.
- Start with the latest handoff (currently `docs/phase-06a-handoff.md`, then `docs/phase-05c-handoff.md`, then `docs/phase-05b3-handoff.md`, then `docs/phase-05b2-handoff.md`, then `docs/phase-05b1-handoff.md`, then `docs/phase-05b-handoff.md`, then `docs/phase-05a-closure-handoff.md`, then `docs/phase-05a2-handoff.md`, then `docs/phase-05a1-handoff.md`, then `docs/phase-05a-handoff.md`, then `docs/phase-04b1-handoff.md` and `docs/phase-04b-handoff.md`, then `docs/phase-04a-handoff.md` and `docs/phase-03.4-handoff.md`, then the 3.3, 3.2, 3.1 and 3.0 handoffs), then `docs/setup.md`. Known debt: `docs/technical-debt.md`.

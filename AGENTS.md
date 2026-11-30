# Agent Guidance: MED-T System Integration Simulator

This guidance applies to every coding agent (Claude Code, Codex, others) working in this repository.

## Repository boundaries

- All development happens **in this repository**.
- The MED-T repository (`McMaster-MED-T/MEDT_SensorySubstitution`, reference branch `Full-Pipeline-LED-Array`) is **read-only reference material**:
  - never modify it, branch it, fork it or push to it;
  - never add it as a submodule or a runtime dependency.
- Never push this repository automatically. Commit locally only when asked or at an agreed phase checkpoint.
- **Commit messages must not include `Co-Authored-By` trailers** (project-lead instruction).

## Evidence rules

- Claims about upstream behaviour must cite a file, line range and SHA. See `docs/repository-audit.md`.
- Never invent firmware, protocol or hardware behaviour. Mark unknowns as unknown (`[unk]`) and add them to `docs/phase-01-handoff.md` §3.
- Never present a reimplementation as production firmware execution. Label every component as one of:
  - **production-derived**;
  - **production firmware (native build)**;
  - **compatibility adapter**;
  - **simulator-specific**.

## Reusing production code

- Vendor functions with a provenance header: source path, branch, SHA, line range, Apache-2.0 notice, and a list of modifications.
- Preserve function bodies. Turn module globals into parameters whose defaults are the production values.
- Add a compatibility test against the original, skipped when `MEDT_REFERENCE_ROOT` is unset.
- Do not change the wire protocol. Protocol questions go to the handoff doc.

## Architecture invariants

- Canonical grid: 6×4, `p = r*4 + c`, unmirrored (ADR-0006). Physical channel maps are separate.
- Contracts: Pydantic models in `simulator/contracts/` are authoritative (`docs/system-contracts.md`).
- `simulator.cv`, `protocol`, `transport`, `firmware` and `output` must not import `server` or `runtime`.
- Runtime: latest-value slots, monotonic ns time, bounded buffers, a single stop event (ADR-0004).
- Performance numbers always carry a `measurement_class`. Never call desktop numbers CM4 numbers.
- Edge density and DIS are not depth or distance. Don't label them as such.

## Workflow

- Work phase by phase as set out in `docs/development-roadmap.md`. Don't start a phase until the previous one is reviewed.
- End each phase by updating its handoff doc (`docs/phase-NN-handoff.md`) with the commands run, test results and open questions.
- Tests: `pytest` from the repository root. Native firmware tests run through pytest.
- Platform: Windows first (PowerShell / Git Bash). Keep WSL2/Linux working. Use no absolute paths.

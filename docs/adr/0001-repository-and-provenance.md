# ADR-0001: Self-contained repository with pinned, vendored production code

**Status:** Proposed (Phase 1).

**Context.**
- The simulator is developed in a personal repository and integrated into MED-T later, by hand.
- The rules for this project forbid submodules and external dependencies.
- Production CV scripts can't be imported: they run on import.

**Decision.**
- Vendor only the needed production functions and firmware sketches, each with a provenance header (path, branch, SHA, lines, Apache-2.0).
- Pin the reference SHA in `simulator/PROVENANCE.md`.
- `tools/check_provenance.py` reports drift against a reference checkout (`MEDT_REFERENCE_ROOT`).
- Compatibility tests compare vendored functions with `ast`-extracted originals, and are skipped when the reference is absent.

**Consequences.**
- The simulator runs standalone.
- Drift is detected, not prevented.
- At integration time, vendored copies can be replaced by in-repo imports once upstream refactors its scripts into modules.

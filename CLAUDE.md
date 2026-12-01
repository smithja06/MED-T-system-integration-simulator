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
- Start with the latest handoff (currently `docs/phase-03.2-handoff.md`, then `docs/phase-03.1-handoff.md` and `docs/phase-03-handoff.md`), then `docs/setup.md`. Known debt: `docs/technical-debt.md`.

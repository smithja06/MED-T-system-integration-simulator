# CLAUDE.md

Follow `AGENTS.md`. It is the shared guidance for all agents in this repository. Key points:

- The MED-T repository is read-only reference. All work happens here. Never push.
- **No `Co-Authored-By` or AI attribution trailers in commit messages.**
- Production-derived code goes only in `backend/medt_sim/vision/reference/`, with headers, a `PROVENANCE.md` entry and reference-compat tests.
- Edge density and DIS are independent extractors. Combined logic goes through `CombinedStrategy`. No classification before Phase 4.
- Never fabricate measurements. The CM4 profile is a label only.
- Start with the latest `docs/phase-NN-handoff.md` (currently `docs/phase-02-handoff.md`), then `docs/setup.md`.

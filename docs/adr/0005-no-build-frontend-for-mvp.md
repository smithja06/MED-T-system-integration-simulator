# ADR-0005: Static ES-module + Canvas frontend for the MVP; defer React/Vite

**Status:** Superseded by ADR-0007 (2026-11-29, Phase 1.1).

**Context.**
- The demo is in 2 days, with about 6 h of supervision.
- Subteams need easy installation.
- The UI is mostly canvases and a few controls.

**Decision.**
- Serve plain HTML, CSS and ES modules from FastAPI, with no Node build step.
- Types are documented with JSDoc and validated against exported JSON Schema at runtime in dev mode.

**Consequences.**
- Fastest path, with zero frontend toolchain.
- Migrate to Vite + React + TS in Phase 7 if the number of workspaces makes the vanilla approach unwieldy. Contracts already come from the JSON Schema, so migration doesn't change data shapes.

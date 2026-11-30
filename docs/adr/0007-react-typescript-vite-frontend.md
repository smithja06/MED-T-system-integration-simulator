# ADR-0007: React + TypeScript + Vite frontend, with imperative Canvas rendering

**Status:** Accepted (Phase 1.1, 2026-11-29). Supersedes ADR-0005.

**Context.**
- The project lead requires a maintainable, multi-workspace engineering UI that several subteams will use.
- Node 24 is available on the development machine.

**Decision.**
- React 19 + TypeScript (strict) + Vite.
- React owns layout, settings, controls and component structure.
- All high-frequency imagery, flow vectors, heatmaps, grid overlays and hit-testing are drawn imperatively on `<canvas>` (`src/visualization/draw.ts`). No per-pixel, per-vector or per-patch React elements in the views; the patch *table* is ordinary React because it is small.
- Types for backend data are **generated** from the Pydantic JSON Schema (`scripts/export_schemas.py`, then `npm run gen:types`). A backend test fails when they drift.
- In production the backend serves `frontend/dist`. In development, Vite proxies `/api` and `/ws` to `127.0.0.1:8765`.
- No UI framework, state library, Three.js or charting library.

**Consequences.**
- Subteams need Node only to *build* the frontend. Running the simulator needs only Python once `dist` is built.
- Tests use Vitest (jsdom) and Playwright (real browser, real backend).

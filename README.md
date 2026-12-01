# MED-T System Integration Simulator

A local-first, browser-based engineering simulator for McMaster MED-T's Sensory Substitution project. It runs the actual MED-T processing algorithms and stands in for hardware that isn't available yet.

![Live workspace](docs/images/phase2-live-workspace.jpg)

## Status: Phase 2.3 (publication error-path fix), awaiting targeted re-verification

| Area | State |
|---|---|
| Synthetic, video and webcam input | implemented |
| Shared preprocessing (aspect-preserving, explicit orientation) | implemented |
| Edge density (Canny), production-derived from MED-T `main` | implemented, reference-tested |
| DIS optical flow, production-derived from MED-T `DIS.py` | implemented, reference-tested |
| ORB + RANSAC homography ego-motion compensation | implemented, **experimental**, optional |
| 6×4 (default) and 4×4 (legacy) processing grids | implemented |
| Session-scoped threaded engine, common-window telemetry, disjoint frame accounting | implemented (Phase 2.1) |
| Localhost security: origin allow-list, per-process control token, loopback-only | implemented (Phase 2.1) |
| FastAPI + WebSocket, React/TypeScript/Vite Live workspace | implemented |
| Combined edge + DIS pipeline | **pending from the team**; extension point ready |
| Classification, V1 packets, UART, firmware, ERM output | deferred (Phases 3-4) |

## Quick start (Windows)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
powershell -ExecutionPolicy Bypass -File scripts\run_windows.ps1
```

Then open http://127.0.0.1:8765. Repository visibility: **public** (see [PROVENANCE.md](PROVENANCE.md)). Full instructions, including Linux/WSL, tests and media, are in [docs/setup.md](docs/setup.md).

## Documentation

| | |
|---|---|
| Start here | [Phase 2.3 handoff](docs/phase-02.3-handoff.md) · [Phase 2.2 handoff](docs/phase-02.2-handoff.md) · [Phase 2.2 acceptance](docs/phase-02.2-acceptance-criteria.md) |
| Phase 2.1 | [Phase 2.1 handoff](docs/phase-02.1-handoff.md) · [Review remediation](docs/phase-02-review-remediation.md) · [Phase 2.1 acceptance](docs/phase-02.1-acceptance-criteria.md) · [Setup](docs/setup.md) |
| Phase 2 | [Phase 2 handoff](docs/phase-02-handoff.md) · [Phase 2 acceptance](docs/phase-02-acceptance-criteria.md) |
| Architecture | [Architecture](docs/architecture.md) · [System contracts](docs/system-contracts.md) · [ADRs](docs/adr/) · [Combined-pipeline integration](docs/combined-pipeline-integration.md) |
| Evidence | [Repository audit](docs/repository-audit.md) · [Binary protocol](docs/binary-protocol.md) · [Provenance](PROVENANCE.md) |
| Planning | [Roadmap](docs/development-roadmap.md) · [MVP acceptance](docs/mvp-acceptance-criteria.md) · [Risks](docs/risk-register.md) · [Hardware profiles](docs/hardware-profiles.md) · [Limitations](docs/simulation-limitations.md) |
| History | [Phase 1 handoff](docs/phase-01-handoff.md) · [Phase 1 protocol spike](spikes/phase1-protocol-verification/README.md) |

Agent guidance: [AGENTS.md](AGENTS.md).

## Licence

Apache License 2.0 ([LICENSE](LICENSE)), the same licence as the MED-T repository.

Code derived from McMaster-MED-T/MEDT_SensorySubstitution keeps its upstream attribution: see [NOTICE](NOTICE) and [PROVENANCE.md](PROVENANCE.md).

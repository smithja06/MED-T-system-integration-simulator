# Developer guide

Release 0.10.0rc1. Rules for contributors (human or agent) are in [AGENTS.md](../AGENTS.md); read it first.

## Layout

| Path | What |
|---|---|
| `backend/medt_sim/vision/` | preprocessing, edge density, DIS optical flow, `CombinedStrategy`; `reference/` holds the production-derived copies (headers + `PROVENANCE.md` + reference-compat tests) |
| `backend/medt_sim/comms/` | V1 encoder (production-derived), virtual UART, receivers, native firmware host (`native/vendored/` sketch is hash-pinned and never edited) |
| `backend/medt_sim/tactile/` | ERM and mapping models (examples) |
| `backend/medt_sim/integration.py` | integrated coordinator (ADR-0014) |
| `backend/medt_sim/perf/` | experiment runner, statistics, container launcher internals, embedded workload (Mode B) |
| `backend/medt_sim/hardware/` | hardware configurations, PCA9685 model, transport, preflight, deploy, bridge (ADR-0016) |
| `backend/medt_sim/api.py`, `contracts.py` | FastAPI app and pydantic contracts (exported to `frontend/src/contracts/`) |
| `frontend/src/` | React + TypeScript workspaces; `frontend/e2e/` Playwright tests |
| `scripts/` | setup/run, `doctor.py`, `build_native.py`, `medt_container.py` (the only Docker entry point), benchmarks, `repro_*` evidence scripts |
| `examples/hardware/` | example configurations (validated by `backend/tests/test_release_examples.py`) |
| `docs/` | guides, ADRs, phase handoffs, technical debt |

## Environment

```sh
powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1 -Dev   # or: sh scripts/setup_linux.sh --dev
python scripts/doctor.py
```

Dependencies: `requirements.txt` (direct runtime pins), `requirements-dev.txt` (+ pytest), `constraints.txt` (the full
transitive set validated on the Windows host; used by setup and the container build), `requirements-pi.txt`
(minimum versions for the headless Pi runner), `frontend/package-lock.json` (`npm ci`).

## Tests

```sh
PYTHONPATH=backend .venv/Scripts/python -m pytest -q                # backend (Linux: .venv/bin/python)
cd frontend && npm run typecheck && npm test && npm run build       # tsc, Vitest, production build
cd frontend && npx playwright test                                  # Chromium; starts its own backend on :8799
```

- Linux backend run in the test image (needs the native host at `/app/build/native/medt_fw_host`):
  `docker build --target test -t medt-sim:test .` then
  `docker run --rm -v "$PWD/backend:/app/backend" medt-sim:test` (runs the suite against the working-tree backend).
- Optional suites: reference compatibility (`MEDT_REFERENCE_ROOT`, `MEDT_REFERENCE_MAIN_ROOT`), webcam
  (`MEDT_SIM_TEST_WEBCAM=1`), media-dependent tests (a video in `media/`).
- **Never run the backend suite at the same time as builds, Playwright or benchmarks.** A few timing tests are
  performance-sensitive and will flake under load.
- Do not weaken assertions to make a run pass; classify a failure as a defect, a known deferral or environment
  instability.

## Changing things

- **Contracts:** after editing `contracts.py` run `python scripts/export_schemas.py` and `cd frontend && npm run gen:types`
  (`test_contracts.py` fails otherwise).
- **Production behaviour is frozen** for this release: no changes to algorithms, classifier meanings, packet structure
  or receiver semantics. V1, CRC, COBS and UART semantics are fixed (ADR-0009).
- **Physical output** goes only through `PacketTransport` and `transport.arm_admission`; capture files only through
  `admit_capture_path`/`open_capture`. Read `docs/hardware-configuration.md` §8 and §11 before touching transport code.
- **Version:** `backend/medt_sim/__init__.py`, `pyproject.toml`, `frontend/package.json` (+ lock) together
  (`test_release_examples.py` checks the Python/npm pair).
- **Commits:** small and local; no `Co-Authored-By` or AI attribution trailers; never push automatically.
- Never commit `media/`, `results/`, `build/`, `frontend/dist/`, credentials or recordings (all gitignored; the Docker
  build context is an allow-list, `.dockerignore`).

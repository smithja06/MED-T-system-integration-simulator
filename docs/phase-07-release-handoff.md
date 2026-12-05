# Phase 6B + 7 handoff: final software release candidate 0.9.0rc1

**Status:** implemented and validated by the implementer on 2026-12-05, for an independent operational release review.

- **Not independently approved.** Not tagged, not published, not pushed.
- **Nothing ran on physical hardware.** This is an engineering development and testing platform, **not a clinical
  or medical device**.
- Feature freeze: no change to algorithms, classifier meanings, packet structure, receiver semantics, the Phase 6A
  transport boundaries or any accepted runtime behaviour.

Base: `d808114` (Phase 6A approved). Manifest: [release-0.9.0rc1.md](release-0.9.0rc1.md).

## 1. Checkpoints

| Commit | Content |
|---|---|
| `92eef76` | version 0.9.0rc1; `setup_windows.ps1` native-build fix and constraints; `run_windows.ps1` `-HardwareConfig`; `setup_linux.sh` / `run_linux.sh`; `scripts/doctor.py`; `.sh` always LF; Docker test stage carries the examples |
| `99c39f5` | ten example hardware configurations + `test_release_examples.py` |
| `933c6a4` | `setup_linux.sh` exits 1 when the installation check fails (found in validation) |
| this commit | README, setup, Pi / ESP32 guides, bench checklist, developer guide, release manifest, this handoff, TD-39/40 |

## 2. Fixes (material blockers only)

| Problem | Evidence | Fix |
|---|---|---|
| `setup_windows.ps1` failed at its last step whenever `g++` was installed: the path `scripts\build_native.py` contained a literal backspace byte (0x08 replaced `\b`) since `bbe44a8`, so the native host was never built by setup | byte dump of the line; present in `bbe44a8` and `d808114` | correct path built with `Join-Path`; clean-clone setup now ends with `built build\native\medt_fw_host.exe` |
| Native setup installed without `constraints.txt`, so transitive packages could differ from the validated set (the container build already used it) | setup script | both setup scripts install with `-c constraints.txt` |
| `setup_linux.sh` printed "Setup complete" after the check reported required items missing | Debian container without npm | exits 1 with a clear message |

No runtime code changed. No Phase 6A boundary was touched.

## 3. Capabilities in this release

Everything accepted through Phase 6A: synthetic/video/webcam input; production-derived edge density and DIS;
combined strategies; classification; V1 encoding; virtual UART with faults; native legacy16 firmware host; the
experimental24 virtual receiver; ERM and dual-PCA9685 models; the integrated runtime; the Performance Laboratory;
Docker Mode A/B with verified limits; hardware configuration with requested/applied/verified values; the physical
transport, preflight, headless deployment runner and bridges.

New: startup scripts for Windows and Linux, `doctor.py`, ten example configurations, the Pi / ESP32 guides, the bench
checklist (stages A–G), the developer guide and a README entry point.

Execution paths: A native Windows (`setup_windows.ps1` / `run_windows.ps1`), B Docker (`docker compose`), C Linux
(`setup_linux.sh` / `run_linux.sh`), D headless Raspberry Pi (`requirements-pi.txt` + `preflight` / `deploy`).

## 4. Validation (implementer, 2026-12-05)

Isolated checkout: `git clone` of `99c39f5` into a scratch directory. No media, results or builds were present.

| Area | Result |
|---|---|
| Native Windows setup (`-Dev`) | venv, constrained install, `npm ci`, build, Playwright Chromium, native host built; exit 0 |
| `doctor.py` | all checks OK on the clone |
| Backend + UI | `GET /` served the UI; `/api/health` reported 0.9.0rc1; started with `--hardware-config examples/hardware/02_legacy16_led_virtual.json` |
| Integrated synthetic session (native legacy16) | 97 generated, 97 accepted, 97 applied, 0 rejected |
| Configuration | save and reload of example 07 via the API; activation → experimental24 + `dual_pca9685`; integrated run shows the PCA9685 model (prescale, effective carrier, controllers) |
| Experiments | contradicting profile refused (422); two runs completed with `hardware.config_id 1e0389b79da212a1`; cancelled run recorded `cancelled`; compare, CSV (2 rows) and JSON export OK |
| Clean stop | Ctrl+Break → "Application shutdown complete"; no child process alive, port closed |
| Backend suite, Windows (clone) | 1784 collected, exit 0; skips are the optional reference/webcam suites |
| Backend suite, Linux (test image from the clone) | **1773 passed, 11 skipped** (reference roots and webcam not set) |
| Frontend (clone) | `tsc` clean; Vitest **86/86**; production build; Playwright Chromium **34/34** (includes hardware save/reload) |
| Docker runtime image `medt-sim:rc1` | built from the clone (`MEDT_SIM_COMMIT=99c39f5`) |
| `docker compose up` (port 8782) | published `127.0.0.1:8782` only; user `medt`, read-only root, all capabilities dropped, not privileged; integrated session 102/102 applied; token-less control 403; `compose down` removed container and network |
| Constrained Mode A, example 03 (CM4 1 GB) | completed; verified cpu 4 = 4 = 4, memory 805306368 ×3, swap 0 |
| Constrained Mode A, example 06 (Pi Zero budget) | completed; verified cpu 1, memory 402653184, swap 0; legacy16; 1 OpenCV thread |
| Linux (fresh `python:3.14.2-slim-trixie`, `git archive`) | `setup_linux.sh` built the native host with g++ 14.2 (no npm: reported); `run_linux.sh` integrated session native legacy16 80/80 applied; SIGINT → exit 0, shutdown complete |
| Headless runner on Linux | preflight `--smoke` OK (DIS present); `--target none` completed (transport "not_required"); `none --arm` exit 2; capture `file:` 100 packets / 1500 bytes / 0 short writes = file size; desktop replay of a capture: 3 accepted, 0 rejected |
| Pseudo-terminal serial (example 10, LED) | 100 packets / 1500 bytes written; 1500 bytes and 100 frames received, identical count; experimental24 `--arm` without the acknowledgement refused (exit 2) |
| Hygiene | 310 tracked files; no media, results, builds, binaries or secrets; vendored sketch unmodified (hash-pinned) |

No failure was classified as a defect beyond §2; no assertion was weakened. Physical claims: none.

## 5. Limitations and outstanding physical validation

- Nothing on a Pi, ESP32, LED or motor (TD-33). The first bench session is the first physical test: follow
  [bench-checklist.md](bench-checklist.md).
- ARMv6 (original Zero) unverified (TD-34); the reduced replay path is documented and labelled.
- No 24-patch firmware (TD-35); the legacy sketch's pin map is for a classic ESP32, not an ESP32-S3.
- No electrical model (TD-37); the shutdown acknowledgement is a user statement.
- Environments not validated and dependency locking: TD-39, TD-40.
- All other open items in [technical-debt.md](technical-debt.md) are accepted as before.

## 6. Bench next steps

1. Desktop: `python scripts/doctor.py`, then stage B of the checklist.
2. ESP32 with LEDs only: `list-ports`, `send-test` unarmed, then armed (stage C).
3. Pi: identify the model (raspberry-pi.md §1), install, `preflight --smoke --json` (stage D), compute-only (E).
4. Hybrid or replay (F), then Pi → ESP32 LEDs (G). Motors are out of scope for this release's bench plan.
5. Record every result with its label (physical device / constrained container / ARM64 emulated / modelled /
   replay) and open TD entries for anything surprising.

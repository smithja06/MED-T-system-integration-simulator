# Docker: Linux container, constrained experiments and ARM64 (Phase 5B)

The container is a **local engineering environment**. Images are built locally and never published. Every figure a
container produces is a desktop/container measurement: **not** physical Raspberry Pi CM4 performance.

## 1. Verified environment (2026-12-04)

| Item | Value |
|---|---|
| Docker Desktop | 4.101.0 (per-user install). It was not running at the start of Phase 5B and was started; no settings were changed |
| Docker Engine | 29.10.1, API 1.57, `linux/amd64` |
| Compose / Buildx | Compose v5.8.1, Buildx v0.39.0 (BuildKit v0.35.1) |
| Backend | WSL2: kernel `6.18.58.1-microsoft-standard-WSL2`, context `desktop-linux` (`npipe:////./pipe/dockerDesktopLinuxEngine`) |
| Docker VM | 24 CPUs, 15.18 GiB memory (no `.wslconfig`: the WSL2 defaults apply) |
| Cgroups | v2, driver `cgroupfs`, private cgroup namespace per container |
| Runtime limits | CPU CFS quota, cpuset, memory limit, swap limit and pids limit all supported (`docker info`) |
| ARM64 | `linux/arm64` listed by Buildx; `alpine` and the simulator image run as `aarch64` through Docker Desktop's built-in QEMU binfmt emulation (no host change was needed) |
| Host | Windows 11 Pro, AMD Ryzen AI 9 HX 370 (12 cores / 24 threads), 15.2 GiB |

Re-check with `python scripts/medt_container.py env` (JSON: Docker, VM and host context).

## 2. Build

```powershell
# from the repository root (the build context is an allow-list: .dockerignore)
docker build --target runtime -t medt-sim:local --build-arg MEDT_SIM_COMMIT=$(git rev-parse --short HEAD) .
# validation image (runtime + tests + pytest; not the runtime image)
docker build --target test -t medt-sim:test .
# ARM64 (emulated on x86-64 hosts)
docker buildx build --platform linux/arm64 --target runtime -t medt-sim:local-arm64 --load .
```

Stages (`Dockerfile`):

| Stage | Base | Produces |
|---|---|---|
| `frontend` | `node:24.13.0-trixie-slim` on the BUILD platform (assets are architecture-independent) | `npm ci` + `tsc -b && vite build` → `frontend/dist` |
| `native` | `python:3.14.2-slim-trixie` + `g++` (target architecture) | `scripts/build_native.py`: the UNMODIFIED vendored sketch (SHA-256 checked, build refused otherwise) + host harness → `build/native/medt_fw_host` (Debian g++ 14.2) |
| `runtime` | `python:3.14.2-slim-trixie` | pinned `requirements.txt` with `constraints.txt`, the app source, the native host and frontend assets; user `medt` (uid 10001); `MEDT_SIM_CONTAINER=1` |
| `test` | `runtime` | + `requirements-dev.txt`, `backend/tests`, `frontend/src/contracts`, `scripts` |

`constraints.txt` pins the full transitive set validated on the Windows host. It exists because an unpinned
resolution in the container picked `opentelemetry-api` 1.46.0, which broke FastAPI request handling (found by running
the test suite inside the container). The image contains no media, results, credentials, Windows binaries, caches or
reference checkouts.

Base images are the exact Python (3.14.2) and Node (24.13.0) versions validated on the host.

## 3. Run the complete simulator

```powershell
docker compose build
docker compose up            # http://127.0.0.1:8765  (MEDT_SIM_PORT=9000 to publish another loopback port)
docker compose down
```

- **Loopback only.** `compose.yaml` publishes `127.0.0.1:${MEDT_SIM_PORT:-8765}:8765`. Inside its own network
  namespace the server binds `0.0.0.0` (`python -m medt_sim --container`); that flag is refused unless
  `MEDT_SIM_CONTAINER=1` is set AND a container marker (`/.dockerenv`) exists. Outside a container, non-loopback
  binding is still refused.
- **Security boundaries unchanged.** The Host allow-list (`127.0.0.1`, `localhost`), the exact Origin allow-list
  (the published port's origins are passed in `MEDT_SIM_DEV_ORIGINS`) and the control token are the same as on
  Windows. A request naming any other host gets 400 even if a port were published more widely.
- **Least privilege.** Non-root user, read-only root filesystem, `/tmp` tmpfs, all capabilities dropped,
  `no-new-privileges`, pids limit, `init`. No Docker socket, no privileged mode, no host networking.
- **Data.** `./media` → `/data/media` **read-only** (private recordings are mounted, never baked in);
  `./results/container` → `/data/results` (Laboratory results); `./results/constrained` → `/data/constrained`
  (constrained-run records shown in the Laboratory). All under the gitignored `results/` and `media/`.
- **Scripts.** Set `MEDT_SIM_TOKEN` to choose the control token (otherwise random per start; the browser obtains it
  from its own page as on Windows).
- **Restart policy** `"no"`: a failed container is never restarted in a way that hides the failure.
- **Webcam.** Not supported in Docker Desktop containers (no USB/V4L2 passthrough to the WSL2 VM). Use synthetic or
  recorded-video input in containers; use the native Windows workflow for a webcam.

Both receiver profiles work in the container: `experimental24` (Python receiver) and `legacy16` through the real
native firmware host compiled for Linux. The full backend test suite runs in the `test` image (see the handoff).

## 4. Constrained experiments (host-side launcher)

`scripts/medt_container.py` runs on the HOST with the Docker CLI. It is the only component that controls Docker,
and no container gets the Docker socket. Since ADR-0017 the simulator can also start it (embedded workload only) from
the Performance lab when it was started with `--allow-container-launch`; it runs the same launcher with validated
arguments and writes the same record (see `performance-lab.md` §11).

```powershell
$env:PYTHONPATH = "backend"
python scripts/medt_container.py env
python scripts/medt_container.py verify --profile severe                     # CPU throttling + memory-limit demo
python scripts/medt_container.py embedded --profile cm4_budget --mode throughput --measure-frames 1500
python scripts/medt_container.py embedded --profile reduced --mode realtime --measure-s 20 --process-width 640
python scripts/medt_container.py embedded --local --mode throughput          # native desktop baseline (no container)
python scripts/medt_container.py simulator --profile cm4_ceiling --measure-s 20 --run '{\"profile\":\"legacy16\"}'
python scripts/medt_container.py endurance --profile severe --receiver-profile legacy16 --packets 20000
python scripts/medt_container.py embedded --profile custom --cpus 3 --memory-mib 600 --name trial
python scripts/medt_container.py embedded --profile cm4_budget --platform linux/arm64 --image medt-sim:local-arm64 --measure-frames 100
python scripts/run_phase5b_matrix.py                                         # the bounded Phase 5B matrix
python scripts/report_phase5b.py                                             # Markdown summary of the newest matrix
python scripts/compare_embedded.py A.json B.json                             # cross-platform correctness
```

Ctrl+C cancels (the container is stopped with SIGTERM; the workload writes a `cancelled` result). Every run has a
deadline, after which the container is stopped and the run is `incomplete`. Containers are always removed
(`cleanup.removed` in the record). Records: `results/constrained/<id>/record.json`; view them in the Performance
Laboratory ("Constrained runs"), or import a record from another machine there.

Profiles, verification, monitoring and outcome rules: `container-profiles.md`.

## 5. ARM64

- Built with Buildx for `linux/arm64`; on this x86-64 host it **executes under QEMU emulation**. The record marks
  the run `emulated` (image architecture ≠ Docker engine architecture).
- Verified: image architecture `arm64`, `uname -m` = `aarch64`, Python 3.14.2, NumPy 2.5.5 and OpenCV 5.1.0 (aarch64
  wheels) import and run, the embedded workload (vision, classification, V1 encoding) runs and its packets are valid,
  the native firmware host compiles (AArch64 ELF) and runs, and the selected test suites pass (see the handoff).
- Emulated timing is **not** native ARM64 performance and never CM4 performance. Native ARM64 hardware was not
  available.

## 5a. Hardware configurations (Phase 6A)

`--hardware-config hw.json` on `embedded`, `simulator` and `deploy` derives the limits from a saved configuration:

- `--cpus` from the CPU quota;
- `--memory` from the application budget (default 75 % of the nominal RAM);
- `--cpuset-cpus` from the cpuset;
- swap disabled.

It cannot be combined with `--profile`, `--cpus`, `--memory-mib` or `--cpuset`. The limits are verified exactly as in
Phase 5B, and the configuration (nominal and requested) is stored in the record's `hardware` block. `simulator` also
activates the configuration inside the container (`MEDT_SIM_HARDWARE_CONFIG`).

`deploy` runs the headless deployment runner (`medt_sim.hardware.deploy --target tcp-listen:0.0.0.0:PORT`) with the
port published on **127.0.0.1 only**. A host-side `python -m medt_sim.hardware.bridge serial --connect
127.0.0.1:PORT --serial COMx` forwards the exact bytes to a serial device (Docker Desktop cannot pass USB serial
through). Saved configurations inside the simulator container live in `/data/results/hardware`. A quota is never ARM
processor speed.

## 6. Troubleshooting

- `failed to connect to the docker API at npipe:////./pipe/docker_engine`: Docker Desktop is not running. Start it
  (Start menu → Docker Desktop) and wait until `docker info` answers.
- Git Bash converts `/tmp`-style arguments: prefix `MSYS_NO_PATHCONV=1` for manual `docker run --tmpfs /tmp` calls
  (the launcher does this itself).
- A constrained run marked `resource_limits_not_applied` was refused because the kernel did not report the requested
  limit; it is not a run under that profile.
- Docker VM resources come from WSL2 (`%UserProfile%\.wslconfig`). Phase 5B did not change them; a profile larger
  than the VM is refused by the launcher.

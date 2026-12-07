# Hardware configuration (Phase 6A)

Phase 6A adds a configurable hardware architecture. You choose a compute module, its installed RAM, resource budgets,
OpenCV threads, compute and receiver execution modes, an output profile, PCA9685 parameters and a serial transport.
Nothing in this phase is calibrated or verified on physical hardware. ADR: [0016](adr/0016-configurable-hardware-and-transport-boundary.md).
Deployment steps: [physical-deployment.md](physical-deployment.md).

Code: `backend/medt_sim/hardware/`

| Module | Role |
|---|---|
| `profiles.py` | registry, `HardwareConfig`, validation, presets |
| `pca9685.py` | virtual PCA9685 + I²C bus model |
| `output.py` | dual-PCA9685 output stage driving the existing ERM model |
| `transport.py` | V1 byte transport (serial, TCP, file, null) |
| `deploy.py` | headless real-time deployment runner |
| `bridge.py` | host-side byte bridges / virtual receiver endpoint |
| `preflight.py` | device and dependency checks |
| `manager.py` | API-side owner: activation, saved configurations, transport lifecycle, provenance |

The browser workspace is **Hardware** (`frontend/src/workspaces/HardwareWorkspace.tsx`).

## 1. Three layers, never mixed

| Layer | What it is | Where it is shown |
|---|---|---|
| **Nominal** | Published module specification (SoC, CPU, cores, clock, ISA, installed RAM). Selected, never detected. | `describe().nominal` · section A |
| **Requested** | Application budget (memory ceiling, reserved memory, CPU quota, optional cpuset, OpenCV threads, swap policy). | `describe().requested` · section B |
| **Actual** | What was applied or verified: OpenCV threads applied in this process; Docker limits verified by the launcher (requested = Docker = kernel, Phase 5B policy); detected device values in preflight on a Pi. | `status().applied`, launcher records, `preflight --config` |

Selecting a CM4 2 GB target never requires a CM4. A smaller budget never changes the selected module: CM4 2 GB with a
300 MiB budget is still a CM4 2 GB target. The default application budget is **75 % of nominal RAM**. This is an
*illustrative allowance* for the OS and other processes, not a measured requirement.

## 2. Module registry

All values are nominal, taken from the official Raspberry Pi documentation listed below (checked 2026-12-05).

| Id | Module | SoC / CPU | Cores @ clock | ISA | Installed RAM options |
|---|---|---|---|---|---|
| `pi_zero` | Pi Zero / Zero W | BCM2835 / ARM1176JZF-S | 1 @ 1.0 GHz | ARMv6 (32-bit) | 512 MB |
| `pi_zero_2_w` | Pi Zero 2 W | RP3A0 (BCM2710A1) / Cortex-A53 | 4 @ 1.0 GHz | ARMv8-A | 512 MB |
| `cm4` | Compute Module 4 | BCM2711 / Cortex-A72 | 4 @ 1.5 GHz | ARMv8-A | 1, 2, 4, 8 GB |
| `cm5` | Compute Module 5 | BCM2712 / Cortex-A76 | 4 @ 2.4 GHz | ARMv8.2-A | 2, 4, 8, 16 GB (no 1 GB variant is listed) |
| `custom` | user-defined | — | user cores | user architecture | any RAM ≥ 64 MiB |

Sources:

- <https://www.raspberrypi.com/documentation/computers/compute-module.html> (CM4, CM5)
- <https://www.raspberrypi.com/documentation/computers/zero.html> (Zero / Zero W)
- <https://www.raspberrypi.com/products/raspberry-pi-zero-2-w/> (Zero 2 W)

Presets: `pi_zero_512` (legacy LED output), `pi_zero_2_w_512`, `cm4_1gb`, `cm4_2gb`, `cm5_2gb`, `custom_example`.
The presets are examples, not recommendations.

### Validation (rejected with a clear message)

The configuration is rejected when:

- the RAM is not a published variant (for example a CM5 1 GB or a Zero 2 W 1 GB);
- `module: custom` has no custom block, or a custom block is given for another module;
- the application memory is greater than the nominal RAM;
- the CPU quota is greater than the nominal cores;
- the cpuset syntax is wrong, or OpenCV threads are below 1;
- the baud rate is unsupported;
- the PCA9685 addresses collide, are outside 0x40–0x7F, or are 0x70 (the ALL CALL default);
- the carrier needs a prescale outside 3..255;
- a physical receiver's firmware does not support the selected output (see §5).

The `config_id` is the SHA-256 of the canonical JSON, truncated to 16 hex characters.

## 3. Resources per compute mode

| Compute mode | What happens to the requested budget |
|---|---|
| **Virtual desktop** | It describes the intended target only. No CPU or memory limit is applied. OpenCV threads **are** applied (process-global) when the configuration is activated at an idle boundary. |
| **Docker** | The host-side launcher derives the limits: `--cpus` = CPU quota, `--memory` = application budget, `--cpuset-cpus` = cpuset, swap disabled. It then verifies them with the unchanged Phase 5B policy (requested = Docker = kernel, sampled during the run). The configuration is recorded in the run record (`hardware`). |
| **Physical Pi** | The device is the hardware. `preflight --config hw.json` compares the requested module, RAM and cores with what it detects. Nothing is enforced. |

**A CPU quota on an x86-64 desktop does not reproduce ARM processor speed.** Container and ARM64-emulated figures are
never Raspberry Pi performance.

### OpenCV threads (TD-31, Mode A)

- `resources.cv_threads` is `null` (automatic: the process's initial default, captured at start) or an explicit count.
- It is applied with `cv2.setNumThreads` only when the configuration is **activated at an idle boundary**: no vision,
  comms, integrated or Laboratory session may be running or queued.
- Activation while busy is refused (HTTP 409 `hardware_busy`), so the setting never changes during a run.
- **Phase 6A.1: activation is one transaction under the integration coordinator's operation gate** (the gate held by
  integrated Start/Stop, every standalone engine operation and experiment admission). Admission, the integration
  configuration update, `cv2.setNumThreads`, verification (profile, output, PCA9685 settings and
  `cv2.getNumThreads()` equal to the request) and publication all happen inside it, so a racing Start waits and then
  runs with the published configuration, and concurrent activations are serialised. On any failure, including a
  requested/actual thread mismatch, the previous integration configuration, thread count and active configuration are
  restored and the activation is reported as failed. (The restore is a new integration revision with the previous
  content: revisions are monotonic.)
- Results record `cv_threads.requested`, `cv_threads.applied` and `auto_default`, plus `opencv_threads` from
  `cv2.getNumThreads()` as before.
- Mode B (embedded workload) keeps its own `cv_threads` field, applied at its process boundary. With
  `--hardware-config`, the launcher fills it from the configuration unless you give one explicitly.
- **Portable meaning (0.9.0rc1 follow-up, `medt_sim/cvthreads.py`).** Every caller (activation, rollback, Mode B,
  `benchmark.py`) translates a request the same way:

  | Request | OpenCV call | Result |
  |---|---|---|
  | automatic | `-1` | the system default |
  | 1 | `0` | sequential: exactly one thread on every parallel framework |
  | N ≥ 2 | `N` | N threads |

  The result is still verified with `getNumThreads()`.
- **macOS:** the OpenCV wheels use **Apple GCD**, which honours only sequential and the default (observed on a GitHub
  macOS runner: `setNumThreads(n > 0)` is ignored). On a Mac, `cv_threads` may therefore be automatic or 1. A request
  of 2 or more is refused at activation with the reason ("this OpenCV build uses Apple GCD ... use automatic or 1 on
  macOS"), and the previous configuration is kept. Windows (Concurrency) and Linux (pthreads) apply any count. TD-41.

## 4. Execution modes and combinations

Compute and receiver modes are chosen independently. The capability matrix (`GET /api/hardware`, section C) reports one
status per combination:

| | Compute | Receiver | Path | Typical status here |
|---|---|---|---|---|
| A | Virtual desktop | Virtual | in-app integrated runtime | available |
| B | Docker | Virtual | `medt_container.py --hardware-config` | available if the Docker CLI is present |
| C | Virtual desktop | Physical ESP32 | comms packets mirrored to the serial transport when armed; or `hardware.deploy --target serial:` | requires configuration (no port) → requires hardware (port absent) → connected / connection failed |
| D | Docker | Physical ESP32 | `medt_container.py deploy` (tcp-listen on loopback) + host `hardware.bridge serial` | unverified on physical hardware |
| E | Physical Pi | Virtual | Pi `hardware.deploy --target tcp:DESKTOP:PORT` + desktop `hardware.bridge receiver` | requires hardware |
| F | Physical Pi | Physical ESP32 | Pi `hardware.deploy --target serial:/dev/ttyUSB0` | requires hardware |

The application never silently substitutes the virtual receiver for a physical one. In mode C the in-app virtual
receiver still runs, and its motor display is a **model** of the physical output, labelled as such. The serial
transport receives the same encoded bytes; nothing confirms that the ESP32 received or applied them.

## 5. Output profiles and firmware compatibility

| Output profile | Tactile profile | Patches | Physical receiver firmware |
|---|---|---|---|
| `legacy_led` | legacy16 | 4×4 | **Legacy LED sketch** (the vendored ESP32 sketch, classic-ESP32 pins; GPIO23 does not exist on an ESP32-S3) |
| `direct_erm` (default) | experimental24 | 6×4 | user-supplied 24-patch test firmware (**not in this repository**) |
| `dual_pca9685` | experimental24 | 6×4 | user-supplied 24-patch test firmware (**not in this repository**) |

The rules that follow from this table:

- The experimental24 virtual receiver is **not** physical firmware.
- 24-patch packets are never sent to a 16-patch receiver. The transport checks the patch count of every frame
  (inspection only) and refuses a mismatch (`refused_incompatible`).
- Packets are never truncated, resized or transposed.
- No firmware is written or flashed by this project.
- Any 24-patch test firmware must be kept separate and labelled.

## 6. Dual PCA9685 mapping

The mapping is `patch = 4·row + col` (6 rows × 4 columns). Then `controller = patch // 16` and
`channel = patch % 16`.

- Controller A is at `0x40` and drives patches 0–15.
- Controller B is at `0x41` and drives patches 16–23 on its channels 0–7. **B channels 8–15 are spare** and are held
  full-off.
- Both addresses are configurable; a collision is rejected.

## 7. Virtual PCA9685 (NXP PCA9685 datasheet model)

What is modeled (`pca9685.py`):

- **Registers.** 16 channels, each with 12-bit ON/OFF counters (`LEDn_ON_L/H`, `LEDn_OFF_L/H` at `0x06 + 4n`).
  `ALL_LED` is at `0xFA`. MODE1 defaults to 0x11 (SLEEP | ALLCALL), MODE2 to 0x04 (OUTDRV), PRE_SCALE to 0x1E.
- **Full on / full off.** Full on is bit 4 of ON_H; full off is bit 4 of OFF_H. **Full off takes precedence.**
  Duty 0 → full off; duty 1 → full on. Otherwise OFF = round(d·4096), clamped to 1..4095. **4096 is never written
  as a counter value.**
- **Counter semantics.** ON == OFF is modeled as off; counters wrap modulo 4096.
- **Shared carrier.** All 16 channels share one carrier: `prescale = round(osc / (4096·f)) − 1`, valid range 3..255.
  The effective carrier is `osc / (4096·(prescale + 1))`. Requested and effective carrier are shown apart: 1000 Hz
  requested → prescale 5 → **1017.25 Hz** effective (25 MHz nominal oscillator). PRE_SCALE is writable only while
  SLEEP is set; values below 3 become 3.
- **Mode bits.** Auto-increment (AI) is modeled; without it, every byte writes the same register. Outputs are 0 while
  the chip sleeps. INVRT, OUTDRV and OUTNE are modeled; open-drain with OUTNE = 1x while OE is de-asserted gives
  "undefined" (high impedance).
- **OE.** OE is active-low and controlled by the model. Disabling outputs gives 0 under the default OUTNE.
- **Initialisation and persistence.** Initialisation is sleep → prescale → wake with AI and OUTDRV. All channels start
  full-off, and register state persists across writes.

**I²C bus model.** The bus speed is configurable: 100 kHz, 400 kHz (default) or 1 MHz.

- Addressed writes cost 9·(2 + n) + 2 bit times; a NACK costs 9 + 2.
- Transactions are serialised in **virtual time**.
- Failures can be injected per transaction or per address; a missing controller NACKs.

Changed channels are written in auto-increment bursts, one transaction per contiguous run.

**Faults and policy.**

- A failed write is **never reported as applied**: the inspector shows the requested duty and "write failed".
- The chip keeps its previous output (`failure_policy: hold`).
- `disable_outputs` is an explicit **controller policy**, not chip behaviour. It de-asserts OE after a failure and is
  labelled as such.
- *Recover* re-initialises the controllers and rewrites every channel.

**Timing (Phase 6A.1).** Register writes and OE changes are *events* applied to the chips at their effective times, in
time order: an acknowledged I²C write at its STOP, a write failure's `disable_outputs` OE change when the failure is
detected (the failed transaction's end), an OE control at its own time, and a recovery's software reset after any
write already queued on the bus. Every applied event appends the channel's new effective output to a transition
stream, and **that stream drives the motor model**: each motor runs on its previous effective duty up to a
transition and on the new one from then. A write queued behind another on the bus therefore never reaches the motor
before its own STOP, under `hold` the previous input stays, under `disable_outputs` the input goes to 0 at the
failure time, and the inspector's effective duty is the ERM model's input at the model time (`model_t_us`; events not
yet due are counted in `pending_events`).

**Separation from the tactile pattern.** The tactile pattern (pulse or continuous, command expiry) stays in the
existing ERM command model (`tactile/erm.py`). Its edges become PCA writes at the pattern's own times. The carrier
stays at the controller's frequency.

The **effective** quantized duty drives a second instance of the *existing* ERM model: the same first-order
response, with no command timeout, because expiry already arrived as a write of 0. There is no second motor model.
Effective duty is not vibration intensity, and every motor parameter is an uncalibrated example.

**Not modeled (unsupported):**

- EXTCLK;
- SUBADDR, ALLCALL and software reset responses;
- the RESTART bit;
- ON-delay phase shifting beyond what the register arithmetic gives;
- per-chip oscillator tolerance (the oscillator is a nominal parameter);
- electrical output characteristics.

## 8. Transport and evidence levels

`transport.PacketTransport` is the only path for V1 bytes to leave the process. It works through the following
mechanisms:

- **Sinks.** `serial:` (pyserial), `tcp:` (connect), `tcp-listen:` (one peer), `file:` (capture) and `none`.
- **States.** disconnected → connected → **armed** → (failed) → disconnected.
- **Arming.** Connecting sends nothing; only an armed transport writes.
- **Queue.** A bounded queue of 64 feeds one writer thread, with a bounded serial write timeout (default 0.5 s).
- **Ownership.** Each endpoint has one process-wide owner (exclusive; on POSIX also an `exclusive=True` open).
- **Disconnect.** Disconnect stops the writer and releases the endpoint.
- **Byte fidelity.** Bytes are forwarded verbatim. The patch-count check decodes a copy for inspection only.
- **Endpoint classification (Phase 6A.2).** It is an explicit allowlist; a URL scheme alone never makes an endpoint
  non-physical.

  | Target | Class |
  |---|---|
  | `serial:<device path or COM port>` | **physical** |
  | `serial:spy://<device>` | **physical**: a logging wrapper around a real port; never inspected |
  | `serial:loop://` | virtual loopback test endpoint (non-physical) |
  | `serial:socket://host:port` | TCP endpoint (non-physical; TD-38 TCP class) |
  | `serial:` with any other pySerial URL handler (`alt://`, `rfc2217://`, `hwgrep://`, `cp2110://`, unknown) | **refused** before anything is opened |
  | `file:<path>` | capture file (non-physical); **regular files only** (Phase 6A.3, below). Device namespaces (`/dev/...`, `COMn`, `NUL`, `\\.\COMn`), symbolic links (also dangling), directories, devices, pipes and sockets are **refused** |
  | `tcp:` / `tcp-listen:` | TCP (non-physical; TD-38) |
  | `none` | dry run: nothing is written, and it **cannot be armed** |
- **Capture-file admission (Phase 6A.3).** `transport.admit_capture_path` and `transport.open_capture` are the one
  policy for `file:` targets, applied in `FileSink`, so send-test, the deploy runner and every other entry point use
  it.
  - The target is made absolute once, and that exact path is validated and opened. So `x/`, `x/.`, `a/../x` and
    `.//x//` are all the same name.
  - Validation uses `lstat` and never opens, creates or truncates anything. An existing target must be a regular file.
    Symbolic links are refused. Any validation error other than "does not exist" is refused. An absent target is
    accepted only inside an existing directory.
  - New files are created with `O_CREAT|O_EXCL|O_NOFOLLOW`. Existing files are opened append-only with `O_NOFOLLOW`
    (plus `O_NONBLOCK`/`O_NOCTTY` on POSIX).
  - Before any byte is written, `fstat` on the opened descriptor must show a regular file, the same device and inode
    that were validated.
- **Write accounting.** `written_packets` counts complete, successful writes only, and `bytes_written` counts the bytes
  the sink reported. An incomplete write is counted in `short_writes`, sets the transport error, and makes an armed
  deployment's transport outcome `failed`.

| Level | Meaning | Available |
|---|---|---|
| intended | a classification produced a mapping | yes (comms record) |
| encoded | V1 bytes built by the production encoder | yes |
| queued | offered to an armed transport | `counts.queued` |
| written | the OS write call returned (bytes handed to the driver) | `counts.written_packets`, `bytes_written` |
| received / accepted / applied | the receiver parsed, accepted and applied the packet | **virtual receivers only**. V1 has no acknowledgment: for a physical ESP32 these levels are *unavailable*, never inferred from a write. |

Wall-clock times (transport, bridge) are separate from the integrated runtime's virtual time (UART model, I²C model).

## 9. Electrical (not simulated)

Current, power, supply droop, back-EMF, MOSFET gate drive and thermal behaviour are **not modeled**. They stay
unavailable by default, and no value is invented. Before any motor test you need, at minimum:

- a separate motor supply sized for the simultaneous worst case;
- a common ground;
- a flyback diode per ERM;
- logic-level gate drive;
- an independent, verified way to cut motor power.

See [physical-deployment.md](physical-deployment.md) §8.

## 10. API

State-changing routes need the control token (ADR-0012).

| Route | Purpose |
|---|---|
| `GET /api/hardware` | active configuration, describe, applied threads, busy reason, capabilities, transport, saved, launcher commands |
| `GET /api/hardware/registry` | modules, modes, outputs, firmware, presets |
| `POST /api/hardware/validate` | validate a draft (422 with reasons) |
| `PUT /api/hardware/active` | activate at an idle boundary (409 `hardware_busy` otherwise) |
| `GET/POST /api/hardware/saved`, `GET/DELETE /api/hardware/saved/{name}` | saved configurations (`results/hardware/`, gitignored) |
| `GET /api/hardware/serial/ports` | list ports (nothing is opened) |
| `POST /api/hardware/transport/{connect,arm,disarm,disconnect}` | physical transport lifecycle |
| `POST /api/hardware/pca9685` | modeled faults: `present`, `output_enable`, `fail_next`, `recover` |

The application never runs a shell and never talks to Docker itself. The one exception to "you run the commands" is
opt-in (`--allow-container-launch`, ADR-0017): the Performance lab may start the host launcher
`scripts/medt_container.py embedded` with validated arguments. `launcher` returns command **strings** for you to run on the
host.

## 11. Phase 6A.1 operational contracts

**One physical-output admission policy** (`transport.arm_admission`, applied by `PacketTransport.arm`). Every entry
point arms through it: the in-app API, `transport send-test`, the deployment runner (also checked before anything is
opened), the serial bridge for forwarded and replayed (`--replay`) frames.

| Resolved output (configuration first, else the transport's patch count) | Physical endpoint | Non-physical endpoint (`loop://`, `socket://`, TCP, capture file) |
|---|---|---|
| `led`: `legacy_led`, or a 16-patch legacy V1 transport | arms | arms |
| `motor_capable`: `direct_erm`, `dual_pca9685`, or any 24-patch transport | arms **only** with the acknowledgement exactly `true` | arms (no actuator; a bridge re-applies the policy at its serial port) |
| `unknown`: no patch count, or a profile contradicting it | **refused (fails closed)**, even with the acknowledgement | arms |

Endpoint classes are listed in §8. Unsupported serial URL handlers and device paths given as `file:` are refused outright, and the dry-run target `none` cannot be armed (Phase 6A.2).

- The acknowledgement is the API's `output_shutdown_verified` or the CLI flag `--i-have-verified-output-shutdown`.
  Only the JSON boolean `true` counts: strings (`"true"`), numbers (`1`) and `null` are rejected (API 422), never
  coerced. `--arm` alone never arms a motor-capable physical output.
- It is the **user's statement** that an independent shutdown path was verified. It is not an electrical verification
  and is recorded as `output_shutdown_acknowledged_by_user` with that note.
- Connecting never transmits; a refused arm leaves the transport connected and unarmed, so nothing is written. There is
  still no all-off packet, and legacy state 0 is still not off.

**Experiments run the selected hardware.** When a hardware configuration has been activated (UI, API or the
launcher's `--hardware-config`), it decides each run's receiver profile (and hence grid) and motor output stage:
`legacy_led` → `legacy16`, `direct_erm` → `experimental24` + direct ERM, `dual_pca9685` → `experimental24` + PCA9685
path. A run that omits `profile`/`output` inherits them; an explicit value that contradicts the configuration is
rejected (never substituted). Without an activated configuration the run's specification governs (Phase 5A behaviour)
and the recorded hardware block is derived from what the run applies. Records carry `applied_hardware` (tactile
profile, grid, output profile, motor stage, PCA9685 settings, read back after start, with
`consistent_with_hardware`), and comparisons use the applied output.

**Deployment outcome.** The deployment runner reports `deployment.compute` (the Mode B workload's own terminal
outcome, unchanged), `deployment.transport` (`not_required` when not armed / compute-only, `written` with sender-side
evidence only, or `failed`: a transport error such as no peer, write errors or timeouts, or zero packets written
although packets were sent) and `deployment.overall`. The top-level `status` is the overall outcome, so an armed run
whose packets never left is `failed` with exit code 1, and the Phase 5B launcher (unchanged) classifies it as failed.


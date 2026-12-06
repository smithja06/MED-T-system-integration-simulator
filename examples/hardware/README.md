# Example hardware configurations

Sixteen starting points in the normal saved `HardwareConfig` format (schema 1). They are **examples**: budgets are
illustrative, every module value is a nominal label (never a measurement), and none of them is a validated
deployment. `backend/tests/test_release_examples.py` checks that each one is valid, loads through the saved-configuration
workflow, and activates the profile and output it claims.

| File | Module / RAM | Compute | Receiver | Output (profile) | Use it for |
|---|---|---|---|---|---|
| `01_desktop_experimental24.json` | CM4 1 GB (label) | virtual desktop | virtual | direct ERM (experimental24) | the default desktop simulation |
| `02_legacy16_led_virtual.json` | CM4 1 GB (label) | virtual desktop | virtual | legacy LED (legacy16) | the native legacy LED firmware receiver (needs the native host) |
| `03_cm4_1gb_constrained.json` | CM4 1 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 768 MiB |
| `04_cm4_2gb_constrained.json` | CM4 2 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 1536 MiB |
| `05_cm5_2gb_constrained.json` | CM5 2 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 1536 MiB |
| `06_pi_zero_budget.json` | Pi Zero 512 MB | Docker | virtual | legacy LED | a Pi Zero-*inspired* budget: 1 CPU, 384 MiB, 1 OpenCV thread. x86 container, **not** ARMv6 |
| `07_dual_pca9685_virtual.json` | CM4 2 GB (label) | virtual desktop | virtual | dual PCA9685 (experimental24) | the virtual register-level PCA9685 output model |
| `08_physical_legacy16_serial_bench.json` | CM4 1 GB (label) | virtual desktop | **physical ESP32** | legacy LED | desktop → ESP32 running the legacy LED sketch |
| `09_headless_compute_only.json` | Pi Zero 2 W 512 MB | physical Pi | virtual | legacy LED | `deploy --target none` on the Pi (no transmission) |
| `10_pi_to_esp32_legacy16.json` | Pi Zero 2 W 512 MB | physical Pi | **physical ESP32** | legacy LED | Pi → ESP32 legacy LED bench test |
| `11_cm4_4gb_constrained.json` | CM4 4 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 3072 MiB |
| `12_cm4_8gb_constrained.json` | CM4 8 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 6144 MiB |
| `13_cm5_4gb_constrained.json` | CM5 4 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 3072 MiB |
| `14_cm5_8gb_constrained.json` | CM5 8 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 6144 MiB |
| `15_cm5_16gb_constrained.json` | CM5 16 GB | Docker | virtual | direct ERM | constrained experiment: 4 CPUs, 12288 MiB (needs a Docker VM with more than 12 GiB) |
| `16_pi_zero_2_w_constrained.json` | Pi Zero 2 W 512 MB | Docker | virtual | legacy LED | constrained experiment: 4 CPUs, 384 MiB. x86 container, **not** a Cortex-A53 |

Every Docker example (03-06, 11-16) appears in **Performance lab → Constrained runs → Start a run → Board** (ADR-0017).
Memory budgets are 75 % of the nominal RAM unless the file sets one; a CPU quota copies the core count, never the
speed of the ARM cores.

## Using them

- **Dashboard:** copy the files you want into the saved-configuration directory (`results/hardware/`, or
  `MEDT_SIM_HARDWARE_DIR`). They appear under **Hardware → Saved configurations**; press **Load**, review, then
  **Activate**. Or start the server with one active:
  `scripts\run_windows.ps1 -HardwareConfig examples\hardware\02_legacy16_led_virtual.json` /
  `sh scripts/run_linux.sh --hardware-config examples/hardware/02_legacy16_led_virtual.json`.
- **Constrained experiments:** `python scripts/medt_container.py simulator --hardware-config examples/hardware/03_cm4_1gb_constrained.json ...`
  (see [docs/docker.md](../../docs/docker.md) §5a).
- **Headless runner / preflight:** `--hardware-config examples/hardware/09_headless_compute_only.json` (see
  [docs/raspberry-pi.md](../../docs/raspberry-pi.md)).

## Safety defaults

- **No serial port is set** (`serial.port: null`). The physical examples (08, 10) cannot connect until you type your
  own port in the workspace; the command-line tools take the port from `--target serial:...`. No device name is
  shipped as a default.
- **Nothing is armed.** Arming is a separate, explicit action every time.
- **No physical motor example.** Motor-capable outputs (`direct_erm`, `dual_pca9685`) appear only with the virtual
  receiver. A physical motor configuration would also need 24-patch firmware that does not exist in this repository,
  and the shutdown acknowledgement, which is your statement, not an electrical verification.
- Legacy LED examples target the official legacy sketch, whose pin map is for a **classic ESP32**; it is not
  assumed to work on an ESP32-S3.

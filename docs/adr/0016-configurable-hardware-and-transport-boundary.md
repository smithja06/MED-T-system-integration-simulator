# ADR-0016: Configurable hardware, a single V1 transport boundary and a modeled PCA9685 output stage

**Status:** Implemented (Phase 6A). Not independently approved. Not verified on physical hardware.

**Context.** Phase 6A prepares the first physical bench tests: a Raspberry Pi as compute and an ESP32 as receiver,
with outputs from LEDs up to a proposed dual-PCA9685 ERM board.

What it needs:

- selectable targets (Zero, Zero 2 W, CM4, CM5, custom), without the hardware being present;
- resource budgets that are honest about what is enforced where;
- execution modes that can be mixed: virtual, Docker or physical compute, with a virtual or physical receiver;
- a way to put the exact production V1 bytes on a serial port, safely;
- a hardware-level model of the proposed PWM controller.

Constraints that must hold throughout:

- the V1 format, the vendored sketch, the classification and the terminal-outcome policy stay unchanged;
- the application never gets Docker or shell control;
- nothing is presented as physical evidence unless it is.

**Decision.**

1. **One configuration object with three layers.**
   - `HardwareConfig` is a frozen pydantic model with a SHA-256 identity. It holds the **nominal** module (from a
     registry checked against official Raspberry Pi documentation) and the **requested** budgets.
   - **Actual** values come only from where they are applied or verified:
     - OpenCV threads, applied in this process;
     - container limits, verified by the unchanged Phase 5B policy;
     - the detected device, from preflight.
   - Selecting a module never requires detecting it.
2. **Activation only at idle boundaries.**
   - `HardwareManager.activate` refuses while any vision, comms, integrated or Laboratory session is running or
     queued.
   - It applies the output profile to the integration configuration and the OpenCV thread count process-wide.
   - This closes TD-31 for Mode A: threads are requested and applied at a boundary and recorded. They never change
     during a run.
3. **Docker limits come from the configuration, not new enforcement.**
   - `medt_container.py --hardware-config` derives `--cpus`, `--memory` and `--cpuset` and reuses the Phase 5B
     verification unchanged.
   - New workload: `deployment_runner`, published on `127.0.0.1` only.
4. **A single transport boundary for leaving bytes.**
   - `PacketTransport` is the only way V1 bytes leave the process. Sinks: serial (pyserial), TCP, a TCP listener,
     a file, and null.
   - It is explicitly *connect*ed and then *arm*ed. Connecting never transmits.
   - It holds exclusive per-endpoint ownership, a bounded queue, a bounded write timeout and one writer thread.
   - Bytes are forwarded verbatim. A frame's patch count is inspected (from a decoded copy), and a mismatch with the
     configured receiver is refused, never resized.
   - Its evidence stops at **written** (the OS accepted the bytes). V1 has no acknowledgment, so received, accepted
     and applied are unavailable for physical receivers and are never inferred.
5. **Reuse, not reimplementation, for every path.**
   - The integrated comms runtime gets a `packet_tap`: the encoded wire bytes after the commit, before any virtual
     UART fault.
   - The headless deployment runner reuses the Mode B `Workload`, with a `sink` callback outside the timed boundary,
     plus a 20 Hz latest-valid scheduler.
   - Host-side bridges cover the remaining paths:
     - TCP → serial, splitting at the delimiter only (no decode or re-encode);
     - TCP → the existing receivers (Python experimental24, or the native legacy firmware host, with host-inferred
       reasons). Replay is labelled as replay.
6. **The PCA9685 is a register-level model in front of the existing ERM model.**
   - The tactile pattern and command expiry stay in the existing command model. Its edges become addressed,
     auto-increment I²C writes on a serialised virtual-time bus.
   - The chip model applies prescale quantization, full-on/full-off semantics with full-off precedence, sleep, OE and
     the MODE2 output modes. It never writes 4096 as a counter.
   - The **effective** duty drives a second instance of the existing ERM model, so no second motor model is added.
   - Failed writes are never applied. "Disable outputs on failure" is a labelled controller policy; the default is
     the chip behaviour (hold).
   - `output` defaults to `direct_erm`, so every existing behaviour is unchanged.
7. **Safety gates in software, and honesty about their limits.**
   - Arming a motor output needs an explicit acknowledgement that the shutdown path was verified independently.
   - The configuration is immutable while a transport is connected.
   - Disconnecting does not stop the receiver's last state. There is no all-off packet, and legacy state 0 is not
     off. The UI and the documentation say so.

**Consequences.**

- Bench sessions can start from tested commands. The same evidence vocabulary is used everywhere: modeled,
  constrained, ARM64 emulated, physical, and confirmed (observed).
- Physical behaviour remains unverified until it is measured on hardware.
- The 24-patch receiver firmware does not exist in this repository.
- Electrical behaviour is not modeled.
- Original-Zero (ARMv6) compatibility is unverified.
- The PCA9685 model omits EXTCLK, sub-addresses, RESTART and oscillator tolerance.

**Alternatives rejected.**

- Docker USB passthrough: not possible on Docker Desktop for Windows, and it would widen the container's privileges.
- Decoding and re-encoding in the bridge: this would hide the production bytes.
- Inferring acknowledgments from write success.
- A separate motor model behind the PCA9685.
- Applying OpenCV threads mid-run.

**Phase 6A.1 amendment (operational remediation).**

- Decision 2: activation runs as one transaction under the integration coordinator's operation gate (lock order gate
  → manager lock → coordinator lifecycle lock), with verification of the applied configuration and threads and a full
  rollback on failure. The hardware manager no longer reads the Laboratory runner's status under the gate; experiment
  ownership (held from admission to the last restoration) is the authoritative busy signal.
- Decision 4: arming applies ONE admission policy (`transport.arm_admission`) at every entry point; motor-capable
  physical output requires the acknowledgement exactly `true`; unknown capability fails closed.
- Decision 6: the PCA9685 model applies writes and OE changes as timed events; the resulting effective-output
  transition stream, not the chips' latest state, drives the ERM model.
- Experiments resolve receiver, grid and output from the activated hardware configuration; contradicting overrides
  are rejected. The deployment runner separates compute, transport and overall outcomes.

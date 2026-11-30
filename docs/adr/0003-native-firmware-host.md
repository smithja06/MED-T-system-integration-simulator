# ADR-0003: Execute real firmware natively in a subprocess with a mock HAL

**Status:** Proposed. Feasibility demonstrated in the Phase 1 spike.

**Context.**
- The V1 decoder sketch uses only a small Arduino surface.
- The brief forbids presenting a reimplementation as firmware execution.

**Decision.**
- Compile the unmodified sketch with a mock `Arduino.h`/`Wire.h`/`Adafruit_PWMServoDriver.h` that provides a virtual µs clock and an output trace.
- Run it as one subprocess per instance, driven over stdin/stdout.
- A labelled Python compatibility adapter is used only where no firmware exists (24-patch V1).

**Alternatives considered.**
- **ctypes DLL:** rejected for the global-state reset problem, ABI fragility on Windows, and crash isolation.
- **QEMU/Wokwi ESP32 emulation:** rejected. It is heavy, needs a board config that doesn't exist, and isn't needed for logic-level fidelity.
- **Python port:** rejected as the primary path, by the brief's rule.

**Consequences.**
- A C++ compiler is needed (or a prebuilt binary).
- Timing is virtual, not cycle-accurate.

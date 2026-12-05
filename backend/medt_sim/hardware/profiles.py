"""Phase 6A hardware profile registry and the validated hardware configuration (SIMULATOR-SPECIFIC).

Three layers are never mixed:
  nominal      what the selected module IS (published specification: SoC, cores, installed RAM variants);
  requested    what this configuration ASKS for (application memory budget, CPU quota, affinity, OpenCV threads,
               swap policy, execution modes, output profile);
  actual       what was APPLIED or OBSERVED at run time (applied OpenCV threads, Docker/kernel limits verified by the
               Phase 5B launcher, detected Raspberry Pi model). Actual values are never written into this model.

Selecting a module never requires that hardware to be present, and a CPU quota on a desktop never reproduces an ARM
core's speed. Module specifications were checked against the official Raspberry Pi documentation on 2026-12-05
(``docs/hardware-configuration.md`` §2); the instruction-set column is the architecture of the named core.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

MiB_PER_GB = 1024
APPROVED_V1_BAUD = 115200  # the pinned sketch's Serial.begin (docs/hardware-profiles.md §3)
SUPPORTED_BAUDS = (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)
DEFAULT_APP_MEMORY_FRACTION = 0.75  # ILLUSTRATIVE engineering allowance, not a measured OS requirement
DOC_COMPUTE = "https://www.raspberrypi.com/documentation/computers/compute-module.html"
DOC_ZERO = "https://www.raspberrypi.com/documentation/computers/zero.html"
DOC_ZERO2 = "https://www.raspberrypi.com/products/raspberry-pi-zero-2-w/"


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ModuleSpec(_Frozen):
    id: str
    name: str
    soc: Optional[str]
    cpu: Optional[str]
    cores: int
    clock_ghz: Optional[float]
    isa: str
    ram_options_mib: tuple[int, ...]
    default_ram_mib: int
    docker_platform: Optional[str] = Field(None, description="container platform for emulated compatibility checks")
    source: str
    notes: tuple[str, ...] = ()


MODULES: dict[str, ModuleSpec] = {m.id: m for m in (
    ModuleSpec(id="pi_zero", name="Raspberry Pi Zero / Zero W", soc="BCM2835", cpu="ARM1176JZF-S (ARM11)", cores=1,
               clock_ghz=1.0, isa="ARMv6 (32-bit)", ram_options_mib=(512,), default_ram_mib=512,
               docker_platform=None, source=DOC_ZERO,
               notes=("Original ARMv6: ARM64 validation does NOT establish compatibility.",
                      "Real-time vision is not promised; see docs/physical-deployment.md for the reduced workflow.")),
    ModuleSpec(id="pi_zero_2_w", name="Raspberry Pi Zero 2 W", soc="RP3A0 (BCM2710A1)", cpu="Cortex-A53", cores=4,
               clock_ghz=1.0, isa="ARMv8-A (64-bit capable)", ram_options_mib=(512,), default_ram_mib=512,
               docker_platform="linux/arm64", source=DOC_ZERO2),
    ModuleSpec(id="cm4", name="Compute Module 4", soc="BCM2711", cpu="Cortex-A72", cores=4, clock_ghz=1.5,
               isa="ARMv8-A (64-bit)", ram_options_mib=(1024, 2048, 4096, 8192), default_ram_mib=1024,
               docker_platform="linux/arm64", source=DOC_COMPUTE),
    ModuleSpec(id="cm5", name="Compute Module 5", soc="BCM2712", cpu="Cortex-A76", cores=4, clock_ghz=2.4,
               isa="ARMv8.2-A (64-bit)", ram_options_mib=(2048, 4096, 8192, 16384), default_ram_mib=2048,
               docker_platform="linux/arm64", source=DOC_COMPUTE,
               notes=("No 1 GB CM5 variant is listed by Raspberry Pi.",)),
    ModuleSpec(id="custom", name="Custom hardware", soc=None, cpu=None, cores=1, clock_ghz=None, isa="user-defined",
               ram_options_mib=(), default_ram_mib=1024, source="user-defined"),
)}

ComputeMode = Literal["virtual_desktop", "docker", "physical_pi"]
ReceiverMode = Literal["virtual", "physical_esp32"]
OutputProfile = Literal["legacy_led", "direct_erm", "dual_pca9685"]
# What is (or is assumed to be) flashed on a PHYSICAL ESP32. Only the pinned official sketch exists in this repository.
ReceiverFirmware = Literal["legacy_led_sketch", "user_test_firmware_24"]
FIRMWARE: dict[str, dict] = {
    "legacy_led_sketch": {"label": "Official legacy LED sketch (pinned reference, 16 patches, 4x4)", "patches": 16,
                          "outputs": ("legacy_led",), "in_repository": True,
                          "note": "Classic-ESP32 pin assignment (GPIO 23/19/18/5 rows; PCA9685 0x40 ch 8-11). GPIO23 "
                                  "does not exist on ESP32-S3: the pin map is NOT valid for an S3 board as written."},
    "user_test_firmware_24": {"label": "User-supplied 24-patch test firmware (NOT in this repository)", "patches": 24,
                              "outputs": ("direct_erm", "dual_pca9685"), "in_repository": False,
                              "note": "No production ESP32-S3 24-channel firmware exists. The experimental24 virtual "
                                      "receiver does not establish that any physical firmware accepts these packets."},
}
TACTILE_PROFILE = {"legacy_led": "legacy16", "direct_erm": "experimental24", "dual_pca9685": "experimental24"}


def integration_output(output: str) -> tuple[str, Optional[str]]:
    """Phase 6A.1: the integrated-runtime setting an output profile resolves to: (tactile profile, motor output
    stage). legacy_led has no motor output stage (None: the native LED firmware drives the receiver state)."""
    return TACTILE_PROFILE[output], (None if output == "legacy_led" else output)


def applied_output_profile(profile: str, output: Optional[str]) -> str:
    """The output profile an APPLIED integration configuration actually executes (inverse of integration_output)."""
    return "legacy_led" if profile == "legacy16" else (output or "direct_erm")
_CPUSET = re.compile(r"^\d+(-\d+)?(,\d+(-\d+)?)*$")


class CustomModule(_Frozen):
    name: str = Field(..., min_length=1, max_length=60)
    cores: int = Field(..., ge=1, le=256)
    architecture: str = Field("aarch64", min_length=1, max_length=40, description="metadata only")
    isa: str = Field("user-defined", max_length=60)
    notes: str = Field("", max_length=300)


class ResourceBudget(_Frozen):
    app_memory_mib: Optional[int] = Field(None, ge=64, description="None = 75 % of nominal RAM (illustrative)")
    cpu_quota: Optional[float] = Field(None, gt=0, description="None = the nominal core count")
    cpuset: Optional[str] = Field(None, max_length=64, description="optional affinity (Docker --cpuset-cpus)")
    cv_threads: Optional[int] = Field(None, ge=1, le=64, description="None = OpenCV automatic default")
    swap: Literal["disabled", "host_default"] = "disabled"

    @model_validator(mode="after")
    def _check(self):
        if self.cpuset is not None and not _CPUSET.match(self.cpuset):
            raise ValueError(f"cpuset {self.cpuset!r} must look like '0-3' or '0,2'")
        return self


class Pca9685Settings(_Frozen):
    address_a: int = Field(0x40, description="controller A (patches 0-15)")
    address_b: int = Field(0x41, description="controller B (patches 16-23, channels 8-15 spare)")
    carrier_hz: float = Field(1000.0, gt=0, description="REQUESTED carrier; the effective one is prescaler-quantized")
    oscillator_hz: float = Field(25_000_000.0, ge=1_000_000, le=50_000_000, description="nominal internal 25 MHz")
    i2c_hz: int = Field(400_000, ge=10_000, le=1_000_000)
    failure_policy: Literal["hold", "disable_outputs"] = Field(
        "hold", description="hold = keep the last applied PWM (what the chip does); disable_outputs = an explicit "
                            "CONTROLLER policy that de-asserts OE after a failed write (not inherent PCA9685 behaviour)")

    @model_validator(mode="after")
    def _check(self):
        from .pca9685 import RESERVED_ADDRESSES, prescale_for  # local: avoid a cycle at import
        for a in (self.address_a, self.address_b):
            if not 0x40 <= a <= 0x7F or a in RESERVED_ADDRESSES:
                raise ValueError(f"PCA9685 address 0x{a:02X} is outside 0x40-0x7F or reserved")
        if self.address_a == self.address_b:
            raise ValueError(f"address collision: both controllers at 0x{self.address_a:02X}")
        prescale_for(self.carrier_hz, self.oscillator_hz)  # raises if outside the legal prescaler range
        return self


class SerialSettings(_Frozen):
    port: Optional[str] = Field(None, max_length=120, description="explicit device; never auto-probed")
    baud: int = APPROVED_V1_BAUD
    write_timeout_s: float = Field(0.2, gt=0, le=5)

    @model_validator(mode="after")
    def _check(self):
        if self.baud not in SUPPORTED_BAUDS:
            raise ValueError(f"baud {self.baud} not in {SUPPORTED_BAUDS}")
        return self


class HardwareConfig(_Frozen):
    schema_version: Literal[1] = 1
    name: str = Field("Desktop default", min_length=1, max_length=80)
    module: Literal["pi_zero", "pi_zero_2_w", "cm4", "cm5", "custom"] = "cm4"
    ram_mib: int = Field(1024, ge=64, le=1 << 20, description="NOMINAL installed RAM")
    custom: Optional[CustomModule] = None
    resources: ResourceBudget = ResourceBudget()
    compute_mode: ComputeMode = "virtual_desktop"
    receiver_mode: ReceiverMode = "virtual"
    receiver_firmware: ReceiverFirmware = "legacy_led_sketch"
    output: OutputProfile = "direct_erm"
    pca9685: Pca9685Settings = Pca9685Settings()
    serial: SerialSettings = SerialSettings()

    @model_validator(mode="after")
    def _check(self):
        spec = MODULES[self.module]
        if self.module == "custom":
            if self.custom is None:
                raise ValueError("module 'custom' needs the 'custom' block (name, cores, architecture)")
        else:
            if self.custom is not None:
                raise ValueError("the 'custom' block is only for module 'custom'")
            if self.ram_mib not in spec.ram_options_mib:
                raise ValueError(f"{spec.name} is not offered with {self.ram_mib} MiB; published variants: "
                                 f"{', '.join(_ram_text(r) for r in spec.ram_options_mib)}")
        if self.app_memory_mib > self.ram_mib:
            raise ValueError(f"application memory budget {self.app_memory_mib} MiB exceeds nominal RAM {self.ram_mib} MiB")
        if self.cpu_quota > self.cores:
            raise ValueError(f"CPU quota {self.cpu_quota:g} exceeds the nominal {self.cores} cores")
        if self.receiver_mode == "physical_esp32" and self.output not in FIRMWARE[self.receiver_firmware]["outputs"]:
            fw = FIRMWARE[self.receiver_firmware]
            raise ValueError(f"output '{self.output}' ({TACTILE_PROFILE[self.output]}) is incompatible with the physical "
                             f"receiver firmware '{self.receiver_firmware}' ({fw['patches']} patches); packets are never "
                             "truncated, transposed or resized")
        return self

    # ---------------------------------------------------------------- derived (requested) values
    @property
    def spec(self) -> ModuleSpec:
        return MODULES[self.module]

    @property
    def cores(self) -> int:
        return self.custom.cores if self.custom is not None else self.spec.cores

    @property
    def app_memory_mib(self) -> int:
        r = self.resources.app_memory_mib
        return r if r is not None else int(self.ram_mib * DEFAULT_APP_MEMORY_FRACTION)

    @property
    def cpu_quota(self) -> float:
        q = self.resources.cpu_quota
        return float(q if q is not None else self.cores)

    @property
    def tactile_profile(self) -> str:
        return TACTILE_PROFILE[self.output]

    def config_id(self) -> str:
        text = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def docker_profile(self) -> dict:
        """The REQUESTED Docker limits for this configuration, in the Phase 5B launcher's custom-profile shape.
        Enforcement and verification stay in ``perf.container`` (requested = Docker = kernel)."""
        return {"cpus": self.cpu_quota, "memory_mib": self.app_memory_mib, "cpuset": self.resources.cpuset,
                "swap": self.resources.swap}

    def describe(self) -> dict:
        """Nominal + requested view with derived values (never actual measurements)."""
        spec = self.spec
        from .pca9685 import effective_carrier_hz, prescale_for
        pre = prescale_for(self.pca9685.carrier_hz, self.pca9685.oscillator_hz)
        return {
            "config_id": self.config_id(),
            "nominal": {"module": self.module, "name": self.custom.name if self.custom else spec.name,
                        "soc": spec.soc, "cpu": spec.cpu, "cores": self.cores, "clock_ghz": spec.clock_ghz,
                        "isa": self.custom.isa if self.custom else spec.isa,
                        "architecture": self.custom.architecture if self.custom else None,
                        "ram_mib": self.ram_mib, "ram_options_mib": list(spec.ram_options_mib), "source": spec.source,
                        "notes": list(spec.notes)},
            "requested": {"app_memory_mib": self.app_memory_mib,
                          "app_memory_basis": "explicit" if self.resources.app_memory_mib is not None else
                          f"default {int(DEFAULT_APP_MEMORY_FRACTION * 100)} % of nominal RAM (illustrative allowance)",
                          "reserved_mib": self.ram_mib - self.app_memory_mib, "cpu_quota": self.cpu_quota,
                          "cpuset": self.resources.cpuset, "cv_threads": self.resources.cv_threads,
                          "cv_threads_mode": "explicit" if self.resources.cv_threads else "automatic",
                          "swap": self.resources.swap},
            "tactile_profile": self.tactile_profile,
            "enforcement": ENFORCEMENT[self.compute_mode],
            "pca9685": {"prescale": pre, "requested_carrier_hz": self.pca9685.carrier_hz,
                        "effective_carrier_hz": round(effective_carrier_hz(pre, self.pca9685.oscillator_hz), 3)}
            if self.output == "dual_pca9685" else None,
            "receiver_firmware": FIRMWARE[self.receiver_firmware] if self.receiver_mode == "physical_esp32" else None,
        }


ENFORCEMENT = {
    "virtual_desktop": "Describes the intended target only: no CPU or memory limit is applied to this process. "
                       "OpenCV threads are applied (process-global, at an idle boundary).",
    "docker": "Limits are applied by the host-side launcher (scripts/medt_container.py --hardware-config) and "
              "verified (requested = Docker = kernel). A CPU quota does not reproduce ARM processor speed.",
    "physical_pi": "Runs on the physical device; the requested values are compared with detected hardware "
                   "(preflight). Nothing is emulated.",
}


def _ram_text(mib: int) -> str:
    return f"{mib // MiB_PER_GB} GB" if mib >= MiB_PER_GB and mib % MiB_PER_GB == 0 else f"{mib} MiB"


def preset(module: str, ram_mib: Optional[int] = None, **kw) -> HardwareConfig:
    spec = MODULES[module]
    ram = ram_mib or spec.default_ram_mib
    return HardwareConfig(name=kw.pop("name", f"{spec.name} {_ram_text(ram)}"), module=module, ram_mib=ram, **kw)


def presets() -> dict[str, HardwareConfig]:
    """Built-in starting points (editable copies; all budgets are illustrative)."""
    out = {
        "pi_zero_512": preset("pi_zero", output="legacy_led"),
        "pi_zero_2_w_512": preset("pi_zero_2_w"),
        "cm4_1gb": preset("cm4", 1024),
        "cm4_2gb": preset("cm4", 2048),
        "cm5_2gb": preset("cm5", 2048),
        "custom_example": HardwareConfig(name="Custom example (2 cores, 1 GB)", module="custom", ram_mib=1024,
                                         custom=CustomModule(name="Custom ARM board", cores=2)),
    }
    return out


def registry() -> dict:
    return {"modules": [m.model_dump() for m in MODULES.values()],
            "compute_modes": list(ComputeMode.__args__), "receiver_modes": list(ReceiverMode.__args__),
            "outputs": list(OutputProfile.__args__), "firmware": FIRMWARE, "tactile_profile": TACTILE_PROFILE,
            "supported_bauds": list(SUPPORTED_BAUDS), "approved_baud": APPROVED_V1_BAUD,
            "default_app_memory_fraction": DEFAULT_APP_MEMORY_FRACTION,
            "presets": {k: v.model_dump(mode="json") for k, v in presets().items()},
            "verified_utc": "2026-12-05"}

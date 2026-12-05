"""Phase 6A in-app hardware configuration manager (SIMULATOR-SPECIFIC).

Owns the ACTIVE hardware configuration of this simulator process, the saved configurations, the applied OpenCV thread
setting (Mode A, TD-31) and the optional physical serial transport mirrored from the comms runtime.

Boundaries:
  * Activation happens only at an IDLE boundary: no vision, comms or integrated session owns resources and no
    experiment is queued or running. A running session is never reconfigured underneath (restart instead).
  * OpenCV threads are process-global: they are set only at activation (or process start), never during a session.
  * The physical transport is explicit: connect (nothing sent) -> arm (actuator packets mirrored) -> disarm ->
    disconnect. While connected, the active configuration cannot change. The transport carries the comms runtime's
    encoded packets unchanged (``CommsEngine.packet_tap``); the virtual receiver keeps running as the MODEL of the
    expected output and is labelled as modeled, never as confirmed physical output.
  * Nothing here launches Docker or runs shell commands: Docker execution is exported as a host-side launcher command.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Optional

import cv2

from .. import cvthreads
from .profiles import ENFORCEMENT, FIRMWARE, HardwareConfig, presets, registry
from .transport import ArmRefused, PacketTransport, TransportError, list_ports, parse_target

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class HardwareBusy(RuntimeError):
    pass


def _utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _on_pi() -> Optional[str]:
    try:
        m = Path("/proc/device-tree/model").read_bytes().rstrip(b"\x00").decode(errors="replace")
        return m if "Raspberry Pi" in m else None
    except OSError:
        return None


class HardwareManager:
    def __init__(self, engine, comms, integration, runner_ref=lambda: None, store_dir: Optional[Path] = None):
        self.engine, self.comms, self.integration, self.runner_ref = engine, comms, integration, runner_ref
        self.lock = threading.RLock()
        self.auto_threads = cv2.getNumThreads()  # the process default before any explicit setting
        self.dir = Path(store_dir or os.environ.get("MEDT_SIM_HARDWARE_DIR") or "results/hardware")
        self.active = HardwareConfig()
        self.activated_utc: Optional[str] = None
        self.applied = {"cv_threads_requested": None, "cv_threads_applied": cv2.getNumThreads(),
                        "applied_utc": None, "basis": "process default (no configuration activated yet)"}
        self._test_hooks: dict = {}
        self.transport: Optional[PacketTransport] = None
        self.transport_error: Optional[str] = None
        self.arm_ack: Optional[dict] = None

    # --------------------------------------------------------------- idle boundary
    IDLE_STATES = {None, "stopped", "start_failed", "ended", "error"}

    def busy_reason(self) -> Optional[str]:
        vs = self.engine.session
        if vs is not None and getattr(vs, "state", None) not in self.IDLE_STATES:
            return f"a vision session is {vs.state}"
        cs = self.comms.session
        if cs is not None and getattr(cs, "state", None) not in self.IDLE_STATES:
            return f"a comms session is {cs.state}"
        if self.integration.owns_resources():
            return "an integrated session owns the engines"
        if self.integration.experiment_owner is not None:
            # Phase 5A.1 invariant: ownership is acquired before anything is queued and released only together
            # with the queue becoming idle, so this covers queued and running experiments. Phase 6A.1: the runner's
            # own status is NOT consulted here (busy_reason runs under the operation gate; the runner takes its lock
            # before the gate on admission, so reading it here would invert the lock order).
            return "a Performance Laboratory experiment owns the engines (queued or running)"
        return None

    def _hook(self, name: str) -> None:
        h = self._test_hooks.get(name)
        if h:
            h()

    def activate(self, data: dict, source: str = "api") -> dict:
        """Phase 6A.1: ONE transaction under the coordinator's operation gate (the gate integrated Start/Stop,
        every standalone engine operation and experiment admission hold). Admission, the integration configuration
        update, the process-global OpenCV thread setting, verification and publication therefore complete before any
        competing lifecycle operation can acquire the engines; concurrent activations are serialised. On any failure
        (including a verification mismatch) the previous integration configuration, thread count and active
        configuration are restored. Lock order: gate -> manager lock -> coordinator _lifecycle (via update_config)."""
        cfg = HardwareConfig.model_validate(data)
        with self.integration.exclusive("hardware_activate"), self.lock:
            why = self.busy_reason()
            if why:
                raise HardwareBusy(f"hardware configuration changes only at an idle boundary: {why}; stop it first")
            if self.transport is not None and self.transport.state != "disconnected":
                raise HardwareBusy("disconnect the physical transport before changing the hardware configuration")
            prev_int, prev_threads, prev_applied = self.integration.config, cv2.getNumThreads(), dict(self.applied)
            want_output = "dual_pca9685" if cfg.output == "dual_pca9685" else "direct_erm"
            patch = {"profile": cfg.tactile_profile, "output": want_output, "pca9685": cfg.pca9685.model_dump()}
            want_threads = cfg.resources.cv_threads if cfg.resources.cv_threads is not None else self.auto_threads
            try:
                self.integration.update_config(patch)
                self._hook("after_integration_config")
                self._apply_threads(cfg)
                applied = self.integration.config
                got_threads = cv2.getNumThreads()
                mismatch = [k for k, ok in (("profile", applied.profile == cfg.tactile_profile),
                                            ("output", applied.output == want_output),
                                            ("pca9685", applied.pca9685 == cfg.pca9685),
                                            ("cv_threads", got_threads == want_threads)) if not ok]
                if mismatch:
                    why = cvthreads.limitation(cfg.resources.cv_threads, cv2) if "cv_threads" in mismatch else None
                    raise HardwareBusy(f"activation not applied as requested ({', '.join(mismatch)}: requested "
                                       f"threads {want_threads}, actual {got_threads})"
                                       + (f"; {why}" if why else "") + "; previous configuration kept")
            except Exception:
                try:
                    self.integration.update_config({"profile": prev_int.profile, "output": prev_int.output,
                                                    "pca9685": prev_int.pca9685.model_dump()})
                finally:
                    cvthreads.apply(None if prev_threads == self.auto_threads else prev_threads, cv2)
                    self.applied = prev_applied
                raise
            self.active, self.activated_utc = cfg, _utc()
            self.applied["basis"] = f"activated via {source}"
            return self.status()

    def _apply_threads(self, cfg: HardwareConfig) -> None:
        req = cfg.resources.cv_threads
        got = cvthreads.apply(req, cv2)  # same meaning on every OpenCV parallel framework (incl. macOS GCD)
        self.applied.update(cv_threads_requested=req, cv_threads_applied=got, applied_utc=_utc())

    # --------------------------------------------------------------- saved configurations
    def _path(self, name: str) -> Path:
        slug = _SAFE.sub("_", name).strip("._")[:60]
        if not slug:
            raise ValueError("configuration name must contain letters or digits")
        return self.dir / f"{slug}.json"

    def saved(self) -> list[dict]:
        out = []
        if self.dir.is_dir():
            for p in sorted(self.dir.glob("*.json")):
                try:
                    cfg = HardwareConfig.model_validate_json(p.read_text(encoding="utf-8"))
                    out.append({"file": p.stem, "name": cfg.name, "module": cfg.module, "ram_mib": cfg.ram_mib,
                                "config_id": cfg.config_id(), "valid": True})
                except Exception as e:
                    out.append({"file": p.stem, "valid": False, "error": str(e)[:200]})
        return out

    def save(self, data: dict) -> dict:
        cfg = HardwareConfig.model_validate(data)  # only valid configurations are stored
        self.dir.mkdir(parents=True, exist_ok=True)
        p = self._path(cfg.name)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(cfg.model_dump_json(indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return {"file": p.stem, "config_id": cfg.config_id()}

    def load(self, file: str) -> dict:
        p = self._path(file)
        if not p.is_file():
            raise FileNotFoundError(file)
        return HardwareConfig.model_validate_json(p.read_text(encoding="utf-8")).model_dump(mode="json")

    def delete(self, file: str) -> bool:
        p = self._path(file)
        if p.is_file():
            p.unlink()
            return True
        return False

    # --------------------------------------------------------------- capability matrix
    def capabilities(self, cfg: Optional[HardwareConfig] = None) -> dict:
        cfg = cfg or self.active
        docker = shutil.which("docker") is not None
        pi = _on_pi()
        tr = self.transport
        ports = [p["device"] for p in list_ports()]
        port = cfg.serial.port
        fw = FIRMWARE[cfg.receiver_firmware]
        fw_note = None if fw["in_repository"] else "firmware not in this repository: unverified on physical hardware"
        if tr is not None and tr.state in ("connected", "armed"):
            serial_status, serial_note = "connected", f"{tr.sink.key} ({tr.state})"
        elif tr is not None and tr.state == "failed":
            serial_status, serial_note = "connection_failed", tr.error
        elif self.transport_error:
            serial_status, serial_note = "connection_failed", self.transport_error
        elif not port:
            serial_status, serial_note = "requires_configuration", "select a serial port"
        elif "://" not in port and port not in ports:
            serial_status, serial_note = "requires_hardware", f"{port} is not present on this host"
        else:
            serial_status, serial_note = "unverified_on_physical_hardware", f"{port} present, not connected"
        dk = ("available", "host-side launcher (scripts/medt_container.py --hardware-config)") if docker else \
            ("requires_configuration", "Docker CLI not found on this host")
        pi_status = ("available", f"this host is {pi}") if pi else \
            ("requires_hardware", "run python -m medt_sim.hardware.deploy on the Raspberry Pi")
        combos = [
            ("A", "virtual_desktop", "virtual", "available", "in-app integrated runtime (virtual UART + receiver)", None),
            ("B", "docker", "virtual", dk[0], dk[1] + "; virtual receiver inside the container (Mode A) or offline "
                                                     "packet verification (Mode B)", None),
            ("C", "virtual_desktop", "physical_esp32", serial_status,
             "in-app: comms packets mirrored to the serial transport when ARMED (virtual receiver = modeled output); "
             "or the headless runner (hardware.deploy --target serial:PORT)", serial_note),
            ("D", "docker", "physical_esp32", dk[0] if dk[0] != "available" else "unverified_on_physical_hardware",
             "container runs hardware.deploy --target tcp-listen; host runs hardware.bridge serial --connect "
             "(Docker Desktop cannot pass USB serial through)", serial_note),
            ("E", "physical_pi", "virtual", pi_status[0] if pi else "requires_hardware",
             "Pi: hardware.deploy --target tcp:DESKTOP:PORT; desktop: hardware.bridge receiver --listen "
             "(or capture file + --replay, labelled replay)", "unverified on physical hardware"),
            ("F", "physical_pi", "physical_esp32", pi_status[0] if pi else "requires_hardware",
             "Pi: hardware.deploy --target serial:/dev/ttyUSB0 --arm", "unverified on physical hardware"),
        ]
        out = []
        for cid, comp, rx, status, path, note in combos:
            notes = [n for n in (note, fw_note if rx == "physical_esp32" else None) if n]
            out.append({"id": cid, "compute": comp, "receiver": rx, "status": status, "path": path, "notes": notes,
                        "selected": comp == cfg.compute_mode and rx == cfg.receiver_mode})
        return {"combinations": out, "docker_cli": docker, "raspberry_pi": pi, "serial_ports": ports,
                "native_receiver": self.comms.native_status()}

    # --------------------------------------------------------------- physical transport
    def connect(self) -> dict:
        with self.lock:
            cfg = self.active
            if cfg.receiver_mode != "physical_esp32":
                raise HardwareBusy("the active configuration does not select a physical ESP32 receiver")
            if not cfg.serial.port:
                raise HardwareBusy("the active configuration has no serial port")
            if self.transport is not None and self.transport.state != "disconnected":
                raise HardwareBusy(f"transport already {self.transport.state}")
            tr = PacketTransport(parse_target(f"serial:{cfg.serial.port}", cfg.serial.baud, cfg.serial.write_timeout_s),
                                 FIRMWARE[cfg.receiver_firmware]["patches"], owner="simulator",
                                 output_profile=cfg.output)
            try:
                tr.connect()
            except TransportError as e:
                self.transport_error = str(e)
                self.transport = tr
                raise
            self.transport, self.transport_error, self.arm_ack = tr, None, None
            self.comms.packet_tap = self._tap
            return self.transport_status()

    def _tap(self, wire: bytes, rec: dict) -> None:
        tr = self.transport
        if tr is not None:
            tr.offer(wire)

    def arm(self, output_shutdown_verified=None) -> dict:
        """Arm through the shared admission policy (``transport.arm_admission``): exactly the boolean True is an
        acknowledgement; the decision uses the transport's resolved output profile and patch count."""
        with self.lock:
            tr = self.transport
            if tr is None or tr.state != "connected":
                raise HardwareBusy("connect the transport first")
            try:
                rec = tr.arm(output_shutdown_verified)
            except ArmRefused as e:
                raise HardwareBusy(str(e)) from e
            self.arm_ack = {"utc": _utc(), "output": self.active.output, **rec}
            return self.transport_status()

    def disarm(self) -> dict:
        with self.lock:
            if self.transport is not None:
                self.transport.disarm()
            return self.transport_status()

    def disconnect(self) -> dict:
        with self.lock:
            self.comms.packet_tap = None
            st = self.transport.disconnect() if self.transport is not None else None
            self.transport_error = None
            return {**self.transport_status(), "final": st}

    def transport_status(self) -> dict:
        tr = self.transport
        return {"status": tr.status() if tr is not None else None, "error": self.transport_error,
                "arm": self.arm_ack,
                "warnings": ["A successful serial write is not evidence that the ESP32 decoded or applied a packet.",
                             "Disconnecting does not stop a receiver that keeps its last command; legacy state 0 "
                             "is not off and V1 has no all-off packet."]}

    def shutdown(self) -> None:
        try:
            self.disconnect()
        except Exception:
            pass

    # --------------------------------------------------------------- views
    def launcher(self, cfg: Optional[HardwareConfig] = None, file: str = "hardware.json") -> dict:
        cfg = cfg or self.active
        return {"config_file": file,
                "docker_embedded": f"python scripts/medt_container.py embedded --hardware-config {file} --mode throughput",
                "docker_simulator": f"python scripts/medt_container.py simulator --hardware-config {file}",
                "docker_deploy": f"python scripts/medt_container.py deploy --hardware-config {file} --port 9750 "
                                 "--duration-s 60",
                "host_bridge": f"python -m medt_sim.hardware.bridge serial --connect 127.0.0.1:9750 "
                               f"--serial {cfg.serial.port or 'COMx'} --profile {cfg.tactile_profile} --arm",
                "pi_deploy": f"python -m medt_sim.hardware.deploy --hardware-config {file} "
                             f"--target serial:{cfg.serial.port or '/dev/ttyUSB0'} --duration-s 60 --arm",
                "pi_preflight": f"python -m medt_sim.hardware.preflight --config {file} --smoke",
                "note": "Commands for the HOST shell or the Pi; the web application never runs them."}

    def provenance(self, cfg: Optional[HardwareConfig] = None) -> dict:
        """``cfg``: a configuration derived for a run when none was activated (see ExperimentRunner.resolve_hardware);
        default: the active configuration."""
        derived = cfg is not None
        cfg = cfg or self.active
        tr = self.transport
        pi = _on_pi()
        in_ct = os.environ.get("MEDT_SIM_CONTAINER") == "1"
        return {"name": cfg.name, "config_id": cfg.config_id(), "config": cfg.model_dump(mode="json"),
                **{k: v for k, v in cfg.describe().items() if k in ("nominal", "requested", "tactile_profile")},
                "compute_mode": cfg.compute_mode, "receiver_mode": cfg.receiver_mode, "output": cfg.output,
                "cv_threads": {"requested": self.applied["cv_threads_requested"],
                               "applied": cv2.getNumThreads(), "auto_default": self.auto_threads},
                "execution_class": "physical_device" if pi else "container" if in_ct else "virtual_desktop",
                "execution_note": ("physical Raspberry Pi execution" if pi else
                                   "container: verified limits are in the host launcher's record" if in_ct else
                                   "ordinary virtual desktop execution: nominal hardware and budgets are NOT enforced"),
                "output_evidence": "modeled (virtual receiver / ERM / PCA9685 models)",
                "physical_transport": tr.status() if tr is not None and tr.state != "disconnected" else None,
                "activated_utc": None if derived else self.activated_utc,
                "selected": (not derived) and self.activated_utc is not None}

    def status(self) -> dict:
        return {"active": self.active.model_dump(mode="json"), "describe": self.active.describe(),
                "activated_utc": self.activated_utc, "applied": {**self.applied, "cv_threads_applied": cv2.getNumThreads(),
                                                                 "auto_default": self.auto_threads},
                "busy": self.busy_reason(), "enforcement": ENFORCEMENT[self.active.compute_mode],
                "capabilities": self.capabilities(), "transport": self.transport_status(),
                "saved": self.saved(), "launcher": self.launcher()}

    def validate(self, data: dict) -> dict:
        cfg = HardwareConfig.model_validate(data)
        return {"valid": True, "config": cfg.model_dump(mode="json"), "describe": cfg.describe(),
                "capabilities": self.capabilities(cfg), "launcher": self.launcher(cfg),
                "enforcement": ENFORCEMENT[cfg.compute_mode]}

    @staticmethod
    def registry() -> dict:
        return registry()


def presets_json() -> dict:
    return {k: json.loads(v.model_dump_json()) for k, v in presets().items()}
